import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from bluesky.protocols import HasHints

from ophyd_async.core import (
    AsyncConfigurable,
    AsyncReadable,
    AsyncStageable,
    ConfigSignal,
    Device,
    DeviceMap,
    DeviceVector,
    HintedSignal,
    MockSignalBackend,
    SignalR,
    StandardReadable,
    TransitionError,
    set_mock_attr,
    soft_signal_r_and_setter,
    soft_signal_rw,
)
from ophyd_async.core import StandardReadableFormat as Format


@pytest.mark.parametrize("wrapper", [HintedSignal, HintedSignal.uncached, ConfigSignal])
def test_standard_readable_wrappers_raise_deprecation_warning(wrapper):
    sr = StandardReadable()
    with pytest.deprecated_call():
        sr.add_readables([soft_signal_rw(int)], wrapper)


def test_standard_readable_hints():
    sr = StandardReadable()

    assert sr.hints == {}

    hint1 = MagicMock(spec=HasHints)
    hint1.hints = {"fields": ["abc"], "dimensions": [(["f1", "f2"], "s1")]}

    hint2 = MagicMock(spec=HasHints)
    hint2.hints = {"fields": ["def", "ghi"]}

    hint3 = MagicMock(spec=HasHints)
    hint3.hints = {"fields": ["jkl"], "gridding": "rectilinear_nonsequential"}

    sr.add_readables([hint1, hint2, hint3])

    assert sr.hints == {
        "fields": ["abc", "def", "ghi", "jkl"],
        "dimensions": [(["f1", "f2"], "s1")],
        "gridding": "rectilinear_nonsequential",
    }


def test_standard_readable_hints_raises_when_overriding_string_literal():
    sr = StandardReadable()
    hint1 = MagicMock(spec=HasHints)
    hint1.hints = {"gridding": "rectilinear_nonsequential"}

    hint2 = MagicMock(spec=HasHints)
    hint2.hints = {"gridding": "a different string"}

    sr._has_hints = (
        hint1,
        hint2,
    )

    with pytest.raises(RuntimeError, match=r"Hint key .* may not be overridden"):
        sr.hints  # noqa: B018


@pytest.mark.parametrize(
    ["sub_hints", "error"],
    [
        ({"fields": "1"}, "'fields' key must be a Sequence, received <class 'str'>"),
        ({"fields": 1}, "'fields' key must be a Sequence, received <class 'int'>"),
        (
            {"dimensions": "1"},
            "'dimensions' key must be a Sequence, received <class 'str'>",
        ),
        (
            {"dimensions": 1},
            "'dimensions' key must be a Sequence, received <class 'int'>",
        ),
    ],
)
def test_incorrect_fields_and_dimensions_in_hints(sub_hints: dict, error: str):
    sr = StandardReadable()
    has_hints = MagicMock(spec=HasHints)
    has_hints.hints = sub_hints
    sr._has_hints = (has_hints,)

    with pytest.raises(RuntimeError, match=error):
        sr.hints  # noqa: B018


def test_standard_readable_arbitrary_hints():
    sr = StandardReadable()

    hint1 = MagicMock(spec=HasHints)
    hint1.hints = {
        "fields": ["field1"],
        "common-key": 1,
        "hint1-key": None,
        "dimensions": [(["f1", "f2"], "s1")],
        "gridding": "rectilinear_nonsequential",
    }

    hint2 = MagicMock(spec=HasHints)
    hint2.hints = {
        "fields": ["field2"],
        "common-key": 2,
        "hint2-key": None,
        "dimensions": [(["f3", "f4"], "s1")],
        "gridding": "rectilinear_nonsequential",
    }

    sr._has_hints = (
        hint1,
        hint2,
    )
    assert sr.hints == {
        "gridding": "rectilinear_nonsequential",
        "fields": ["field1", "field2"],
        "dimensions": [(["f1", "f2"], "s1"), (["f3", "f4"], "s1")],
    }  # Arbitrary keys left out.


