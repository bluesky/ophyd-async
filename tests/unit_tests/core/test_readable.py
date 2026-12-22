import asyncio
import re
import warnings
from collections.abc import Sequence
from unittest.mock import MagicMock

import pytest
from event_model import DataKey

from ophyd_async.core import (
    AsyncStatus,
    Device,
    DeviceMap,
    DeviceVector,
    MockSignalBackend,
    SignalR,
    SignalRW,
    StandardReadable,
    TransitionError,
    YamlSettingsProvider,
    merge_gathered_dicts,
    soft_signal_r_and_setter,
    soft_signal_rw,
    walk_readable_formats,
)
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.plan_stubs import (
    apply_readable_formats,
    retrieve_snapshot,
    store_snapshot,
)


class HintedDevice(Device):
    """A child Device that reports fixed hints."""

    def __init__(self, hints: dict):
        self._fixed_hints = hints
        super().__init__()

    @property
    def hints(self) -> dict:
        return self._fixed_hints


def readable_with_hinted_children(*hints: dict) -> StandardReadable:
    """Make a StandardReadable with a HintedDevice child per hints dict."""
    sr = StandardReadable()
    for i, child_hints in enumerate(hints):
        child = HintedDevice(child_hints)
        setattr(sr, f"hint{i}", child)
        sr.set_readable_format(child, Format.CHILD)
    return sr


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


class FailsToStage(Device):
    """Its stage raises once `ready` is set."""

    def __init__(self, ready: asyncio.Event, name: str = "") -> None:
        self.ready = ready
        super().__init__(name=name)

    @AsyncStatus.wrap
    async def stage(self) -> None:
        await self.ready.wait()
        raise RuntimeError("stage failed")

    # A child is only staged by its parent if it is AsyncStageable, so needs both
    @AsyncStatus.wrap
    async def unstage(self) -> None:
        pass


class _TwoHinted(StandardReadable):
    def __init__(self, name=""):
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.h1 = soft_signal_rw(int, 0)
            self.h2 = soft_signal_rw(int, 0)
        super().__init__(name=name)


