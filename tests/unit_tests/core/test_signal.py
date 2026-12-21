import asyncio
import logging
import re
import time
from asyncio import Event
from functools import partial
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, call, patch

import numpy as np
import numpy.typing as npt
import pytest
from bluesky.protocols import Reading
from event_model import DataKey

from ophyd_async.core import (
    Array1D,
    AsyncReadable,
    Device,
    DeviceMock,
    SignalR,
    SignalRW,
    SignalX,
    SoftSignalBackend,
    StandardReadable,
    StrictEnum,
    callback_on_mock_put,
    default_mock_class,
    init_devices,
    set_and_wait_for_other_value,
    set_and_wait_for_value,
    set_mock_put_proceeds,
    set_mock_value,
    soft_signal_r_and_setter,
    soft_signal_rw,
    wait_for_value,
    walk_devices,
    walk_rw_signals,
    walk_signal_sources,
)
from ophyd_async.core import (
    StandardReadableFormat as Format,
)

# _SignalCache is the internal object behind Signal.subscribe_reading()/caching -
# a caller gets one automatically, never constructs it directly. Tested
# here (test_get_reading_runtime_error/test_notify_runtime_error) to
# exercise internal error paths that aren't otherwise reachable from the
# public Signal surface - checked, nothing here looks missing from the
# public interface.
from ophyd_async.core._signal import (  # noqa: PLC2701
    _SignalCache,
)
from ophyd_async.epics.core import epics_signal_r, epics_signal_rw

# get_signal_backend_type is the internal ca:/pva: prefix-to-backend-class
# dispatch epics_signal_rw uses under the hood - a caller only ever sees
# the prefix-based PV string, never the protocol/backend-class mapping
# directly - checked, nothing here looks missing from the public interface.
from ophyd_async.epics.core._signal import get_signal_backend_type  # noqa: PLC2701
from ophyd_async.testing import (
    ExampleEnum,
    ExampleSubsetEnum,
    ExampleSupersetEnum,
    ExampleTable,
    OneOfEverythingDevice,
    assert_configuration,
    assert_reading,
    assert_value,
    partial_reading,
    wait_for_pending_wakeups,
)

_array_vals = {
    "int8a": np.array([-128, 127, 0, 1, 2, 3, 4], dtype=np.int8),
    "uint8a": np.array([0, 255, 0, 1, 2, 3, 4], dtype=np.uint8),
    "int16a": np.array([-32768, 32767, 0, 1, 2, 3, 4], dtype=np.int16),
    "uint16a": np.array([0, 65535, 0, 1, 2, 3, 4], dtype=np.uint16),
    "int32a": np.array([-2147483648, 2147483647, 0, 1, 2, 3, 4], dtype=np.int32),
    "uint32a": np.array([0, 4294967295, 0, 1, 2, 3, 4], dtype=np.uint32),
    "int64a": np.array(
        [-9223372036854775808, 9223372036854775807, 0, 1, 2, 3, 4],
        dtype=np.int64,
    ),
    "uint64a": np.array([0, 18446744073709551615, 0, 1, 2, 3, 4], dtype=np.uint64),
    "float32a": np.array(
        [
            -3.4028235e38,
            3.4028235e38,
            1.1754944e-38,
            1.4012985e-45,
            0.0000000e00,
            1.2340000e00,
            2.3400000e05,
            3.4499999e-06,
        ],
        dtype=np.float32,
    ),
    "float64a": np.array(
        [
            -1.79769313e308,
            1.79769313e308,
            2.22507386e-308,
            4.94065646e-324,
            0.00000000e000,
            1.23400000e000,
            2.34000000e005,
            3.45000000e-006,
        ],
        dtype=np.float64,
    ),
    "boola": np.array([False, False, True]),
}


@pytest.fixture
async def one_of_everything_device():
    device = OneOfEverythingDevice("everything-device")
    await device.connect()
    return device


def num_occurrences(substring: str, string: str) -> int:
    return len(list(re.finditer(re.escape(substring), string)))


def test_cannot_add_child_to_signal():
    signal = soft_signal_rw(str)
    with pytest.raises(
        KeyError,
        match="Cannot add Device or Signal child foo=<.*> of Signal, "
        "make a subclass of Device instead",
    ):
        signal.foo = signal


async def test_signal_connects_to_previous_backend(caplog):
    caplog.set_level(logging.DEBUG)
    signal = soft_signal_rw(int)
    mock_connect = Mock(side_effect=signal._connector.backend.connect)
    signal._connector.backend.connect = mock_connect
    await signal.connect()
    assert mock_connect.call_count == 1
    assert num_occurrences(f"Connecting to {signal.source}", caplog.text) == 1
    await asyncio.gather(signal.connect(), signal.connect(), signal.connect())
    assert mock_connect.call_count == 1
    assert num_occurrences(f"Connecting to {signal.source}", caplog.text) == 1


async def test_signal_connects_with_force_reconnect(caplog):
    caplog.set_level(logging.DEBUG)
    signal = soft_signal_rw(int)
    await signal.connect()
    assert num_occurrences(f"Connecting to {signal.source}", caplog.text) == 1
    await signal.connect(force_reconnect=True)
    assert num_occurrences(f"Connecting to {signal.source}", caplog.text) == 2


async def time_taken_by(coro) -> float:
    start = time.monotonic()
    await coro
    return time.monotonic() - start


async def test_set_and_wait_for_value_same_set_as_read():
    signal = epics_signal_rw(int, "pva://pv", name="signal")
    await signal.connect(mock=True)
    assert await signal.get_value() == 0
    set_mock_put_proceeds(signal, False)

    do_read_set = Event()
    callback_on_mock_put(signal, lambda *args, **kwargs: do_read_set.set())

    async def wait_and_set_proceeds():
        await do_read_set.wait()
        set_mock_put_proceeds(signal, True)

    async def check_set_and_wait():
        # A generous timeout: the mock put genuinely completes and the
        # signal reaches 1, so the wait always succeeds - it just needs the
        # put-callback propagation to finish before the timeout fires. A
        # tight timeout (e.g. 0.1s) can let the wait time out first on a
        # slow event loop, surfacing TimeoutError instead of the expected
        # match.
        await (await set_and_wait_for_value(signal, 1, timeout=1.0))

    assert await signal.get_value() == 0
    await asyncio.gather(wait_and_set_proceeds(), check_set_and_wait())
    assert await signal.get_value() == 1


