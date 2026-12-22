from unittest.mock import AsyncMock, call

import pytest

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    DetectorTrigger,
    StaticFilenameProvider,
    StaticPathProvider,
    TriggerInfo,
    get_mock,
    init_devices,
    set_mock_attr,
    set_mock_value,
)
from ophyd_async.fastcs.eiger import EigerDetector, EigerTriggerMode
from ophyd_async.testing import assert_has_calls


@pytest.fixture
def detector(RE, tmp_path):
    path_provider = StaticPathProvider(StaticFilenameProvider("filename"), tmp_path)
    with init_devices(mock=True):
        detector = EigerDetector("BL03I", path_provider)

    # Enough to satisfy the odin writer
    set_mock_value(detector.od.writing, True)
    set_mock_value(detector.detector.bit_depth_image, 16)
    return detector


@pytest.mark.parametrize(
    "trigger, expected_calls",
    [
        (
            DetectorTrigger.INTERNAL,
            [
                call.detector.trigger_mode.put(EigerTriggerMode.INTERNAL),
                call.detector.nimages.put(10),
                call.detector.ntrigger.put(1),
                call.detector.count_time.put(0.1),
                call.detector.frame_time.put(0.1 + 10e-6),
            ],
        ),
        (
            DetectorTrigger.EXTERNAL_EDGE,
            [
                call.detector.trigger_mode.put(EigerTriggerMode.EDGE),
                call.detector.nimages.put(1),
                call.detector.ntrigger.put(10),
                call.detector.count_time.put(0.1),
                call.detector.frame_time.put(0.1 + 10e-6),
            ],
        ),
        (
            DetectorTrigger.EXTERNAL_LEVEL,
            [
                call.detector.nimages.put(1),
                call.detector.trigger_mode.put(EigerTriggerMode.GATE),
                call.detector.ntrigger.put(10),
            ],
        ),
    ],
)
async def test_prepare_calls_correct_parameters(
    detector: EigerDetector, tmp_path, trigger, expected_calls
):
    await detector.stage()
    # Only the calls after stage() are of interest
    get_mock(detector).reset_mock()
    await detector.prepare(
        TriggerInfo(number_of_events=10, livetime=0.1, trigger=trigger)
    )
    assert_has_calls(
        detector,
        [
            *expected_calls,
            call.od.acquisition_id.put(""),
            call.od.file_prefix.put("filename"),
            call.od.file_path.put(str(tmp_path)),
            call.od.fp.data_compression.put("BSLZ4"),
            call.od.fp.data_datatype.put("uint16"),
            call.od.fp.frames.put(0),
            call.od.block_size.put(100000),
            call.pixel_mask.put(str(tmp_path / "filename_meta.h5") + "//mask"),
            call.od.fp.start_writing.execute(),
            # External triggers arm during prepare
            *(
                []
                if trigger == DetectorTrigger.INTERNAL
                else [call.arm_when_ready.execute()]
            ),
        ],
        reset_after=False,
    )


async def test_deadtime_correct(detector: EigerDetector):
    supported_triggers, deadtime = await detector.get_trigger_deadtime()
    assert supported_triggers == {
        DetectorTrigger.INTERNAL,
        DetectorTrigger.EXTERNAL_EDGE,
        DetectorTrigger.EXTERNAL_LEVEL,
    }
    assert deadtime == 10e-6


@pytest.mark.parametrize("duration", [0, 100])
async def test_hv_reset_triggers_with_expected_timeout(
    detector: EigerDetector, duration: int
):
    # Checked privately: observing it publicly needs a >DEFAULT_TIMEOUT wait or
    # faking the loop clock. It must be None so only the inner timeout applies
    assert detector.detector.hv_reset._timeout is None
    raw_trigger = set_mock_attr(detector.detector.hv_reset_, "trigger", AsyncMock())
    await detector.detector.hv_reset_duration.set(duration)
    await detector.detector.hv_reset.trigger()
    raw_trigger.assert_awaited_once_with(duration + DEFAULT_TIMEOUT)
