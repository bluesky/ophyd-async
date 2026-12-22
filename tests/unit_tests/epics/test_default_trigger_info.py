from collections.abc import Callable
from unittest.mock import call

import pytest

from ophyd_async.core import (
    SignalRW,
    StaticPathProvider,
    TriggerInfo,
    callback_on_mock_put,
    init_devices,
    set_mock_value,
)
from ophyd_async.epics import (
    adandor,
    adaravis,
    adcore,
    adkinetix,
    admerlin,
    adpilatus,
    adsimdetector,
    advimba,
)
from ophyd_async.testing import assert_has_calls

_DETECTOR_CLASSES = [
    adsimdetector.SimDetector,
    adandor.AndorDetector,
    adaravis.AravisDetector,
    adkinetix.KinetixDetector,
    admerlin.MerlinDetector,
    adpilatus.PilatusDetector,
    advimba.VimbaDetector,
    adcore.ContAcqDetector,
]


def _num_and_start_signals(
    det: adcore.AreaDetector,
) -> tuple[SignalRW[int], SignalRW[bool]]:
    # ContAcq buffers post_count frames per CB trigger instead of using num_images
    if isinstance(det, adcore.ContAcqDetector):
        cb = det.get_plugin("cb", adcore.NDCircularBuffIO)
        return cb.post_count, cb.trigger_
    return det.driver.num_images, det.driver.acquire


async def _make_detector(
    detector_cls: Callable[..., adcore.AreaDetector],
    path_provider: StaticPathProvider,
    proc_suffix: str | None,
) -> adcore.AreaDetector:
    plugins: dict[str, adcore.NDPluginBaseIO] = {}
    if detector_cls is adcore.ContAcqDetector:
        plugins["cb"] = adcore.NDCircularBuffIO("PREFIX:CB1:")
    if proc_suffix:
        plugins["proc"] = adcore.NDProcessIO("PREFIX:" + proc_suffix)
    async with init_devices(mock=True):
        det = detector_cls(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(path_provider),
            plugins=plugins,
        )
    set_mock_value(det.get_plugin("hdf", adcore.NDFileHDF5IO).file_path_exists, True)
    if isinstance(det, adpilatus.PilatusDetector):
        set_mock_value(det.driver.armed, True)
    if isinstance(det, adcore.ContAcqDetector):
        set_mock_value(det.driver.image_mode, adcore.ADImageMode.CONTINUOUS)
        set_mock_value(det.driver.acquire, True)
    return det


async def _trigger_with_preserved_state(
    det: adcore.AreaDetector, expected_collections: int
) -> int:
    """Trigger, returning the first dimension of the described detector shape."""
    writer = det.get_plugin("hdf", adcore.NDFileHDF5IO)
    _, start_signal = _num_and_start_signals(det)

    def on_start(value: bool) -> bool | None:
        # stage/prepare also write False to the start signal; only count real starts
        if value:
            set_mock_value(writer.num_captured, expected_collections)
            # The CB trigger is a busy record that resets once frames are buffered
            if isinstance(det, adcore.ContAcqDetector):
                return False
        return None

    callback_on_mock_put(start_signal, on_start)
    await det.stage()
    await det.trigger()
    description = await det.describe()
    events_per_collection = description["det"]["shape"][0]
    assert events_per_collection is not None
    return events_per_collection


@pytest.fixture(autouse=True)
def preserve_detector_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPHYD_ASYNC_PRESERVE_DETECTOR_STATE", "YES")


@pytest.mark.parametrize("detector_cls", _DETECTOR_CLASSES)
@pytest.mark.parametrize("num_images, expected_collections", [(5, 5), (0, 1)])
async def test_trigger_uses_num_images_without_process_plugin(
    static_path_provider: StaticPathProvider,
    detector_cls,
    num_images: int,
    expected_collections: int,
):
    det = await _make_detector(detector_cls, static_path_provider, None)
    num_signal, _ = _num_and_start_signals(det)
    set_mock_value(num_signal, num_images)

    shape_0 = await _trigger_with_preserved_state(det, expected_collections)

    assert shape_0 == expected_collections
    assert await num_signal.get_value() == expected_collections


@pytest.mark.parametrize("detector_cls", _DETECTOR_CLASSES)
@pytest.mark.parametrize(
    "num_images, num_filter, enable_filter, expected_collections, expected_exposures",
    [
        (10, 5, True, 2, 5),
        (3, 5, True, 1, 5),  # num_images // num_filter floors to 0, clamped to 1
        (10, 5, False, 10, 1),  # num_filter ignored when filtering is disabled
    ],
)
async def test_trigger_uses_num_images_and_process_plugin(
    static_path_provider: StaticPathProvider,
    detector_cls,
    num_images: int,
    num_filter: int,
    enable_filter: bool,
    expected_collections: int,
    expected_exposures: int,
):
    det = await _make_detector(detector_cls, static_path_provider, "PROC:")
    proc = det.get_plugin("proc", adcore.NDProcessIO)
    num_signal, _ = _num_and_start_signals(det)
    set_mock_value(num_signal, num_images)
    set_mock_value(proc.num_filter, num_filter)
    set_mock_value(proc.enable_filter, enable_filter)

    shape_0 = await _trigger_with_preserved_state(det, expected_collections)

    assert shape_0 == expected_collections
    # Filtering for 1 exposure leaves the plugin as it was
    assert await proc.num_filter.get_value() == num_filter
    assert await num_signal.get_value() == expected_collections * expected_exposures


@pytest.mark.parametrize(
    "detector_cls, has_acquire_period",
    [(adsimdetector.SimDetector, True), (adkinetix.KinetixDetector, False)],
)
@pytest.mark.parametrize(
    "acquire_time, acquire_period",
    [
        (30.0, 0.0),  # long exposure with no period set
        (30.0, 5.0),  # period shorter than the exposure
        (0.1, 2.0),  # period longer than the exposure
        (0.0, 0.0),  # nothing set on the driver
    ],
)
async def test_preserved_state_timeout_covers_driver_exposure(
    static_path_provider: StaticPathProvider,
    detector_cls,
    has_acquire_period: bool,
    acquire_time: float,
    acquire_period: float,
):
    det = await _make_detector(detector_cls, static_path_provider, None)
    set_mock_value(det.driver.acquire_time, acquire_time)
    set_mock_value(det.driver.acquire_period, acquire_period)

    info = await det.logic.default_trigger_info()
    await _trigger_with_preserved_state(det, expected_collections=1)

    time_per_exposure = max(acquire_time, acquire_period if has_acquire_period else 0)
    # prepare() sizes the default collection timeout from this period
    assert info.livetime + info.deadtime == pytest.approx(time_per_exposure)
    # Only a detector with an acquire period has it written back, and only when it
    # is longer than the exposure time
    writes_period = has_acquire_period and acquire_period > acquire_time > 0
    expected_writes = [call.put(acquire_period)] if writes_period else []
    assert_has_calls(det.driver.acquire_period, expected_writes)

    # An explicit prepare with a deadtime writes the period on the same detectors
    # (the IOC zeroes NumCaptured when the next file opens)
    set_mock_value(det.get_plugin("hdf", adcore.NDFileHDF5IO).num_captured, 0)
    await det.prepare(TriggerInfo(livetime=0.5, deadtime=0.1))
    expected_writes = [call.put(0.6)] if has_acquire_period else []
    assert_has_calls(det.driver.acquire_period, expected_writes)