async def test_set_and_wait_for_value_same_set_and_read_times_out():
    signal = epics_signal_rw(int, "pva://pv", name="signal")
    await signal.connect(mock=True)
    assert await signal.get_value() == 0
    callback_on_mock_put(signal, lambda v: v + 2)

    with pytest.raises(asyncio.TimeoutError):
        await set_and_wait_for_value(signal, 1, timeout=0.1)


async def test_set_and_wait_for_value_waits_for_error():
    signal = epics_signal_rw(int, "pva://pv", name="signal")
    await signal.connect(mock=True)

    def fail(v):
        raise RuntimeError("Bad")

    callback_on_mock_put(signal, fail)
    # A generous timeout: the put raises immediately, so the RuntimeError wins
    # the race against the internal wait timeout deterministically. A tight
    # timeout (e.g. 0.1s) can let the wait time out first on a slow event loop
    # (seen on Windows/Python 3.14), surfacing TimeoutError instead.
    with pytest.raises(RuntimeError, match="Bad"):
        await set_and_wait_for_value(signal, 1, timeout=1.0)


async def test_set_and_wait_for_value_different_set_and_read():
    set_signal = epics_signal_rw(int, "pva://set", name="set-signal")
    match_signal = epics_signal_r(str, "pva://read", name="match-signal")
    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    do_read_set = Event()

    callback_on_mock_put(set_signal, lambda *args, **kwargs: do_read_set.set())

    async def wait_and_set_read():
        await do_read_set.wait()
        set_mock_value(match_signal, "test")

    async def check_set_and_wait():
        status = await set_and_wait_for_other_value(
            set_signal,
            1,
            match_signal,
            "test",
            timeout=100,
            wait_for_set_completion=True,
        )
        assert await match_signal.get_value() == "test"
        assert status.done

    await asyncio.gather(wait_and_set_read(), check_set_and_wait())
    assert await set_signal.get_value() == 1


async def test_set_and_wait_behavior_with_wait_for_set_completion_false():
    set_signal = epics_signal_rw(int, "pva://set", name="set-signal")
    match_signal = epics_signal_r(str, "pva://read", name="match-signal")
    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)
    set_mock_put_proceeds(set_signal, False)

    do_read_set = Event()

    callback_on_mock_put(set_signal, lambda *args, **kwargs: do_read_set.set())

    async def wait_and_set_read():
        await do_read_set.wait()
        set_mock_value(match_signal, "test")

    async def check_set_and_wait():
        status = await set_and_wait_for_other_value(
            set_signal,
            1,
            match_signal,
            "test",
            timeout=10,
            wait_for_set_completion=False,
        )
        assert not status.done
        assert await match_signal.get_value() == "test"
        set_mock_put_proceeds(set_signal, True)
        await status
        assert status.done
        assert await set_signal.get_value() == 1

    await asyncio.gather(wait_and_set_read(), check_set_and_wait())
    assert await set_signal.get_value() == 1


async def test_set_and_wait_for_value_different_set_and_read_times_out():
    set_signal = epics_signal_rw(int, "pva://set", name="set-signal")
    match_signal = epics_signal_r(str, "pva://read", name="match-signal")
    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    do_read_set = Event()

    callback_on_mock_put(set_signal, lambda *args, **kwargs: do_read_set.set())

    async def wait_and_set_read():
        await do_read_set.wait()
        set_mock_value(match_signal, "not_test")

    async def check_set_and_wait():
        await (
            await set_and_wait_for_other_value(
                set_signal, 1, match_signal, "test", timeout=0.1
            )
        )

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.gather(wait_and_set_read(), check_set_and_wait())


async def wait_for_sets_left_running(
    before: set[asyncio.Task], timeout: float = 2.0
) -> None:
    # When the match wait fails, set_and_wait_for_other_value deliberately
    # leaves the set running - the put is the operation the control system is
    # performing, and stopping it is the caller's job (`unstage()` for a
    # detector), not this function's. It doesn't return the status on that
    # path, so a test can't await the set; wait for the loop to finish it
    # instead, rather than leaving it for fail_test_on_unclosed_tasks to trip
    # over whenever a loaded runner is slow enough (the 3.14 CI failures).
    async with asyncio.timeout(timeout):
        while any(not task.done() for task in asyncio.all_tasks() - before):
            await asyncio.sleep(0.01)


@pytest.mark.timeout(3)
async def test_status_of_set_and_wait_for_value():
    set_signal = epics_signal_rw(int, "pva://signal")
    match_signal = epics_signal_rw(int, "pva://match_signal")

    async def set_match_signal_after_delay(value: Any, **kwargs):
        await asyncio.sleep(0.2)
        await match_signal.set(value / 2)
        await asyncio.sleep(0.001)

    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)
    callback_on_mock_put(set_signal, set_match_signal_after_delay)
    before = asyncio.all_tasks()

    status = await set_and_wait_for_value(set_signal, 2)
    assert status.done

    with pytest.raises(asyncio.TimeoutError):
        status = await set_and_wait_for_value(set_signal, 4, timeout=0.05)

    with pytest.raises(asyncio.TimeoutError):
        status = await set_and_wait_for_value(
            set_signal, 8, timeout=0.05, wait_for_set_completion=False
        )

    status = await set_and_wait_for_other_value(set_signal, 32, match_signal, 16)
    assert status.done

    status = await set_and_wait_for_other_value(
        set_signal, 30, match_signal, 15, wait_for_set_completion=False
    )
    assert not status.done
    await status

    with pytest.raises(asyncio.TimeoutError):
        status = await set_and_wait_for_other_value(
            set_signal, 30, match_signal, -1, timeout=0.05
        )

    # The timeouts above each leave their set running; a starved loop is what
    # made one of them outlive the test on the 3.14 runners.
    await wait_for_sets_left_running(before)