class _Mono(StandardReadable):
    def __init__(self, name=""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.energy = soft_signal_rw(float, 1.0)
            self.slit = soft_signal_rw(float, 2.0)
        super().__init__(name=name)


class _Inner(StandardReadable):
    def __init__(self, name: str = "") -> None:
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.config = soft_signal_rw(int, 0)
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.readbacks = DeviceVector(
                {1: soft_signal_rw(int, 0), 2: soft_signal_rw(int, 0)}
            )
        with self.add_children_as_readables():
            self.plain = soft_signal_rw(int, 0)
        super().__init__(name)


class _Outer(StandardReadable):
    def __init__(self, name: str = "") -> None:
        with self.add_children_as_readables():
            self.inner = _Inner()
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.config = soft_signal_rw(int, 0)
        self.unregistered = _Inner()
        super().__init__(name)


class _Axis(StandardReadable):
    def __init__(self, name: str = "") -> None:
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.limit = soft_signal_rw(float, 1.0)
        super().__init__(name)


class _Composite(Device):
    """A plain Device holding StandardReadables, one nested in a plain Device."""

    def __init__(self, name: str = "") -> None:
        self.axis = _Axis()
        self.holder = Device()
        self.holder.inner = _Inner()
        super().__init__(name)


class _Stage(StandardReadable):
    def __init__(self, name: str = "") -> None:
        with self.add_children_as_readables(Format.CHILD):
            self.axes = DeviceMap[_Axis]({})
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.readbacks = DeviceVector[SignalR[float]]({})
        self.settings = DeviceMap[SignalRW[float]]({})
        super().__init__(name)


class Writer(StandardReadable):
    def __init__(self, name: str = ""):
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.frames_written = soft_signal_r_and_setter(int)[0]
        super().__init__(name=name)


class WritersWithMemberFirst(DeviceVector[Writer], StandardReadable):
    def __init__(self, num_writers: int, name: str = ""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.chunk_size = soft_signal_rw(int)
        super().__init__({i: Writer() for i in range(1, num_writers + 1)}, name=name)


class WritersWithMemberAfter(DeviceVector[Writer], StandardReadable):
    def __init__(self, num_writers: int, name: str = ""):
        super().__init__({i: Writer() for i in range(1, num_writers + 1)}, name=name)
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.chunk_size = soft_signal_rw(int)


class WritersByName(DeviceMap[Writer], StandardReadable):
    def __init__(self, name: str = ""):
        super().__init__({"a": Writer(), "b": Writer()}, name=name)


class WritersHolder(StandardReadable):
    def __init__(self, writers: StandardReadable, name: str = ""):
        with self.add_children_as_readables():
            self.writers = writers
        super().__init__(name=name)


class SignalsWithMember(DeviceVector[SignalR[int]], StandardReadable):
    def __init__(self, num_signals: int, name: str = ""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.member = soft_signal_rw(int)
        signals = {i: soft_signal_r_and_setter(int)[0] for i in range(num_signals)}
        super().__init__(signals, name=name)


def test_standard_readable_hints():
    assert StandardReadable().hints == {}

    sr = readable_with_hinted_children(
        {"fields": ["abc"], "dimensions": [(["f1", "f2"], "s1")]},
        {"fields": ["def", "ghi"]},
        {"fields": ["jkl"], "gridding": "rectilinear_nonsequential"},
    )

    assert sr.hints == {
        "fields": ["abc", "def", "ghi", "jkl"],
        "dimensions": [(["f1", "f2"], "s1")],
        "gridding": "rectilinear_nonsequential",
    }


def test_standard_readable_hints_raises_when_overriding_string_literal():
    sr = readable_with_hinted_children(
        {"gridding": "rectilinear_nonsequential"},
        {"gridding": "a different string"},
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
    sr = readable_with_hinted_children(sub_hints)

    with pytest.raises(RuntimeError, match=error):
        sr.hints  # noqa: B018


def test_standard_readable_arbitrary_hints():
    sr = readable_with_hinted_children(
        {
            "fields": ["field1"],
            "common-key": 1,
            "hint1-key": None,
            "dimensions": [(["f1", "f2"], "s1")],
            "gridding": "rectilinear_nonsequential",
        },
        {
            "fields": ["field2"],
            "common-key": 2,
            "hint2-key": None,
            "dimensions": [(["f3", "f4"], "s1")],
            "gridding": "rectilinear_nonsequential",
        },
    )
    assert sr.hints == {
        "gridding": "rectilinear_nonsequential",
        "fields": ["field1", "field2"],
        "dimensions": [(["f1", "f2"], "s1"), (["f3", "f4"], "s1")],
    }  # Arbitrary keys left out.


def test_standard_readable_hints_raises_when_overriding_sequence():
    sr = readable_with_hinted_children(
        {"fields": ["field1", "field2"]}, {"fields": ["field2"]}
    )

    with pytest.raises(RuntimeError, match=r"Hint 'fields' .* override existing hint"):
        sr.hints  # noqa: B018


def test_standard_readable_add_children_context_manager():
    sr = StandardReadable()
    with sr.add_children_as_readables():
        sr.a = a = MagicMock(spec=SignalR)
        sr.b = b = MagicMock(spec=SignalR)
        sr.c = c = MagicMock(spec=SignalR)

    assert list(sr.get_readable_formats()) == [
        (a, Format.CHILD),
        (b, Format.CHILD),
        (c, Format.CHILD),
    ]


async def test_add_children_as_readables_registers_in_declaration_order():
    sr = StandardReadable(name="sr")
    names = ["zeta", "alpha", "mu", "beta", "omega", "gamma", "kappa", "delta"]
    with sr.add_children_as_readables(Format.HINTED_SIGNAL):
        for name in names:
            setattr(sr, name, soft_signal_r_and_setter(int, 0)[0])

    assert sr.hints == {"fields": [f"sr-{name}" for name in names]}


@pytest.mark.parametrize(
    "device_type, keys",
    [
        (DeviceVector, [1, 2, 3]),
        (DeviceMap, ["a", "b", "c"]),
    ],
)
def test_standard_readable_add_children_cm_device_with_mappings(device_type, keys):
    sr = StandardReadable()

    # A DeviceVector/DeviceMap registers itself, and stands for its values when a
    # verb runs
    devices = [MagicMock(spec=SignalR) for _ in range(3)]
    device = device_type(dict(zip(keys, devices, strict=True)))

    with sr.add_children_as_readables():
        sr.a = device

    assert list(sr.get_readable_formats()) == [(device, Format.CHILD)]


def test_standard_readable_add_children_cm_filters_non_devices():
    sr = StandardReadable()

    with sr.add_children_as_readables():
        sr.a = a = MagicMock(spec=SignalR)
        sr.b = b = MagicMock(spec=Device)
        sr.c = 1.0
        sr.d = "abc"
        sr.e = MagicMock(spec=MockSignalBackend)

    # Only the Devices are registered
    assert list(sr.get_readable_formats()) == [
        (a, Format.CHILD),
        (b, Format.CHILD),
    ]


async def assert_contributes(
    sr: StandardReadable,
    *,
    read: Sequence[str] = (),
    config: Sequence[str] = (),
    hints: Sequence[str] = (),
) -> None:
    """Assert which keys a StandardReadable contributes to each verb."""
    assert list(await sr.read()) == list(read)
    assert list(await sr.describe()) == list(read)
    assert list(await sr.read_configuration()) == list(config)
    assert list(await sr.describe_configuration()) == list(config)
    assert list(sr.hints.get("fields", [])) == list(hints)


@pytest.mark.parametrize(
    "format, in_read, in_config, in_hints",
    [
        (Format.CONFIG_SIGNAL, False, True, False),
        (Format.HINTED_SIGNAL, True, False, True),
        (Format.UNCACHED_SIGNAL, True, False, False),
        (Format.HINTED_UNCACHED_SIGNAL, True, False, True),
    ],
)
async def test_standard_readable_signal_formats_route_to_expected_verbs(
    format, in_read, in_config, in_hints
):
    sr = StandardReadable(name="sr")
    sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
    sr.sig = sig
    sr.set_readable_format(sig, format)
    name = [sig.name]
    await assert_contributes(
        sr,
        read=name if in_read else [],
        config=name if in_config else [],
        hints=name if in_hints else [],
    )


async def test_standard_readable_child_format_uses_child_verbs():
    inner = StandardReadable(name="inner")
    conf, _ = soft_signal_r_and_setter(int, 0, name="conf")
    inner.conf = conf
    val, _ = soft_signal_r_and_setter(int, 0, name="val")
    inner.val = val
    inner.set_readable_format(conf, Format.CONFIG_SIGNAL)
    inner.set_readable_format(val, Format.HINTED_SIGNAL)

    outer = StandardReadable(name="outer")
    outer.inner = inner
    outer.set_readable_format(inner, Format.CHILD)

    await assert_contributes(
        outer,
        read=[val.name],
        config=[conf.name],
        hints=[val.name],
    )


async def test_standard_readable_child_format_ignores_plain_device():
    sr = StandardReadable(name="sr")
    sr.child = child = Device(name="child")
    sr.set_readable_format(child, Format.CHILD)
    await assert_contributes(sr)


@pytest.mark.parametrize(
    "format",
    [
        Format.CONFIG_SIGNAL,
        Format.HINTED_SIGNAL,
        Format.UNCACHED_SIGNAL,
        Format.HINTED_UNCACHED_SIGNAL,
    ],
)
def test_standard_readable_set_readable_format_raises_signalr_typeerror(format) -> None:
    # A child Device that is not a SignalR
    sr = StandardReadable()
    sr.child = child = Device()

    with pytest.raises(TypeError, match=f"{re.escape(str(child))} is not a SignalR"):
        sr.set_readable_format(child, format)


def test_add_readables_is_deprecated() -> None:
    sr = StandardReadable()
    sr.sig = sig = soft_signal_rw(int)
    with pytest.warns(DeprecationWarning, match="set_readable_format"):
        sr.add_readables([sig], Format.CONFIG_SIGNAL)
    # Still does the job it always did
    assert list(sr.get_readable_formats()) == [(sig, Format.CONFIG_SIGNAL)]


@pytest.mark.parametrize(
    "format, staged",
    [
        (Format.HINTED_SIGNAL, True),
        (Format.CHILD, True),
        (Format.CONFIG_SIGNAL, False),
        (Format.UNCACHED_SIGNAL, False),
        (Format.HINTED_UNCACHED_SIGNAL, False),
    ],
)
async def test_standard_readable_stage_starts_caching_only_for_cached_formats(
    format, staged
):
    # stage() exists to start monitoring, and reading cached raises if it isn't
    sr = StandardReadable(name="sr")
    sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
    sr.sig = sig
    sr.set_readable_format(sig, format)

    await sr.stage()
    if staged:
        assert await sig.read(cached=True)
    else:
        with pytest.raises(RuntimeError, match="not being monitored"):
            await sig.read(cached=True)

    # unstage tears the monitor back down
    await sr.unstage()
    with pytest.raises(RuntimeError, match="not being monitored"):
        await sig.read(cached=True)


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


async def test_a_child_failing_to_stage_cancels_the_other_children():
    parent = StandardReadable(name="parent")
    parent.slow = slow = SlowToStage()
    parent.fails = fails = FailsToStage(ready=slow.staging)
    parent.set_readable_format(slow, Format.CHILD)
    parent.set_readable_format(fails, Format.CHILD)

    with pytest.raises(RuntimeError, match="stage failed"):
        await parent.stage()

    # The slow child does not outlive the failed stage
    assert slow.calls == ["stage", "stage cancelled"]


async def test_unstage_cancels_a_stage_still_running():
    device = SlowToStage(name="device")
    stage = device.stage()
    await device.staging.wait()

    await device.unstage()

    # The stage is cancelled before the unstage hooks run
    assert device.calls == ["stage", "stage cancelled", "unstage"]
    with pytest.raises(asyncio.CancelledError):
        await stage


async def test_set_readable_format_changes_verb_at_runtime():
    # The ophyd v1 `kind` use case from #1394: a signal that is config for one
    # technique and hinted for another, without redefining the Device.
    sr = StandardReadable(name="sr")
    energy, _ = soft_signal_r_and_setter(float, 0.0, name="energy")
    sr.energy = energy

    sr.set_readable_format(energy, Format.CONFIG_SIGNAL)
    await assert_contributes(sr, config=[energy.name])

    sr.set_readable_format(energy, Format.HINTED_SIGNAL)
    await assert_contributes(sr, read=[energy.name], hints=[energy.name])

    sr.set_readable_format(energy, None)
    await assert_contributes(sr)


async def test_get_readable_formats_omits_unregistered_children():
    sr = StandardReadable(name="sr")
    other, _ = soft_signal_r_and_setter(int, 0, name="other")
    sr.other = other
    sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
    sr.sig = sig
    assert list(sr.get_readable_formats()) == []
    sr.set_readable_format(sig, Format.CONFIG_SIGNAL)
    sr.set_readable_format(other, Format.HINTED_SIGNAL)
    # Registration order is preserved, and an unregistered child is absent
    assert list(sr.get_readable_formats()) == [
        (sig, Format.CONFIG_SIGNAL),
        (other, Format.HINTED_SIGNAL),
    ]
    sr.set_readable_format(sig, None)
    assert list(sr.get_readable_formats()) == [(other, Format.HINTED_SIGNAL)]


async def test_set_readable_format_while_iterating_get_readable_formats():
    sr = StandardReadable(name="sr")
    sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
    sr.sig = sig
    other, _ = soft_signal_r_and_setter(int, 0, name="other")
    sr.other = other
    sr.set_readable_format(sig, Format.CONFIG_SIGNAL)
    sr.set_readable_format(other, Format.CONFIG_SIGNAL)

    for signal, _format in sr.get_readable_formats():
        sr.set_readable_format(signal, None)

    assert list(sr.get_readable_formats()) == []


async def test_reset_readable_formats_undoes_runtime_changes():
    class Dev(StandardReadable):
        def __init__(self, name=""):
            self.energy, _ = soft_signal_r_and_setter(float, 0.0, name="energy")
            self.temp, _ = soft_signal_r_and_setter(float, 0.0, name="temp")
            self.set_readable_format(self.energy, Format.CONFIG_SIGNAL)
            self.set_readable_format(self.temp, Format.CONFIG_SIGNAL)
            super().__init__(name=name)

    dev = Dev(name="dev")
    extra, _ = soft_signal_r_and_setter(float, 0.0, name="extra")
    dev.extra = extra
    declared = list(dev.get_readable_formats())

    # Change one, drop one, add one that was never declared
    dev.set_readable_format(dev.energy, Format.HINTED_SIGNAL)
    dev.set_readable_format(dev.temp, None)
    dev.set_readable_format(extra, Format.HINTED_SIGNAL)
    assert list(dev.get_readable_formats()) == [
        (dev.energy, Format.HINTED_SIGNAL),
        (extra, Format.HINTED_SIGNAL),
    ]

    dev.reset_readable_formats()
    assert list(dev.get_readable_formats()) == declared
    # Repeatable, and the baseline is not consumed
    dev.set_readable_format(dev.energy, None)
    dev.reset_readable_formats()
    assert list(dev.get_readable_formats()) == declared


async def test_reset_readable_formats_resets_every_readable_below():
    class Leaf(StandardReadable):
        def __init__(self, name=""):
            with self.add_children_as_readables(Format.CONFIG_SIGNAL):
                self.sig = soft_signal_rw(float)
            super().__init__(name=name)

    root = StandardReadable(name="root")
    root.leaves = leaves = DeviceVector({1: Leaf(), 2: Leaf()})
    root.set_name("root")
    leaf = leaves[2]
    leaf.set_readable_format(leaf.sig, Format.HINTED_SIGNAL)

    root.reset_readable_formats()

    # Reached through the DeviceVector, which is not a StandardReadable
    assert list(leaf.get_readable_formats()) == [(leaf.sig, Format.CONFIG_SIGNAL)]


async def test_reset_readable_formats_keeps_registrations_after_super_init():
    # The reason the baseline is sealed by the metaclass rather than at the end
    # of StandardReadable.__init__: this registration happens after super() and
    # is still part of what the class declares
    class Dev(StandardReadable):
        def __init__(self, name=""):
            super().__init__(name=name)
            self.after, _ = soft_signal_r_and_setter(int, 0, name="after")
            self.set_readable_format(self.after, Format.HINTED_SIGNAL)

    dev = Dev(name="dev")
    expected = [(dev.after, Format.HINTED_SIGNAL)]
    assert list(dev.get_readable_formats()) == expected

    dev.set_readable_format(dev.after, None)
    dev.reset_readable_formats()
    assert list(dev.get_readable_formats()) == expected


async def test_default_readable_formats_are_not_shared_between_instances():
    class Dev(StandardReadable):
        def __init__(self, name=""):
            self.sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
            self.set_readable_format(self.sig, Format.CONFIG_SIGNAL)
            super().__init__(name=name)

    a, b = Dev(name="a"), Dev(name="b")
    a.set_readable_format(a.sig, None)
    a.reset_readable_formats()
    b.reset_readable_formats()
    assert list(a.get_readable_formats()) == [(a.sig, Format.CONFIG_SIGNAL)]
    assert list(b.get_readable_formats()) == [(b.sig, Format.CONFIG_SIGNAL)]


async def test_readables_registered_before_super_init_survive():
    # Devices register children before calling super().__init__(),
    # so the registry must not be created there. It must also be per instance.
    class Dev(StandardReadable):
        def __init__(self, name=""):
            self.sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
            self.set_readable_format(self.sig, Format.HINTED_SIGNAL)
            super().__init__(name=name)

    a, b = Dev(name="a"), Dev(name="b")
    assert list(a.get_readable_formats()) == [(a.sig, Format.HINTED_SIGNAL)]
    assert list(b.get_readable_formats()) == [(b.sig, Format.HINTED_SIGNAL)]

    b.set_readable_format(b.sig, None)
    assert list(a.get_readable_formats()) == [(a.sig, Format.HINTED_SIGNAL)]
    assert list(b.get_readable_formats()) == []


async def test_set_readable_format_keeps_position_when_reformatting():
    # Changing a format must not reorder hints
    sr = StandardReadable(name="sr")
    one, _ = soft_signal_r_and_setter(int, 0, name="one")
    sr.one = one
    two, _ = soft_signal_r_and_setter(int, 0, name="two")
    sr.two = two
    sr.set_readable_format(one, Format.HINTED_SIGNAL)
    sr.set_readable_format(two, Format.HINTED_SIGNAL)
    assert sr.hints == {"fields": [one.name, two.name]}

    sr.set_readable_format(one, Format.HINTED_UNCACHED_SIGNAL)
    assert sr.hints == {"fields": [one.name, two.name]}


@pytest.mark.parametrize("late_first", [False, True])
def test_set_readable_format_keeps_construction_order_when_re_added(
    RE, tmp_path, late_first
):
    # A child registered during construction keeps its position even if removed
    # and re-added, and a child registered later follows the construction ones
    dev = _TwoHinted(name="dev")
    late = soft_signal_rw(int, 0, name="late")
    dev.late = late
    if late_first:
        dev.set_readable_format(late, Format.HINTED_SIGNAL)
    dev.set_readable_format(dev.h1, None)
    dev.set_readable_format(dev.h1, Format.HINTED_SIGNAL)
    if not late_first:
        dev.set_readable_format(late, Format.HINTED_SIGNAL)
    assert dev.hints == {"fields": [dev.h1.name, dev.h2.name, late.name]}

    # The order survives a snapshot round trip onto a fresh device
    provider = YamlSettingsProvider(tmp_path)
    fresh = _TwoHinted(name="fresh")
    fresh_late = soft_signal_rw(int, 0)
    fresh.late = fresh_late
    fresh.set_readable_format(fresh.h2, None)

    def my_plan():
        yield from store_snapshot(provider, "reordered", dev)
        snapshot = yield from retrieve_snapshot(provider, "reordered", fresh)
        yield from apply_readable_formats(snapshot.device, snapshot.formats)

    RE(my_plan())
    assert fresh.hints == {"fields": [fresh.h1.name, fresh.h2.name, fresh_late.name]}


async def test_set_readable_format_affects_staging_of_later_runs():
    sr = StandardReadable(name="sr")
    sig, _ = soft_signal_r_and_setter(int, 0, name="sig")
    sr.sig = sig
    sr.set_readable_format(sig, Format.HINTED_SIGNAL)

    await sr.stage()
    assert await sig.read(cached=True)
    await sr.unstage()

    # Dropping the signal means the next run does not monitor it
    sr.set_readable_format(sig, None)
    await sr.stage()
    with pytest.raises(RuntimeError, match="not being monitored"):
        await sig.read(cached=True)
    await sr.unstage()


@pytest.mark.parametrize(
    "make_child, format, message",
    [
        (lambda: Device(name="child"), Format.CONFIG_SIGNAL, "is not a SignalR"),
        (lambda: DeviceMap[_Axis]({}), Format.CONFIG_SIGNAL, "is not a SignalR"),
        (lambda: DeviceMap({"x": _Axis()}), Format.HINTED_SIGNAL, "is not a SignalR"),
        (lambda: DeviceVector({}), Format.CHILD, "is empty: declare its entry type"),
        (
            lambda: DeviceVector[DeviceVector[SignalR]]({}),
            Format.CHILD,
            "holds containers",
        ),
        (lambda: DeviceVector({1: DeviceVector({})}), Format.CHILD, "holds containers"),
    ],
)
def test_set_readable_format_rejects_a_child_that_cannot_contribute(
    make_child, format, message
):
    """Refuse a format that a child, or what a container holds, cannot take."""
    sr = StandardReadable(name="sr")
    sr.child = child = make_child()
    with pytest.raises(TypeError, match=message):
        sr.set_readable_format(child, format)


@pytest.mark.parametrize(
    "pass_signal, format, message",
    [
        (True, "CONFIG_SIGNAL", "'CONFIG_SIGNAL' is not a StandardReadableFormat"),
        (False, Format.CHILD, "'sig' is not a Device"),
    ],
)
async def test_set_readable_format_rejects_wrong_types(pass_signal, format, message):
    sr = StandardReadable(name="sr")
    sr.sig = sig = soft_signal_rw(float, 1.0)
    child = sig if pass_signal else "sig"

    with pytest.raises(TypeError, match=message):
        sr.set_readable_format(child, format)  # type: ignore
    assert list(sr.get_readable_formats()) == []


async def test_get_readable_formats_can_include_removed_defaults():
    mono = _Mono(name="mono")
    mono.set_readable_format(mono.energy, Format.HINTED_SIGNAL)
    mono.set_readable_format(mono.slit, None)
    # A child that was never a default is not reported when removed
    extra = soft_signal_rw(float, 3.0)
    mono.extra = extra
    mono.set_readable_format(extra, Format.CHILD)
    mono.set_readable_format(extra, None)

    assert list(mono.get_readable_formats(include_removed=True)) == [
        (mono.energy, Format.HINTED_SIGNAL),
        (mono.slit, None),
    ]
    assert list(mono.get_readable_formats()) == [(mono.energy, Format.HINTED_SIGNAL)]


@pytest.mark.parametrize(
    "within_self, warns",
    [(True, False), (False, True)],
)
async def test_set_readable_format_warns_after_construction_for_a_child_outside_self(
    within_self, warns
):
    mono = _Mono(name="mono")
    other = soft_signal_rw(float, 3.0, name="other")
    child = mono.energy if within_self else other

    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        mono.set_readable_format(child, Format.HINTED_SIGNAL)

    assert [str(w.message) for w in record] == (
        [
            "mono: other is not within mono, "
            "so its format will not be stored in snapshots"
        ]
        if warns
        else []
    )
    assert not warns or record[0].filename == __file__


@pytest.mark.parametrize(
    "match, recurse_on_match, expected",
    [
        (
            tuple(Format),
            True,
            [
                ("outer-inner", Format.CHILD),
                ("outer-inner-config", Format.CONFIG_SIGNAL),
                ("outer-inner-readbacks-1", Format.HINTED_SIGNAL),
                ("outer-inner-readbacks-2", Format.HINTED_SIGNAL),
                ("outer-inner-plain", Format.CHILD),
                ("outer-config", Format.CONFIG_SIGNAL),
            ],
        ),
        (
            [Format.CONFIG_SIGNAL],
            True,
            [
                ("outer-inner-config", Format.CONFIG_SIGNAL),
                ("outer-config", Format.CONFIG_SIGNAL),
            ],
        ),
        (
            [Format.HINTED_SIGNAL],
            True,
            [
                ("outer-inner-readbacks-1", Format.HINTED_SIGNAL),
                ("outer-inner-readbacks-2", Format.HINTED_SIGNAL),
            ],
        ),
        (
            [Format.CHILD],
            True,
            [("outer-inner", Format.CHILD), ("outer-inner-plain", Format.CHILD)],
        ),
        ([Format.CHILD], False, [("outer-inner", Format.CHILD)]),
    ],
)
def test_walk_readable_formats_follows_the_readable_tree(
    match, recurse_on_match, expected
):
    """Walk the registered children, not the Device tree, below a StandardReadable."""
    outer = _Outer(name="outer")

    found = walk_readable_formats(outer, match, recurse_on_match)

    assert [(device.name, format) for device, format in found.items()] == expected


def test_walk_readable_formats_finds_the_readables_below_a_plain_device():
    """Walk the nearest StandardReadables below a root that is not one."""
    composite = _Composite(name="composite")

    found = walk_readable_formats(composite, [Format.CONFIG_SIGNAL])

    assert [device.name for device in found] == [
        "composite-axis-limit",
        "composite-holder-inner-config",
    ]


async def test_containers_contribute_the_entries_they_hold_when_a_verb_runs():
    """Contribute entries added to containers after they were registered."""
    stage = _Stage()
    stage.set_readable_format(stage.settings, Format.CONFIG_SIGNAL)
    # what a connector does at connect
    stage.axes["x"] = _Axis()
    stage.readbacks[1] = soft_signal_r_and_setter(float, 3.0)[0]
    stage.settings["gain"] = soft_signal_rw(float, 2.0)
    stage.set_name("stage")

    assert sorted(await stage.describe_configuration()) == [
        "stage-axes-x-limit",
        "stage-settings-gain",
    ]
    assert sorted(await stage.read_configuration()) == [
        "stage-axes-x-limit",
        "stage-settings-gain",
    ]
    assert list(await stage.describe()) == ["stage-readbacks-1"]
    assert list(await stage.read()) == ["stage-readbacks-1"]
    assert stage.hints == {"fields": ["stage-readbacks-1"]}
    config_signals = walk_readable_formats(stage, [Format.CONFIG_SIGNAL])
    assert sorted(signal.name for signal in config_signals) == [
        "stage-axes-x-limit",
        "stage-settings-gain",
    ]
    await stage.stage()
    assert await stage.readbacks[1].read(cached=True)
    await stage.unstage()


@pytest.mark.parametrize("format", [Format.HINTED_SIGNAL, None])
@pytest.mark.parametrize(
    "container, key",
    [(lambda stage: stage.settings, "gain"), (lambda stage: stage.readbacks, 1)],
)
def test_an_entry_of_a_registered_container_cannot_take_a_format(
    container, key, format
):
    """Refuse to set or remove the format of an entry of a registered container."""
    stage = _Stage(name="stage")
    stage.set_readable_format(stage.settings, Format.CONFIG_SIGNAL)
    container(stage)[key] = entry = soft_signal_rw(float, 4.0)

    with pytest.raises(ValueError, match="is an entry of"):
        stage.set_readable_format(entry, format)


async def test_a_member_of_a_registered_vector_can_take_a_format():
    """Accept a format for a signal declared on a vector, which is no entry."""

    class VectorWithMember(DeviceVector[SignalRW[bool]]):
        def __init__(self) -> None:
            self.member = soft_signal_rw(bool)
            super().__init__({})

    sr = StandardReadable(name="sr")
    sr.vector = vector = VectorWithMember()
    sr.set_readable_format(vector, Format.CONFIG_SIGNAL)
    sr.set_readable_format(vector.member, Format.CONFIG_SIGNAL)
    vector[1] = soft_signal_rw(bool)
    sr.set_name("sr")

    assert sorted(await sr.read_configuration()) == ["sr-vector-1", "sr-vector-member"]


def test_a_container_holding_a_registered_entry_cannot_take_a_format():
    """Refuse a format for a container while one of its entries has its own."""
    stage = _Stage(name="stage")
    stage.settings["gain"] = gain = soft_signal_rw(float, 4.0)
    stage.set_readable_format(gain, Format.HINTED_SIGNAL)

    with pytest.raises(ValueError, match="holds registered entries"):
        stage.set_readable_format(stage.settings, Format.CONFIG_SIGNAL)


async def test_a_container_answering_the_verbs_itself_is_not_expanded():
    """Contribute the configuration of a container that defines its own."""

    class Settings(DeviceMap[SignalR[float]]):
        async def read_configuration(self):
            return await merge_gathered_dicts([s.read() for s in self.values()])

        async def describe_configuration(self):
            return await merge_gathered_dicts([s.describe() for s in self.values()])

    sr = StandardReadable(name="board")
    sr.settings = settings = Settings({})
    sr.set_readable_format(settings, Format.CHILD)
    settings["gain"] = soft_signal_rw(float, 4.0)
    sr.set_name("board")

    assert list(await sr.read_configuration()) == ["board-settings-gain"]
    assert await sr.read() == {}


def test_a_container_format_survives_a_snapshot_round_trip(RE, tmp_path):
    """Store and load a format given to a container after construction."""
    provider = YamlSettingsProvider(tmp_path)
    stage = _Stage(name="stage")
    stage.set_readable_format(stage.settings, Format.CONFIG_SIGNAL)
    fresh = _Stage(name="fresh")

    def my_plan():
        yield from store_snapshot(provider, "container", stage)
        snapshot = yield from retrieve_snapshot(provider, "container", fresh)
        yield from apply_readable_formats(snapshot.device, snapshot.formats)

    RE(my_plan())
    assert (fresh.settings, Format.CONFIG_SIGNAL) in list(fresh.get_readable_formats())


@pytest.mark.parametrize(
    "writers_class", [WritersWithMemberFirst, WritersWithMemberAfter]
)
async def test_a_readable_device_vector_contributes_its_members_and_entries(
    writers_class,
):
    """Read a readable DeviceVector's members and entries, alone and in a parent."""
    odin = WritersHolder(writers_class(num_writers=2), name="odin")
    entries = ["odin-writers-1-frames_written", "odin-writers-2-frames_written"]

    for device in (odin, odin.writers):
        assert list(await device.describe()) == entries
        assert list(await device.read()) == entries
        assert list(await device.describe_configuration()) == [
            "odin-writers-chunk_size"
        ]
        assert list(await device.read_configuration()) == ["odin-writers-chunk_size"]
        assert device.hints == {"fields": entries}


async def test_a_readable_device_map_contributes_its_entries():
    """Read the entries of a readable DeviceMap in a parent."""
    odin = WritersHolder(WritersByName(), name="odin")

    assert list(await odin.read()) == [
        "odin-writers-a-frames_written",
        "odin-writers-b-frames_written",
    ]


def test_walking_one_level_expands_containers():
    """Walk the entries of containers, and of a readable that is a container."""
    stage = _Stage()
    stage.set_readable_format(stage.settings, Format.CONFIG_SIGNAL)
    stage.axes["x"] = x = _Axis()
    stage.readbacks[1] = readback = soft_signal_r_and_setter(float)[0]
    stage.settings["gain"] = gain = soft_signal_rw(float)
    writers = WritersWithMemberFirst(num_writers=2)

    assert list(walk_readable_formats(stage, recurse_on_match=False).items()) == [
        (x, Format.CHILD),
        (readback, Format.HINTED_SIGNAL),
        (gain, Format.CONFIG_SIGNAL),
    ]
    assert list(walk_readable_formats(writers, recurse_on_match=False).items()) == [
        (writers.chunk_size, Format.CONFIG_SIGNAL),
        (writers[1], Format.CHILD),
        (writers[2], Format.CHILD),
    ]
    assert walk_readable_formats(stage.settings, recurse_on_match=False) == {}


@pytest.mark.parametrize(
    "writers", [lambda: WritersWithMemberAfter(num_writers=1), WritersByName]
)
def test_an_entry_of_a_readable_container_cannot_take_a_format(writers):
    """Refuse a format a readable container sets for one of its own entries."""
    container = writers()

    with pytest.raises(ValueError, match="is an entry of"):
        container.set_readable_format(list(container.values())[0], Format.CHILD)


def test_a_readable_container_cannot_take_a_signal_format():
    """Refuse a signal format for a container that is a StandardReadable."""

    class Signals(DeviceVector[SignalR[int]], StandardReadable):
        pass

    sr = StandardReadable()
    sr.signals = signals = Signals({1: soft_signal_rw(int)})

    with pytest.raises(TypeError, match="is a StandardReadable"):
        sr.set_readable_format(signals, Format.HINTED_SIGNAL)


def test_a_readable_container_snapshot_holds_its_member_formats_only(RE, tmp_path):
    """Store a readable container's member formats and load them with more entries."""
    provider = YamlSettingsProvider(tmp_path)
    stored = SignalsWithMember(num_signals=2, name="stored")
    stored.set_readable_format(stored.member, Format.HINTED_SIGNAL)
    fresh = SignalsWithMember(num_signals=3, name="fresh")

    def my_plan():
        yield from store_snapshot(provider, "container", stored)
        snapshot = yield from retrieve_snapshot(provider, "container", fresh)
        assert snapshot.formats == {fresh: {fresh.member: Format.HINTED_SIGNAL}}
        yield from apply_readable_formats(snapshot.device, snapshot.formats)

    RE(my_plan())
    assert list(fresh.get_readable_formats()) == [(fresh.member, Format.HINTED_SIGNAL)]


class _Suppressing(StandardReadable):
    """A readable that is told which names to suppress, as a detector would."""

    def __init__(self, name: str = ""):
        self.suppressed: dict[str, DataKey] = {}
        super().__init__(name)
        self._suppressed_datakeys_funcs += (lambda: self.suppressed,)


class _Pair(StandardReadable):
    """A child that reads two hinted signals, to be suppressed from its parent."""

    def __init__(self, name: str = ""):
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.one = soft_signal_rw(int, 1)
            self.two = soft_signal_rw(int, 2)
        super().__init__(name)


async def _suppressing(suppressed: dict[str, DataKey]) -> _Suppressing:
    sr = _Suppressing("sr")
    sr.pair = pair = _Pair()
    sr.sig = sig = soft_signal_rw(int, 3)
    sr.set_readable_format(pair, Format.CHILD)
    sr.set_readable_format(sig, Format.HINTED_SIGNAL)
    sr.set_name("sr")
    await sr.connect(mock=True)
    sr.suppressed = suppressed
    return sr


async def _datakeys() -> dict[str, DataKey]:
    return await (await _suppressing({})).describe()


@pytest.mark.parametrize("suppressed_name", ["sr-sig", "sr-pair-two"])
async def test_a_replaced_name_is_dropped_from_read_and_describe_but_kept_in_hints(
    suppressed_name: str,
):
    replacement = (await _datakeys())[suppressed_name]
    sr = await _suppressing({suppressed_name: replacement})

    expected = {"sr-pair-one", "sr-pair-two", "sr-sig"} - {suppressed_name}
    assert set(await sr.read()) == expected
    assert set(await sr.describe()) == expected
    assert sr.hints == {"fields": ["sr-pair-one", "sr-pair-two", "sr-sig"]}


async def test_a_replacement_of_a_different_dtype_is_a_duplicate_datakey():
    replacement = (await _datakeys())["sr-sig"]
    replacement["dtype_numpy"] = "<f8"
    sr = await _suppressing({"sr-sig": replacement})

    with pytest.raises(ValueError, match=r"duplicate datakeys \['sr-sig'\]"):
        await sr.describe()