def test_standard_readable_hints_raises_when_overriding_sequence():
    sr = StandardReadable()

    hint1 = MagicMock(spec=HasHints)
    hint1.hints = {"fields": ["field1", "field2"]}

    hint2 = MagicMock(spec=HasHints)
    hint2.hints = {"fields": ["field2"]}

    sr._has_hints = (
        hint1,
        hint2,
    )

    with pytest.raises(RuntimeError, match=r"Hint 'fields' .* override existing hint"):
        sr.hints  # noqa: B018


def test_standard_readable_add_children_context_manager():
    sr = StandardReadable()
    mock = MagicMock()
    sr.add_readables = mock
    a = MagicMock(spec=SignalR)
    b = MagicMock(spec=SignalR)
    c = MagicMock(spec=SignalR)
    with sr.add_children_as_readables():
        sr.a = a
        sr.b = b
        sr.c = c

    mock.assert_called_once_with([a, b, c], Format.CHILD)


@pytest.mark.parametrize(
    "device_type, keys",
    [
        (DeviceVector, [1, 2, 3]),
        (DeviceMap, ["a", "b", "c"]),
    ],
)
def test_standard_readable_add_children_cm_device_with_mappings(device_type, keys):
    sr = StandardReadable()
    mock = MagicMock()
    sr.add_readables = mock

    # Create a mock for the DeviceVector/DeviceMap.children() call
    devices = [MagicMock(spec=SignalR) for _ in range(3)]
    device = device_type(dict(zip(keys, devices, strict=True)))

    with sr.add_children_as_readables():
        sr.a = device

    mock.assert_called_once_with(devices, Format.CHILD)


def test_standard_readable_add_children_cm_filters_non_devices():
    sr = StandardReadable()
    mock = MagicMock()
    sr.add_readables = mock

    a = MagicMock(spec=SignalR)
    b = MagicMock(spec=Device)
    with sr.add_children_as_readables():
        sr.a = a
        sr.b = b
        sr.c = 1.0
        sr.d = "abc"
        sr.e = MagicMock(spec=MockSignalBackend)

    mock.assert_called_once_with([a, b], Format.CHILD)


def assert_sr_has_attrs(sr: StandardReadable, expected_attrs: dict[str, tuple]):
    attrs_to_check = (
        "_describe_config_funcs",
        "_read_config_funcs",
        "_describe_funcs",
        "_read_funcs",
        "_stage_funcs",
        "_unstage_funcs",
        "_has_hints",
    )
    actual = {attr: getattr(sr, attr) for attr in attrs_to_check}
    expected = {attr: expected_attrs.get(attr, ()) for attr in attrs_to_check}
    assert actual == expected


signal_r = MagicMock(spec=SignalR)
async_readable = MagicMock(spec=AsyncReadable)
async_configurable = MagicMock(spec=AsyncConfigurable)
async_stageable = MagicMock(spec=AsyncStageable)
has_hints = MagicMock(spec=HasHints)


@pytest.mark.parametrize(
    "readable, expected_attrs",
    [
        (
            signal_r,
            {
                "_read_funcs": (signal_r.read,),
                "_describe_funcs": (signal_r.describe,),
                "_stage_funcs": (signal_r.stage,),
                "_unstage_funcs": (signal_r.unstage,),
            },
        ),
        (
            async_readable,
            {
                "_read_funcs": (async_readable.read,),
                "_describe_funcs": (async_readable.describe,),
            },
        ),
        (
            async_configurable,
            {
                "_read_config_funcs": (async_configurable.read_configuration,),
                "_describe_config_funcs": (async_configurable.describe_configuration,),
            },
        ),
        (
            async_stageable,
            {
                "_stage_funcs": (async_stageable.stage,),
                "_unstage_funcs": (async_stageable.unstage,),
            },
        ),
        (has_hints, {"_has_hints": (has_hints,)}),
    ],
)
def test_standard_readable_add_readables_adds_to_expected_attrs(
    readable, expected_attrs: dict[str, tuple]
):
    sr = StandardReadable()
    sr.add_readables([readable])
    assert_sr_has_attrs(sr, expected_attrs)