@pytest.mark.timeout(3)
async def test_set_and_wait_for_other_value_keeps_the_set_running_past_the_match():
    # A match timeout does not cancel the set. The put is the operation the
    # control system is performing - for a detector the put to `acquire` *is*
    # the acquisition - so stopping it means telling the hardware, which is
    # `unstage()` -> `ensure_stopped()` -> `stop_busy_record()`. Cancelling the
    # task here would abandon the put with the detector still acquiring.
    set_signal = epics_signal_rw(int, "pva://signal")
    match_signal = epics_signal_rw(int, "pva://match_signal")
    put_finished = asyncio.Event()

    async def set_slower_than_the_match_timeout(value: Any, **kwargs):
        await asyncio.sleep(0.3)
        put_finished.set()

    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)
    callback_on_mock_put(set_signal, set_slower_than_the_match_timeout)
    before = asyncio.all_tasks()

    with pytest.raises(asyncio.TimeoutError):
        await set_and_wait_for_other_value(
            set_signal, 30, match_signal, -1, timeout=0.05
        )

    # The set is still in flight, and completes on its own afterwards rather
    # than being abandoned part way through.
    assert not put_finished.is_set()
    await wait_for_sets_left_running(before)
    assert put_finished.is_set()


@pytest.mark.timeout(3)
async def test_callable_match_value_set_and_wait_for_value():
    set_signal = epics_signal_rw(int, "pva://signal")
    match_signal = epics_signal_rw(int, "pva://match_signal")

    async def set_match_signal_after_delay(value: Any, **kwargs):
        await asyncio.sleep(0.2)
        await match_signal.set(value / 2)

    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)
    callback_on_mock_put(set_signal, set_match_signal_after_delay)
    before = asyncio.all_tasks()

    def _equals_x(value, x):
        return value == x

    status = await set_and_wait_for_value(
        set_signal, 10, lambda val: _equals_x(val, 10)
    )
    assert status.done

    status = await set_and_wait_for_other_value(
        set_signal, 20, match_signal, lambda val: _equals_x(val, 10)
    )
    assert status.done

    with pytest.raises(asyncio.TimeoutError):
        status = await set_and_wait_for_other_value(
            set_signal, 30, match_signal, lambda val: _equals_x(val, -1), timeout=0.05
        )

    # The timed-out set is left running, as in the test above.
    await wait_for_sets_left_running(before)


async def test_given_callable_has_no_name_then_matcher_still_gives_timeout_error():
    set_signal = epics_signal_rw(int, "pva://signal")
    match_signal = epics_signal_rw(int, "pva://match_signal", name="m")

    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    class NoNameCallable:
        def __call__(self, val):
            return val == 20

    with pytest.raises(
        asyncio.TimeoutError,
        match="m didn't match <NoNameCallable> in 0.1s, last value 0",
    ):
        await set_and_wait_for_other_value(
            set_signal, 20, match_signal, NoNameCallable(), timeout=0.1
        )


async def test_partial_matcher_still_gives_timeout_error():
    set_signal = epics_signal_rw(int, "pva://signal")
    match_signal = epics_signal_rw(int, "pva://match_signal")

    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    with pytest.raises(asyncio.TimeoutError):
        await set_and_wait_for_other_value(
            set_signal, 20, match_signal, partial(lambda x, y: x == y, 20), timeout=0.01
        )


async def test_set_and_wait_for_other_value_gives_helpful_error_with_no_first_value():
    """A match_signal that gives no value within `timeout` raises a TimeoutError
    that says so. observe_value is patched to never yield, so no value arrives."""
    set_signal = epics_signal_rw(int, "pva://signal", name="s")
    match_signal = epics_signal_rw(int, "pva://match_signal", name="m")
    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    async def never_yields(signal):
        # An observe_value() that never produces anything - simulates a
        # monitor that never even sees a first value within the timeout.
        await asyncio.sleep(1000)
        yield  # pragma: no cover - unreachable, just makes this a generator

    with patch("ophyd_async.core._signal.observe_value", never_yields):
        with pytest.raises(
            asyncio.TimeoutError,
            match=re.escape(
                "m didn't provide an initial value within 0.05s, is it connected?"
            ),
        ):
            await set_and_wait_for_other_value(
                set_signal, 1, match_signal, 20, timeout=0.05
            )


async def test_wait_for_value_with_value():
    signal = epics_signal_rw(str, read_pv="pva://signal", name="signal")
    await signal.connect(mock=True)
    await signal.set("blah")

    with pytest.raises(
        asyncio.TimeoutError,
        match="signal didn't match 'something' in 0.1s, last value 'blah'",
    ):
        await wait_for_value(signal, "something", timeout=0.1)
    # Generous upper bound: the value already matches, so this returns
    # almost immediately - the bound only guards against a hang. A tight
    # bound (e.g. 0.1s) can spuriously fail on a slow/loaded runner.
    assert await time_taken_by(wait_for_value(signal, "blah", timeout=2)) < 1.0
    t = asyncio.create_task(
        time_taken_by(wait_for_value(signal, "something else", timeout=2))
    )
    await asyncio.sleep(0.1)
    assert not t.done()
    set_mock_value(signal, "something else")
    # Upper bound loosened generously: after the value is set, the wait
    # should resolve quickly, but a slow/loaded runner can push this past a
    # tight bound. The lower bound still guards that the wait genuinely
    # waited through the 0.1s sleep.
    assert 0.05 < await t < 1.9


async def test_wait_for_value_with_function():
    signal = epics_signal_rw(float, read_pv="pva://signal", name="signal")
    await signal.connect(mock=True)
    set_mock_value(signal, 45.8)

    def less_than_42(v):
        return v < 42

    with pytest.raises(
        asyncio.TimeoutError,
        match="signal didn't match less_than_42 in 0.1s, last value 45.8",
    ):
        await wait_for_value(signal, less_than_42, timeout=0.1)
    t = asyncio.create_task(
        time_taken_by(wait_for_value(signal, less_than_42, timeout=2))
    )
    await asyncio.sleep(0.1)
    assert not t.done()
    set_mock_value(signal, 41)
    # Upper bound loosened generously: after the value is set, the wait
    # should resolve quickly, but a slow/loaded runner can push this past a
    # tight bound. The lower bound still guards that the wait genuinely
    # waited through the 0.1s sleep.
    assert 0.05 < await t < 1.9
    # Generous upper bound: the value already matches, so this returns
    # almost immediately - the bound only guards against a hang. A tight
    # bound (e.g. 0.1s) can spuriously fail on a slow/loaded runner.
    assert await time_taken_by(wait_for_value(signal, less_than_42, timeout=2)) < 1.0


@pytest.mark.parametrize(
    "signal_method,signal_class",
    [(soft_signal_r_and_setter, SignalR), (soft_signal_rw, SignalRW)],
)
async def test_create_soft_signal(signal_method, signal_class):
    signal_name = "TEST-PREFIX:SIGNAL"
    initial_value = "INITIAL"
    if signal_method == soft_signal_r_and_setter:
        signal, _ = signal_method(str, initial_value, signal_name)
    elif signal_method == soft_signal_rw:
        signal = signal_method(str, initial_value, signal_name)
    else:
        raise ValueError(signal_method)
    assert signal.source == f"soft://{signal_name}"
    assert isinstance(signal, signal_class)
    await signal.connect()
    assert isinstance(signal._connector.backend, SoftSignalBackend)
    assert (await signal.get_value()) == initial_value


def test_signal_r_cached():
    signal = soft_signal_r_and_setter(str, "INITIAL", "TEST-PREFIX:SIGNAL")[0]
    assert signal._cache is None
    with pytest.raises(RuntimeError, match=r".* not being monitored"):
        signal._backend_or_cache(cached=True)


class MockEnum(StrictEnum):
    GOOD = "Good"
    OK = "Ok"


class DummyReadableArray(StandardReadable):
    """A demo Readable to produce read and config signal"""

    def __init__(self, prefix: str, name="") -> None:
        # Define some signals
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.int_value = epics_signal_r(int, prefix + "int")
            self.int_array = epics_signal_r(Array1D[np.int8], prefix + "Value")
            self.float_array = epics_signal_r(Array1D[np.float32], prefix + "Value")
        # Set name and signals for read() and read_configuration()
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.str_value = epics_signal_rw(str, prefix + "Value")
            self.strictEnum_value = epics_signal_rw(MockEnum, prefix + "array2")
        super().__init__(name=name)


@pytest.fixture
async def mock_readable():
    async with init_devices(mock=True):
        mock_readable = DummyReadableArray("SIM:READABLE:", name="mock_readable")
    yield mock_readable


async def test_assert_value(mock_readable: DummyReadableArray):
    set_mock_value(mock_readable.int_value, 168)
    await assert_value(mock_readable.int_value, 168)


async def test_assert_reading(mock_readable: DummyReadableArray):
    set_mock_value(mock_readable.int_value, 188)
    set_mock_value(mock_readable.int_array, np.array([1, 2, 4, 7]))
    set_mock_value(mock_readable.float_array, np.array([1.1231, -2.3, 451.15, 6.6233]))

    dummy_reading = {
        "mock_readable-int_value": Reading(
            {"alarm_severity": 0, "timestamp": ANY, "value": 188}
        ),
        "mock_readable-int_array": Reading(
            {"alarm_severity": 0, "timestamp": ANY, "value": [1, 2, 4, 7]}
        ),
        "mock_readable-float_array": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": [1.1231, -2.3, 451.15, 6.6233],
            }
        ),
    }
    await assert_reading(mock_readable, dummy_reading)
    await assert_reading(mock_readable, dummy_reading, full_match=False)


async def test_assert_extra_expected_reading(mock_readable: DummyReadableArray):
    set_mock_value(mock_readable.int_value, 188)
    set_mock_value(mock_readable.int_array, np.array([1, 2, 4, 7]))
    set_mock_value(mock_readable.float_array, np.array([1.1231, -2.3, 451.15, 6.6233]))

    dummy_reading = {
        "mock_readable-int_value": {"value": 188},
        "mock_readable-int_array": {"value": [1, 2, 4, 7]},
        "mock_readable-float_array": {"value": [1.1231, -2.3, 451.15, 6.6233]},
        "bazinga": {"value": 0},
    }
    with pytest.raises(AssertionError, match=r"Right contains 1 more item:\n.*bazinga"):
        await assert_reading(mock_readable, dummy_reading)

    with pytest.raises(AssertionError, match=r"Right contains 1 more item:\n.*bazinga"):
        await assert_reading(mock_readable, dummy_reading, full_match=False)


async def test_assert_partial_reading(mock_readable: DummyReadableArray):
    set_mock_value(mock_readable.int_value, 188)
    set_mock_value(mock_readable.int_array, np.array([1, 2, 4, 7]))
    set_mock_value(mock_readable.float_array, np.array([1.1231, -2.3, 451.15, 6.6233]))

    dummy_reading = {
        "mock_readable-int_value": {"value": 188},
        "mock_readable-int_array": {"value": [1, 2, 4, 7]},
    }
    await assert_reading(mock_readable, dummy_reading, full_match=False)
    with pytest.raises(
        AssertionError, match=r"Left contains 1 more item:\n.*mock_readable-float_array"
    ):
        await assert_reading(mock_readable, dummy_reading)


async def test_assert_reading_optional_fields(
    one_of_everything_device: OneOfEverythingDevice,
):
    # alarm_severity of 0 and timestamp of ANY supplied if none given
    await assert_reading(
        one_of_everything_device.a_int, {"everything-device-a_int": partial_reading(1)}
    )

    with pytest.raises(AssertionError):
        await assert_reading(
            one_of_everything_device.a_int,
            {"everything-device-a_int": {"value": 1, "timestamp": -1}},
        )

    with pytest.raises(AssertionError):
        await assert_reading(
            one_of_everything_device.a_int,
            {"everything-device-a_int": {"value": 1, "alarm_severity": 1}},
        )

    await assert_reading(
        one_of_everything_device.a_int,
        {
            "everything-device-a_int": {
                "value": 1,
                "alarm_severity": 0,
                "timestamp": pytest.approx(time.time(), rel=1e-2),
            }
        },
    )