@pytest.mark.parametrize(
    "format",
    [
        Format.CONFIG_SIGNAL,
        Format.HINTED_SIGNAL,
        Format.UNCACHED_SIGNAL,
        Format.HINTED_UNCACHED_SIGNAL,
    ],
)
def test_standard_readable_add_readables_raises_signalr_typeerror(format) -> None:
    # Mock a Device instance that is not a SignalR
    mock_device = MagicMock(spec=Device)
    sr = StandardReadable()

    # Ensure it raises TypeError
    with pytest.raises(TypeError, match=f"{mock_device} is not a SignalR"):
        sr.add_readables([mock_device], format=format)


def test_standard_readable_config_signal():
    signal_r = MagicMock(spec=SignalR)
    sr = StandardReadable()
    sr.add_readables([signal_r], Format.CONFIG_SIGNAL)
    assert sr._describe_config_funcs == (signal_r.describe,)
    assert sr._read_config_funcs == (signal_r.read,)


def test_standard_readable_hinted_signal():
    signal_r = MagicMock(spec=SignalR)
    sr = StandardReadable()
    sr.add_readables([signal_r], Format.HINTED_SIGNAL)
    assert sr._describe_funcs == (signal_r.describe,)
    assert sr._read_funcs == (signal_r.read,)
    assert sr._stage_funcs == (signal_r.stage,)
    assert sr._unstage_funcs == (signal_r.unstage,)
    assert sr.hints == {"fields": [signal_r.name]}


@pytest.mark.parametrize(
    "format, hints",
    [
        (Format.UNCACHED_SIGNAL, {}),
        (Format.HINTED_UNCACHED_SIGNAL, {"fields": ["sig"]}),
    ],
)
async def test_standard_readable_uncached_signal(format, hints):
    sr = StandardReadable()
    signal = soft_signal_rw(int, initial_value=5, name="sig")
    read = set_mock_attr(signal, "read", AsyncMock(wraps=signal.read))
    sr.add_readables([signal], format)
    assert sr.hints == hints
    assert list(await sr.describe()) == ["sig"]
    assert (await sr.read())["sig"]["value"] == 5
    read.assert_awaited_once_with(cached=False)


def test_standard_readable_add_children_multi_nested():
    inner = StandardReadable()
    outer = StandardReadable()
    with inner.add_children_as_readables(Format.HINTED_SIGNAL):
        inner.a, _ = soft_signal_r_and_setter(float, initial_value=5.0)
        inner.b, _ = soft_signal_r_and_setter(float, initial_value=6.0)
    with outer.add_children_as_readables():
        outer.inner = inner
    assert outer


async def test_duplicate_readable_raises_exception():
    class DummyBaseDevice(StandardReadable):
        def __init__(self, name):
            with self.add_children_as_readables():
                self.twin = soft_signal_rw(float)
            super().__init__(name)

    class DummyDerivedDevice(DummyBaseDevice):
        def __init__(self, name):
            with self.add_children_as_readables():
                self.twin = soft_signal_rw(float)
            super().__init__(name)

    with pytest.raises(KeyError):
        DummyDerivedDevice("test_duplicates")


async def test_standard_readable_stage_twice_raises():
    sr = StandardReadable(name="sr")
    await sr.stage()
    # Like ophyd's RedundantStaging
    with pytest.raises(TransitionError, match="cannot go to STAGING from STAGED"):
        await sr.stage()
    await sr.unstage()
    await sr.stage()


class SlowToStage(StandardReadable):
    """Its stage hook runs until cancelled, as if staged beside a failing device."""

    def __init__(self, name: str = "") -> None:
        super().__init__(name=name)
        self.calls: list[str] = []
        self.staging = asyncio.Event()
        # Registered as a mix-in would
        self._stage_funcs += (self.__on_stage,)
        self._unstage_funcs += (self.__on_unstage,)

    async def __on_stage(self) -> None:
        self.calls.append("stage")
        self.staging.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.calls.append("stage cancelled")
            raise

    async def __on_unstage(self) -> None:
        self.calls.append("unstage")


async def test_unstage_cancels_a_stage_still_running():
    device = SlowToStage(name="device")
    stage = device.stage()
    await device.staging.wait()

    await device.unstage()

    # The stage is cancelled before the unstage hooks run
    assert device.calls == ["stage", "stage cancelled", "unstage"]
    with pytest.raises(asyncio.CancelledError):
        await stage