async def test_assert_configuration_everything(
    one_of_everything_device: OneOfEverythingDevice,
):
    await assert_configuration(
        one_of_everything_device,
        {
            "everything-device-a_int": partial_reading(1),
            "everything-device-a_float": partial_reading(1.234),
            "everything-device-a_str": partial_reading("test_string"),
            "everything-device-a_bool": partial_reading(True),
            "everything-device-a_enum": partial_reading("Bbb"),
            "everything-device-a_subset_enum": partial_reading("Bbb"),
            "everything-device-a_superset_enum": partial_reading("Bbb"),
            "everything-device-boola": partial_reading(_array_vals["boola"]),
            "everything-device-int8a": partial_reading(_array_vals["int8a"]),
            "everything-device-uint8a": partial_reading(_array_vals["uint8a"]),
            "everything-device-int16a": partial_reading(_array_vals["int16a"]),
            "everything-device-uint16a": partial_reading(_array_vals["uint16a"]),
            "everything-device-int32a": partial_reading(_array_vals["int32a"]),
            "everything-device-uint32a": partial_reading(_array_vals["uint32a"]),
            "everything-device-int64a": partial_reading(_array_vals["int64a"]),
            "everything-device-uint64a": partial_reading(_array_vals["uint64a"]),
            "everything-device-float32a": partial_reading(_array_vals["float32a"]),
            "everything-device-float64a": partial_reading(_array_vals["float64a"]),
            "everything-device-stra": partial_reading(["one", "two", "three"]),
            "everything-device-enuma": partial_reading([ExampleEnum.A, ExampleEnum.C]),
            "everything-device-table": partial_reading(
                ExampleTable(
                    a_bool=np.array([False, False, True, True]),
                    a_int=np.array([1, 8, -9, 32], dtype=np.int32),
                    a_float=np.array([1.8, 8.2, -6.0, 32.9887]),
                    a_str=["Hello", "World", "Foo", "Bar"],
                    a_enum=[ExampleEnum.A, ExampleEnum.B, ExampleEnum.A, ExampleEnum.C],
                ),
            ),
            "everything-device-ndarray": partial_reading(
                np.array([[1, 2, 3], [4, 5, 6]])
            ),
        },
    )


async def test_assert_reading_everything(
    one_of_everything_device: OneOfEverythingDevice,
):
    await assert_reading(one_of_everything_device, {})
    await assert_reading(
        one_of_everything_device.a_int,
        {"everything-device-a_int": partial_reading(1)},
    )
    await assert_reading(
        one_of_everything_device.a_float,
        {"everything-device-a_float": partial_reading(1.234)},
    )
    await assert_reading(
        one_of_everything_device.a_str,
        {
            "everything-device-a_str": partial_reading("test_string"),
        },
    )
    await assert_reading(
        one_of_everything_device.a_bool,
        {"everything-device-a_bool": partial_reading(True)},
    )
    await assert_reading(
        one_of_everything_device.a_subset_enum,
        {
            "everything-device-a_subset_enum": partial_reading(ExampleSubsetEnum.B),
        },
    )
    await assert_reading(
        one_of_everything_device.a_superset_enum,
        {
            "everything-device-a_superset_enum": partial_reading(ExampleSupersetEnum.B),
        },
    )
    await assert_reading(
        one_of_everything_device.boola,
        {
            "everything-device-boola": partial_reading(_array_vals["boola"]),
        },
    )
    await assert_reading(
        one_of_everything_device.a_enum,
        {
            "everything-device-a_enum": partial_reading(ExampleEnum.B),
        },
    )
    await assert_reading(
        one_of_everything_device.int8a,
        {
            "everything-device-int8a": partial_reading(_array_vals["int8a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.uint8a,
        {
            "everything-device-uint8a": partial_reading(_array_vals["uint8a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.int16a,
        {
            "everything-device-int16a": partial_reading(_array_vals["int16a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.uint16a,
        {
            "everything-device-uint16a": partial_reading(_array_vals["uint16a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.int32a,
        {
            "everything-device-int32a": partial_reading(_array_vals["int32a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.uint32a,
        {
            "everything-device-uint32a": partial_reading(_array_vals["uint32a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.int64a,
        {
            "everything-device-int64a": partial_reading(_array_vals["int64a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.uint64a,
        {
            "everything-device-uint64a": partial_reading(_array_vals["uint64a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.float32a,
        {
            "everything-device-float32a": partial_reading(_array_vals["float32a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.float64a,
        {
            "everything-device-float64a": partial_reading(_array_vals["float64a"]),
        },
    )
    await assert_reading(
        one_of_everything_device.stra,
        {
            "everything-device-stra": partial_reading(["one", "two", "three"]),
        },
    )
    await assert_reading(
        one_of_everything_device.enuma,
        {
            "everything-device-enuma": partial_reading([ExampleEnum.A, ExampleEnum.C]),
        },
    )
    await assert_reading(
        one_of_everything_device.table,
        {
            "everything-device-table": partial_reading(
                ExampleTable(
                    a_bool=np.array([False, False, True, True], np.bool_),
                    a_int=np.array([1, 8, -9, 32], np.int32),
                    a_float=np.array([1.8, 8.2, -6, 32.9887], np.float64),
                    a_str=["Hello", "World", "Foo", "Bar"],
                    a_enum=[ExampleEnum.A, ExampleEnum.B, ExampleEnum.A, ExampleEnum.C],
                ),
            )
        },
    )
    await assert_reading(
        one_of_everything_device.ndarray,
        {
            "everything-device-ndarray": partial_reading(
                np.array(([1, 2, 3], [4, 5, 6]))
            ),
        },
    )


async def test_assert_reading_default_metadata(
    one_of_everything_device: OneOfEverythingDevice,
):
    await assert_reading(
        one_of_everything_device.a_int,
        {"everything-device-a_int": partial_reading(1)},
    )
    await assert_reading(
        one_of_everything_device.a_int,
        {"everything-device-a_int": {"value": 1, "timestamp": ANY}},
    )
    await assert_reading(
        one_of_everything_device.a_int,
        {
            "everything-device-a_int": {
                "value": 1,
                "timestamp": pytest.approx(time.time(), rel=1e-2),
            }
        },
    )
    await assert_reading(
        one_of_everything_device.a_int,
        {
            "everything-device-a_int": {
                "value": 1,
                "timestamp": pytest.approx(time.time(), rel=1e-2),
                "alarm_severity": 0,
            }
        },
    )
    with pytest.raises(AssertionError):
        await assert_reading(
            one_of_everything_device.a_int,
            {
                "everything-device-a_int": {
                    "value": 1,
                    "timestamp": 2 * time.time(),
                }
            },
        )
    with pytest.raises(AssertionError):
        await assert_reading(
            one_of_everything_device.a_int,
            {"everything-device-a_int": partial_reading(2)},
        )
    with pytest.raises(AssertionError):
        await assert_reading(
            one_of_everything_device.a_int,
            {"everything-device-a_int": {"value": 1, "alarm_severity": 1}},
        )


@pytest.mark.parametrize(
    "int_value, int_array, float_array",
    [
        ([128, np.array([1, 2, 4, 7]), np.array([1.1231, -2.3, 451.15, 6.6233])]),
        ([188, np.array([-5, 2, 4, 7]), np.array([1.1231, -2.3, 451.15, 6.6233])]),
        ([188, np.array([1, 2, 4, 7]), np.array([1.231, -2.3, 451.15, 6.6233])]),
    ],
)
async def test_failed_assert_reading(
    mock_readable: DummyReadableArray, int_value, int_array, float_array
):
    set_mock_value(mock_readable.int_value, 188)
    set_mock_value(mock_readable.int_array, np.array([1, 2, 4, 7]))
    set_mock_value(mock_readable.float_array, np.array([1.1231, -2.3, 451.15, 6.6233]))

    dummy_reading = {
        "mock_readable-int_value": Reading(
            {"alarm_severity": 0, "timestamp": ANY, "value": int_value}
        ),
        "mock_readable-int_array": Reading(
            {"alarm_severity": 0, "timestamp": ANY, "value": int_array}
        ),
        "mock_readable-float_array": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": float_array,
            }
        ),
    }
    with pytest.raises(AssertionError):
        await assert_reading(mock_readable, dummy_reading)


async def test_assert_reading_without_severity():
    class Thing(Device, AsyncReadable):
        async def describe(self) -> dict[str, DataKey]:
            return {}

        async def read(self) -> dict[str, Reading]:
            return {"foo": {"value": 42, "timestamp": 0.1}}

    await assert_reading(Thing(), {"foo": partial_reading(42)})


async def test_assert_configuration(mock_readable: DummyReadableArray):
    set_mock_value(mock_readable.str_value, "haha")
    set_mock_value(mock_readable.strictEnum_value, MockEnum.GOOD)
    dummy_reading = {
        "mock_readable-str_value": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": "haha",
            }
        ),
        "mock_readable-strictEnum_value": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": MockEnum.GOOD,
            }
        ),
    }
    await assert_configuration(mock_readable, dummy_reading)


async def test_assert_value_everything(
    one_of_everything_device: OneOfEverythingDevice,
):
    await assert_value(one_of_everything_device.a_int, 1)
    await assert_value(one_of_everything_device.a_float, 1.234)
    await assert_value(one_of_everything_device.a_str, "test_string")
    await assert_value(one_of_everything_device.a_bool, True)
    # for bools we must provide an array not a list for approx comparison to work
    await assert_value(one_of_everything_device.a_enum, ExampleEnum.B)
    await assert_value(one_of_everything_device.a_subset_enum, ExampleSubsetEnum.B)
    await assert_value(one_of_everything_device.a_superset_enum, ExampleSupersetEnum.B)
    await assert_value(one_of_everything_device.boola, _array_vals["boola"])
    await assert_value(
        one_of_everything_device.int8a,
        _array_vals["int8a"],
    )
    await assert_value(one_of_everything_device.uint8a, _array_vals["uint8a"])
    await assert_value(one_of_everything_device.int16a, _array_vals["int16a"])
    await assert_value(one_of_everything_device.uint16a, _array_vals["uint16a"])
    await assert_value(one_of_everything_device.int32a, _array_vals["int32a"])
    await assert_value(one_of_everything_device.uint32a, _array_vals["uint32a"])
    await assert_value(one_of_everything_device.int64a, _array_vals["int64a"])
    await assert_value(one_of_everything_device.uint64a, _array_vals["uint64a"])
    await assert_value(one_of_everything_device.float32a, _array_vals["float32a"])
    await assert_value(one_of_everything_device.float64a, _array_vals["float64a"])
    await assert_value(one_of_everything_device.stra, ["one", "two", "three"])
    await assert_value(one_of_everything_device.enuma, [ExampleEnum.A, ExampleEnum.C])
    await assert_value(
        one_of_everything_device.table,
        ExampleTable(
            a_bool=np.array([False, False, True, True], np.bool_),
            a_int=np.array([1, 8, -9, 32], np.int32),
            a_float=np.array([1.8, 8.2, -6, 32.9887], np.float64),
            a_str=["Hello", "World", "Foo", "Bar"],
            a_enum=[ExampleEnum.A, ExampleEnum.B, ExampleEnum.A, ExampleEnum.C],
        ),
    )
    await assert_value(
        one_of_everything_device.ndarray, np.array(([1, 2, 3], [4, 5, 6]))
    )


@pytest.mark.parametrize(
    "str_value, enum_value",
    [
        ("ha", MockEnum.OK),
        ("not funny", MockEnum.GOOD),
    ],
)
async def test_assert_configuraion_fail(
    mock_readable: DummyReadableArray, str_value, enum_value
):
    set_mock_value(mock_readable.str_value, "haha")
    set_mock_value(mock_readable.strictEnum_value, MockEnum.GOOD)
    dummy_reading = {
        "mock_readable-mode": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": str_value,
            }
        ),
        "mock_readable-mode2": Reading(
            {
                "alarm_severity": 0,
                "timestamp": ANY,
                "value": enum_value,
            }
        ),
    }
    with pytest.raises(AssertionError):
        await assert_configuration(mock_readable, dummy_reading)


async def test_signal_get_and_set_logging(caplog):
    caplog.set_level(logging.DEBUG)
    mock_signal_rw = epics_signal_rw(int, "pva://mock_signal", name="mock_signal")
    await mock_signal_rw.connect(mock=True)
    await mock_signal_rw.set(value=0)
    assert "Putting value 0 to backend at source" in caplog.text
    assert "Successfully put value 0 to backend at source" in caplog.text
    await mock_signal_rw.get_value()
    assert "get_value() on source" in caplog.text


async def test_subscription_logs(caplog):
    caplog.set_level(logging.DEBUG)
    mock_signal_rw = epics_signal_rw(int, "pva://mock_signal", name="mock_signal")
    await mock_signal_rw.connect(mock=True)
    cbs = []
    mock_signal_rw.subscribe_reading(cbs.append)
    assert "Making subscription" in caplog.text
    mock_signal_rw.clear_sub(cbs.append)
    assert "Closing subscription on source" in caplog.text


class SomeClass:
    def __init__(self):
        self.some_attribute = "some_attribute"

    def some_function(self):
        pass


@pytest.mark.parametrize(
    "datatype,err,epics_err",
    [
        (SomeClass, "Can't make converter for %s", None),
        (object, "Can't make converter for %s", None),
        (dict, "Can't make converter for %s", None),
        (
            npt.NDArray[np.str_],
            "Expected Array1D[dtype] or npt.NDArray[dtype], got %s",
            "Expected Array1D[dtype] or np.ndarray, got npt.NDArray[np.str]",
        ),
        (
            np.ndarray[tuple[int, int], np.dtype[np.float64]],
            "Expected Array1D[dtype] or npt.NDArray[dtype], got %s",
            "Expected Array1D[dtype] or np.ndarray, "
            "got np.ndarray[tuple[int, int], np.dtype[np.float64]]",
        ),
    ],
)
async def test_signal_unknown_datatype(datatype, err, epics_err):
    err_str = re.escape(err % datatype)
    epics_err_str = re.escape(epics_err) if epics_err is not None else err_str
    with pytest.raises(TypeError, match=epics_err_str):
        await epics_signal_rw(datatype, "pva://mock_signal").connect(mock=True)
    with pytest.raises(TypeError, match=epics_err_str):
        await epics_signal_rw(datatype, "ca://mock_signal").connect(mock=True)
    with pytest.raises(TypeError, match=err_str):
        soft_signal_rw(datatype)


async def test_soft_signal_ndarray_can_change_dtype():
    sig = soft_signal_rw(np.ndarray)
    for dtype in (np.int32, np.float64):
        await sig.set(np.arange(4, dtype=dtype))
        assert (await sig.get_value()).dtype == dtype


@pytest.fixture
async def signal_cache() -> _SignalCache[Any]:
    backend = MagicMock()
    signal = MagicMock()
    signal.source = "test_source"
    signal.log.debug = MagicMock()
    cache = _SignalCache(backend, signal)

    # Mock the _valid event to simulate it being set
    cache._valid = AsyncMock()
    cache._valid.wait = AsyncMock()

    return cache


async def test_get_reading_runtime_error(signal_cache: _SignalCache[Any]) -> None:
    with pytest.raises(RuntimeError, match="Monitor not working"):
        await asyncio.wait_for(signal_cache.get_reading(), timeout=1.0)


def test_notify_with_reading(signal_cache):
    mock_function = Mock()
    signal_cache._reading = {"value": 42}
    signal_cache._signal.name = "test_signal"
    signal_cache._notify(mock_function)
    mock_function.assert_called_once_with({"test_signal": partial_reading(42)})


def test_notify_runtime_error(signal_cache: _SignalCache[Any]) -> None:
    function = MagicMock()

    with pytest.raises(RuntimeError, match="Monitor not working"):
        signal_cache._notify(function)


def test_signal_backend_throws_type_error() -> None:
    with pytest.raises(TypeError, match="Unsupported protocol: XYZ"):
        get_signal_backend_type("XYZ")  # type: ignore


async def test_remove_non_existing_listener():
    signal_rw = soft_signal_rw(int, initial_value=4)
    cbs = []
    assert signal_rw.clear_sub(cbs.append) is None


@pytest.mark.parametrize(
    "match, expected",
    [
        (
            None,
            ["int_value", "int_array", "float_array", "str_value", "strictEnum_value"],
        ),
        (
            SignalR,
            ["int_value", "int_array", "float_array", "str_value", "strictEnum_value"],
        ),
        (SignalX, []),
    ],
)
async def test_walk_devices_returns_devices_of_cls(
    mock_readable: DummyReadableArray, match, expected
):
    devices = (
        walk_devices(mock_readable)
        if match is None
        else walk_devices(mock_readable, match=match)
    )

    assert devices == {path: getattr(mock_readable, path) for path in expected}


async def test_walk_rw_signals_is_deprecated(mock_readable: DummyReadableArray):
    with pytest.warns(
        DeprecationWarning, match=r"walk_devices\(device, match=SignalRW\)"
    ):
        signals = walk_rw_signals(mock_readable)

    assert signals == walk_devices(mock_readable, match=SignalRW)


async def test_walk_signal_sources_returns_signal_sources(
    mock_readable: DummyReadableArray,
):
    """
    Test that walk_signal_sources returns correct mapping
    of dotted paths to Signal sources.
    """
    sources = walk_signal_sources(mock_readable)

    expected_sources = {
        "int_value": mock_readable.int_value.source,
        "int_array": mock_readable.int_array.source,
        "float_array": mock_readable.float_array.source,
        "str_value": mock_readable.str_value.source,
        "strictEnum_value": mock_readable.strictEnum_value.source,
    }

    assert sources == expected_sources


async def test_can_unsubscribe_from_subscribe_callback():
    signal = soft_signal_rw(float)
    callback = Mock()

    def unsubscribe_if_one(value):
        if value == 1.0:
            signal.clear_sub(callback)

    callback.side_effect = unsubscribe_if_one
    signal.subscribe_reading(callback)
    signal.subscribe_reading(print)
    await signal.set(1.0)
    await signal.set(2.0)
    assert callback.mock_calls == [
        call({"": {"value": 0.0, "timestamp": ANY, "alarm_severity": 0}}),
        call({"": {"value": 1.0, "timestamp": ANY, "alarm_severity": 0}}),
        call({"": {"value": 2.0, "timestamp": ANY, "alarm_severity": 0}}),
    ]


async def test_soft_signal_rw_with_getter():
    store = [0.0]
    signal = soft_signal_rw(float, getter=lambda: store[0])
    await signal.connect()
    store[0] = 42.0
    assert await signal.get_value() == pytest.approx(42.0)


async def test_soft_signal_rw_with_setter():
    store: list[Any] = [0.0]
    signal = soft_signal_rw(float, setter=lambda v: store.__setitem__(0, v))
    await signal.connect()
    await signal.set(7.0)
    assert store[0] == pytest.approx(7.0)


async def test_soft_signal_rw_with_getter_and_setter():
    store: list[Any] = [0.0]
    signal = soft_signal_rw(
        float,
        setter=lambda v: store.__setitem__(0, v),
        getter=lambda: store[0],
    )
    await signal.connect()
    await signal.set(3.0)
    store[0] = 99.0  # external change
    assert await signal.get_value() == pytest.approx(99.0)


async def test_soft_signal_rw_with_poll_period():
    store = [0.0]
    signal = soft_signal_rw(float, getter=lambda: store[0], poll_period=0.05)
    await signal.connect()

    updates: asyncio.Queue = asyncio.Queue()
    signal.subscribe_reading(updates.put_nowait)

    await updates.get()  # consume initial

    store[0] = 5.0
    reading = await asyncio.wait_for(updates.get(), timeout=1.0)
    assert reading[signal.name]["value"] == pytest.approx(5.0)

    signal.clear_sub(updates.put_nowait)


async def test_soft_signal_rw_poll_period_without_getter_raises():
    with pytest.raises(ValueError, match="poll_period requires a getter"):
        soft_signal_rw(float, poll_period=0.1)


async def test_soft_signal_r_and_setter_with_getter():
    store = [0.0]
    signal, set_value = soft_signal_r_and_setter(float, getter=lambda: store[0])
    await signal.connect()
    store[0] = 42.0
    assert await signal.get_value() == pytest.approx(42.0)
    # set_value still works independently of the getter
    set_value(99.0)
    backend = signal._connector.backend
    assert isinstance(backend, SoftSignalBackend)
    assert backend.reading["value"] == pytest.approx(99.0)


async def test_soft_signal_r_and_setter_with_poll_period():
    store = [0.0]
    signal, _ = soft_signal_r_and_setter(
        float, getter=lambda: store[0], poll_period=0.05
    )
    await signal.connect()

    updates: asyncio.Queue = asyncio.Queue()
    signal.subscribe_reading(updates.put_nowait)

    await updates.get()  # consume initial

    store[0] = 7.0
    reading = await asyncio.wait_for(updates.get(), timeout=1.0)
    assert reading[signal.name]["value"] == pytest.approx(7.0)

    signal.clear_sub(updates.put_nowait)


async def test_soft_signal_r_and_setter_poll_period_without_getter_raises():
    with pytest.raises(ValueError, match="poll_period requires a getter"):
        soft_signal_r_and_setter(float, poll_period=0.1)


@pytest.mark.parametrize(
    "make_signal",
    [
        lambda: epics_signal_rw(float, "PV:X"),
        lambda: soft_signal_rw(float),
    ],
    ids=["epics", "soft"],
)
async def test_mock_reconnect_allows_new_subscriptions_and_cached_reads(make_signal):
    sig = make_signal()
    await sig.connect(mock=True)
    sig.subscribe_reading(lambda r: None)
    await sig.connect(mock=True, force_reconnect=True)
    seen: list[float] = []
    sig.subscribe_reading(lambda r: seen.append(r[sig.name]["value"]))
    set_mock_value(sig, 42.0)
    await asyncio.sleep(0)
    assert seen[-1] == 42.0
    assert await sig.get_value(cached=True) == 42.0


class _SubscribingMock(DeviceMock["_SubscribingDevice"]):
    async def connect(self, device: "_SubscribingDevice") -> None:
        device.sig.subscribe_reading(
            lambda r: device.seen.append(r[device.sig.name]["value"])
        )


@default_mock_class(_SubscribingMock)
class _SubscribingDevice(Device):
    def __init__(self, name=""):
        self.seen: list[float] = []
        self.sig = epics_signal_rw(float, "PV:Y")
        super().__init__(name)


async def test_repeated_mock_connects_leave_one_live_subscription():
    dev = _SubscribingDevice()
    for _ in range(3):
        await dev.connect(mock=True, force_reconnect=True)
    dev.seen.clear()
    set_mock_value(dev.sig, 5.0)
    await asyncio.sleep(0)
    assert dev.seen == [5.0]


async def test_set_and_wait_for_other_value_cancelled_before_first_value():
    set_signal = epics_signal_rw(int, "pva://signal", name="s")
    match_signal = epics_signal_rw(int, "pva://match_signal", name="m")
    await set_signal.connect(mock=True)
    await match_signal.connect(mock=True)

    async def never_yields(signal):
        await asyncio.Future()
        yield  # pragma: no cover - unreachable, just makes this a generator

    with patch("ophyd_async.core._signal.observe_value", never_yields):
        task = asyncio.create_task(
            set_and_wait_for_other_value(set_signal, 1, match_signal, 20, timeout=None)
        )
        await wait_for_pending_wakeups()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    # The match wait it started must not outlive it
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_wait_for_value_unsubscribes_before_it_returns():
    signal = soft_signal_rw(int, initial_value=1)
    await signal.connect()
    with patch.object(
        SignalR, "clear_sub", autospec=True, side_effect=SignalR.clear_sub
    ) as clear_sub:
        await wait_for_value(signal, 1, timeout=1)
        # Not left for the abandoned generators to do when they are finalised
        clear_sub.assert_called_once()


class _Group(Device):
    def __init__(self):
        self.inner = Device()
        self.inner.leaf = soft_signal_rw(int)
        super().__init__()


class _Tree(Device):
    def __init__(self):
        self.plain = _Group()
        self.matching = _Group()
        self.matching.inner = _Group()
        super().__init__()


@pytest.mark.parametrize(
    "match, recurse_on_match, expected",
    [
        (_Group, True, ["plain", "matching", "matching.inner"]),
        (_Group, False, ["plain", "matching"]),
        (SignalRW, True, ["plain.inner.leaf", "matching.inner.inner.leaf"]),
        (SignalRW, False, ["plain.inner.leaf", "matching.inner.inner.leaf"]),
        (Device, False, ["plain", "matching"]),
    ],
)
def test_walk_devices_recurse_on_match(match, recurse_on_match, expected):
    tree = _Tree()

    assert (
        list(walk_devices(tree, match=match, recurse_on_match=recurse_on_match))
        == expected
    )
