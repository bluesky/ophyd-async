import asyncio
import contextlib
import re
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    Device,
    MockSignalBackend,
    Settings,
    SignalRW,
    SignalW,
    SoftSignalBackend,
    callback_on_mock_put,
    get_mock_put,
    init_devices,
    mock_puts_blocked,
    observe_value,
    set_callback_filter,
    set_mock_put_proceeds,
    set_mock_settings,
    set_mock_value,
    set_mock_values,
    soft_signal_r_and_setter,
    soft_signal_rw,
    wait_for_value,
)
from ophyd_async.epics.core import epics_signal_r, epics_signal_rw


async def test_mock_signal_backend():
    mock_signal = SignalRW(SoftSignalBackend(datatype=str))
    # If mock is false it will be handled like a normal signal, otherwise it will
    # initalize a new backend from the one in the line above
    await mock_signal.connect(mock=True)
    assert isinstance(mock_signal._connector.backend, MockSignalBackend)

    assert await mock_signal._connector.backend.get_value() == ""
    await mock_signal._connector.backend.put("test")
    assert await mock_signal._connector.backend.get_value() == "test"
    assert mock_signal._connector.backend.put_mock.call_args_list == [
        call("test"),
    ]


@pytest.mark.parametrize("epics_protocol", ["ca", "pva"])
async def test_mock_signal_backend_source(epics_protocol):
    mock_signal_rw = epics_signal_rw(
        str,
        f"{epics_protocol}://READ_PV",
        f"{epics_protocol}://WRITE_PV",
        name="mock_name",
    )
    mock_signal_r = epics_signal_r(
        str,
        f"{epics_protocol}://READ_PV",
        name="mock_name",
    )
    await mock_signal_rw.connect(mock=True)
    await mock_signal_r.connect(mock=True)

    assert mock_signal_rw.source == f"mock+{epics_protocol}://READ_PV"
    assert mock_signal_r.source == f"mock+{epics_protocol}://READ_PV"


async def test_set_mock_value():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)
    assert await mock_signal.get_value() == 0
    assert mock_signal._connector.backend
    assert await mock_signal._connector.backend.get_value() == 0
    set_mock_value(mock_signal, 10)
    assert await mock_signal.get_value() == 10
    assert await mock_signal._connector.backend.get_value() == 10


async def test_set_mock_value_timestamp_and_alarm_severity():
    signal = soft_signal_rw(int)
    await signal.connect(mock=True)
    reading = (await signal.read())[signal.name]
    assert reading.get("alarm_severity") == 0
    set_mock_value(signal, 5, timestamp=123.0, alarm_severity=2)
    reading = (await signal.read())[signal.name]
    assert reading["value"] == 5
    assert reading["timestamp"] == 123.0
    assert reading.get("alarm_severity") == 2
    # Defaults mean now and ok
    set_mock_value(signal, 6)
    reading = (await signal.read())[signal.name]
    assert reading["timestamp"] > 123.0
    assert reading.get("alarm_severity") == 0


async def test_set_mock_settings():
    class SomeDevice(Device):
        def __init__(self, name=""):
            self.a = soft_signal_rw(int, initial_value=1)
            self.b = soft_signal_rw(str, initial_value="b")
            self.c = soft_signal_rw(float, initial_value=3.0)
            super().__init__(name)

    async with init_devices(mock=True):
        device = SomeDevice()

    set_mock_settings(Settings(device, {device.a: 10, device.b: "new", device.c: None}))

    assert await device.a.get_value() == 10
    assert await device.b.get_value() == "new"
    # None values are ignored, as in apply_settings
    assert await device.c.get_value() == 3.0
    # The settings are applied to the mock backend, not actually put to the signal
    for signal in (device.a, device.b, device.c):
        get_mock_put(signal).assert_not_called()


async def test_set_mock_put_proceeds():
    mock_signal = SignalW(SoftSignalBackend(str))
    await mock_signal.connect(mock=True)

    assert isinstance(mock_signal._connector.backend, MockSignalBackend)

    assert mock_signal._connector.backend.put_proceeds.is_set() is True

    set_mock_put_proceeds(mock_signal, False)
    assert mock_signal._connector.backend.put_proceeds.is_set() is False
    set_mock_put_proceeds(mock_signal, True)
    assert mock_signal._connector.backend.put_proceeds.is_set() is True


async def test_set_mock_put_proceeds_timeout():
    mock_signal = SignalRW(SoftSignalBackend(str))
    await mock_signal.connect(mock=True)

    set_mock_put_proceeds(mock_signal, False)

    with pytest.raises(asyncio.TimeoutError):
        await mock_signal.set("test", timeout=0.1)


async def test_put_proceeds_timeout():
    mock_signal = SignalW(SoftSignalBackend(str))
    await mock_signal.connect(mock=True)
    assert isinstance(mock_signal._connector.backend, MockSignalBackend)

    assert mock_signal._connector.backend.put_proceeds.is_set() is True

    set_mock_put_proceeds(mock_signal, False)
    assert mock_signal._connector.backend.put_proceeds.is_set() is False
    set_mock_put_proceeds(mock_signal, True)
    assert mock_signal._connector.backend.put_proceeds.is_set() is True


async def test_mock_utils_throw_error_if_backend_isnt_mock_signal_backend():
    signal = SignalRW(SoftSignalBackend(int))

    exc_msgs = []
    with pytest.raises(RuntimeError) as exc:
        set_mock_value(signal, 10)
    exc_msgs.append(str(exc.value))
    with pytest.raises(RuntimeError) as exc:
        get_mock_put(signal).assert_called_once_with(10)
    exc_msgs.append(str(exc.value))
    with pytest.raises(RuntimeError) as exc:
        with mock_puts_blocked(signal):
            ...
    exc_msgs.append(str(exc.value))
    with pytest.raises(RuntimeError) as exc:
        with callback_on_mock_put(signal, lambda x: _):
            ...
    exc_msgs.append(str(exc.value))
    with pytest.raises(RuntimeError) as exc:
        set_mock_put_proceeds(signal, False)
    exc_msgs.append(str(exc.value))
    with pytest.raises(RuntimeError) as exc:
        for _ in set_mock_values(signal, [10]):
            ...
    exc_msgs.append(str(exc.value))

    for msg in exc_msgs:
        assert re.match(
            r"Signal <ophyd_async.core._signal.SignalRW object at [0-9a-zA-Z]+> "
            r"not connected in mock mode",
            msg,
        )


async def test_get_mock_put():
    mock_signal = epics_signal_rw(str, "READ_PV", "WRITE_PV", name="mock_name")
    await mock_signal.connect(mock=True)
    await mock_signal.set("test_value")

    mock = get_mock_put(mock_signal)
    mock.assert_called_once_with("test_value")

    def err_text(text, wait):
        return (
            f"Expected: put('{re.escape(str(text))}', wait={re.escape(str(wait))})",
            "Actual: put('test_value')",
        )

    for text, wait in [
        ("wrong_name", True),  # name wrong
        ("test_value", False),  # wait wrong
        ("wrong_name", False),  # name and wait wrong
    ]:
        with pytest.raises(AssertionError) as exc:
            mock.assert_called_once_with(text, wait=wait)
        for err_substr in err_text(text, wait):
            assert err_substr in str(exc.value)


@pytest.fixture
async def mock_signals():
    async with init_devices(mock=True):
        signal1 = epics_signal_rw(str, "READ_PV1", "WRITE_PV1", name="mock_name1")
        signal2 = epics_signal_rw(str, "READ_PV2", "WRITE_PV2", name="mock_name2")

    await signal1.set("first_value", timeout=1)
    await signal2.set("first_value", timeout=1)
    assert await signal1.get_value() == "first_value"
    assert await signal2.get_value() == "first_value"
    return signal1, signal2


async def test_blocks_during_put(mock_signals):
    signal1, signal2 = mock_signals

    with mock_puts_blocked(signal1, signal2):
        status1 = signal1.set("second_value", timeout=None)
        status2 = signal2.set("second_value", timeout=None)
        await asyncio.sleep(0.1)
        assert await signal1.get_value() == "second_value"
        assert await signal2.get_value() == "second_value"
        assert not status1.done
        assert not status2.done

    await asyncio.sleep(0.1)

    assert status1.done
    assert status2.done
    assert await signal1._connector.backend.get_value() == "second_value"
    assert await signal2._connector.backend.get_value() == "second_value"


async def test_callback_on_mock_put_as_context_manager(mock_signals):
    signal1_callbacks = MagicMock()
    signal2_callbacks = MagicMock()
    signal1, signal2 = mock_signals
    with callback_on_mock_put(signal1, signal1_callbacks):
        await signal1.set("second_value")
    with callback_on_mock_put(signal2, signal2_callbacks):
        await signal2.set("second_value")

    signal1_callbacks.assert_called_once_with("second_value")
    signal2_callbacks.assert_called_once_with("second_value")


async def test_callback_on_mock_put_not_as_context_manager():
    mock_signal = SignalRW(SoftSignalBackend(float))
    await mock_signal.connect(mock=True)
    calls = []
    callback_on_mock_put(
        mock_signal, lambda *args, **kwargs: calls.append({**kwargs, "_args": args})
    )
    await mock_signal.set(10.0)
    assert calls == [{"_args": (10.0,)}]


async def test_async_callback_on_mock_put(mock_signals):
    signal1_callbacks = AsyncMock()
    signal2_callbacks = AsyncMock()
    signal1, signal2 = mock_signals
    with callback_on_mock_put(signal1, signal1_callbacks):
        await signal1.set("second_value")
    with callback_on_mock_put(signal2, signal2_callbacks):
        await signal2.set("second_value")

    signal1_callbacks.assert_awaited_once_with("second_value")
    signal2_callbacks.assert_awaited_once_with("second_value")


@pytest.mark.parametrize(
    "cancelled_by, expected_error",
    [
        # Like a stop PV ending a put callback: the put completes
        ("handle", None),
        # A set() timeout still fails the put
        ("set_timeout", asyncio.TimeoutError),
        # Someone else cancelling the callback is not mistaken for a handle cancel
        ("other", asyncio.CancelledError),
    ],
)
async def test_mock_put_handle_cancel(cancelled_by: str, expected_error):
    mock_signal = SignalRW(SoftSignalBackend(float))
    await mock_signal.connect(mock=True)
    started = asyncio.Event()

    async def slow_put(value: float):
        started.set()
        await asyncio.sleep(10)

    handle = callback_on_mock_put(mock_signal, slow_put)
    status = mock_signal.set(1.0, timeout=0.1 if cancelled_by == "set_timeout" else 5)
    await started.wait()
    if cancelled_by == "handle":
        handle.cancel()
    elif cancelled_by == "other":
        (callback_task,) = (
            t
            for t in asyncio.all_tasks()
            if getattr(t.get_coro(), "__name__", None) == "slow_put"
        )
        callback_task.cancel()
    if expected_error:
        with pytest.raises(expected_error):
            await status
    else:
        await status
        assert await mock_signal.get_value() == 1.0


async def test_callback_on_mock_put_fails_if_args_are_not_correct():
    mock_signal = SignalRW(SoftSignalBackend(float))
    await mock_signal.connect(mock=True)

    def callback():
        pass

    # deliberately wrong, tests the runtime check
    callback_on_mock_put(mock_signal, callback)  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError) as exc:
        await mock_signal.set(10.0)
    assert str(exc.value).endswith(
        "callback() takes 0 positional arguments but 1 was given"
    )


async def test_set_mock_values(mock_signals):
    signal1, signal2 = mock_signals

    assert await signal2.get_value() == "first_value"
    for value_set in set_mock_values(signal1, ["second_value", "third_value"]):
        assert await signal1.get_value() == value_set

    iterator = set_mock_values(signal2, ["second_value", "third_value"])
    assert await signal2.get_value() == "first_value"
    next(iterator)
    assert await signal2.get_value() == "second_value"
    next(iterator)
    assert await signal2.get_value() == "third_value"


async def test_set_mock_values_exhausted_passes(mock_signals):
    signal1, signal2 = mock_signals
    for value_set in set_mock_values(
        signal1, ["second_value", "third_value"], require_all_consumed=True
    ):
        assert await signal1.get_value() == value_set

    iterator = set_mock_values(
        signal2,
        ["second_value", "third_value"] * 3,
        require_all_consumed=False,
    )
    calls = 0
    for calls, value_set in enumerate(iterator, start=1):  # noqa: B007
        assert await signal2.get_value() == value_set

    assert calls == 6


async def test_set_mock_values_exhausted_fails(mock_signals):
    signal1, _ = mock_signals

    with patch("sys.unraisablehook") as hook:
        for value_set in (
            iterator := set_mock_values(
                signal1, ["second_value", "third_value"], require_all_consumed=True
            )
        ):
            assert await signal1.get_value() == value_set
            break

        # Deleting the iterator before it is exhausted fails in __del__
        del iterator

    hook.assert_called_once()
    assert isinstance(hook.call_args.args[0].exc_value, AssertionError)


async def test_reset_mock_put_calls(mock_signals):
    signal1, _ = mock_signals
    await signal1.set("test_value", timeout=1)
    get_mock_put(signal1).assert_called_with("test_value")
    get_mock_put(signal1).reset_mock()
    with pytest.raises(AssertionError) as exc:
        get_mock_put(signal1).assert_called_with("test_value")
    # Replacing spaces because they change between runners
    # (e.g the github actions runner has more)
    assert str(exc.value).replace(" ", "").replace("\n", "") == (
        "expectedcallnotfound.Expected:put('test_value')Actual:notcalled."
    )


async def test_mock_signal_of_soft_signal_backend_receives_intial_value():
    class SomeDevice(Device):
        def __init__(self, name):
            self.my_signal = soft_signal_rw(
                datatype=int,
                initial_value=10,
            )
            super().__init__(name)

    mocked_device = SomeDevice("mocked_device")
    await mocked_device.connect(mock=True)
    soft_device = SomeDevice("soft_device")
    await soft_device.connect(mock=False)

    assert await mocked_device.my_signal.get_value() == 10
    assert await soft_device.my_signal.get_value() == 10


async def test_mock_signal_of_soft_signal_backend_receives_metadata():
    class SomeDevice(Device):
        def __init__(self, name):
            self.my_signal = soft_signal_rw(
                datatype=float, initial_value=1.0, units="mm", precision=2
            )
            super().__init__(name)

    mocked_device = SomeDevice("mocked_device")
    await mocked_device.connect(mock=True)
    soft_device = SomeDevice("soft_device")
    await soft_device.connect(mock=False)

    assert await mocked_device.my_signal.describe() == {
        "mocked_device-my_signal": {
            "dtype": "number",
            "dtype_numpy": "<f8",
            "shape": [],
            "source": "mock+soft://mocked_device-my_signal",
            "units": "mm",
            "precision": 2,
        }
    }
    assert await soft_device.my_signal.describe() == {
        "soft_device-my_signal": {
            "dtype": "number",
            "dtype_numpy": "<f8",
            "shape": [],
            "source": "soft://soft_device-my_signal",
            "units": "mm",
            "precision": 2,
        }
    }


async def test_writing_to_soft_signals_in_mock():
    class MyDevice(Device):
        def __init__(self, prefix: str, name: str = ""):
            self.signal, self.backend_put = soft_signal_r_and_setter(int)
            super().__init__(name)

        async def set(self):
            self.backend_put(1)

    device = MyDevice("-SOME-PREFIX", name="my_device")
    await device.connect(mock=True)
    assert await device.signal.get_value() == 0
    await device.set()
    assert await device.signal.get_value() == 1

    signal, backend_put = soft_signal_r_and_setter(int)
    await signal.connect(mock=False)
    assert await signal.get_value() == 0
    backend_put(100)
    assert await signal.get_value() == 100


async def test_when_put_mock_called_with_typo_then_fails_but_calling_directly_passes():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)
    assert isinstance(mock_signal._connector.backend, MockSignalBackend)
    mock = mock_signal._connector.backend.put_mock
    with pytest.raises(AttributeError):
        mock.asssert_called_once()  # Note typo here is deliberate!
    await mock(3)


async def test_when_callback_on_mock_put_returns_a_value_the_readback_is_set():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)

    callback_on_mock_put(mock_signal, lambda *_, **__: 2)

    await mock_signal.set(5)
    assert (await mock_signal.get_value()) == 2


async def test_when_callback_on_mock_put_returns_none_then_readback_is_the_setpoint():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)

    callback_on_mock_put(mock_signal, lambda *_, **__: None)

    await mock_signal.set(5)
    assert (await mock_signal.get_value()) == 5


async def test_when_async_callback_returns_a_value_the_readback_is_set():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)

    async def async_callback(*_, **__):
        return 2

    callback_on_mock_put(mock_signal, async_callback)

    await mock_signal.set(5)
    assert (await mock_signal.get_value()) == 2


async def test_when_async_callback_returns_none_then_readback_is_the_setpoint():
    mock_signal = SignalRW(SoftSignalBackend(int))
    await mock_signal.connect(mock=True)

    async def async_callback(*_, **__):
        return None

    callback_on_mock_put(mock_signal, async_callback)

    await mock_signal.set(5)
    assert (await mock_signal.get_value()) == 5


async def test_set_callback_filter_vetoes_all_updates():
    signal = soft_signal_rw(int, initial_value=0)
    await signal.connect(mock=True)

    # Set the filter before anything subscribes: a live _SignalCache serves new
    # subscribers from its stored reading without consulting the backend.
    set_callback_filter(signal, lambda v: None)

    assert await signal.get_value(cached=False) == 0

    with pytest.raises(TimeoutError):
        await wait_for_value(signal, 0, timeout=0.1)


async def test_set_callback_filter_substitutes_values():
    signal = soft_signal_rw(int, initial_value=1)
    await signal.connect(mock=True)

    # Double every value on its way to subscribers
    set_callback_filter(signal, lambda v: v * 2)

    await wait_for_value(signal, 2, timeout=DEFAULT_TIMEOUT)

    # cached=False forces a backend read, which bypasses the filter. Without it
    # get_value() would use the live cache, which holds the filtered value.
    assert await signal.get_value(cached=False) == 1

    # The filter applies to updates too, not just the initial emission
    set_mock_value(signal, 5)
    await wait_for_value(signal, 10, timeout=DEFAULT_TIMEOUT)


async def test_set_callback_filter_applies_to_existing_subscription():
    signal = soft_signal_rw(int, initial_value=0)
    await signal.connect(mock=True)

    seen: list[int] = []

    async def collect():
        async for value in observe_value(signal):
            seen.append(value)

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.05)
    assert seen == [0]  # subscription is live

    set_callback_filter(signal, lambda v: None if v == 1 else v)

    set_mock_value(signal, 1)
    set_mock_value(signal, 2)
    await asyncio.sleep(0.05)

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    # 1 was vetoed, 2 passed through: proves the filter reached a live subscription
    assert seen == [0, 2]


async def test_set_callback_filter_unset_on_context_exit():
    signal = soft_signal_rw(int, initial_value=0)
    await signal.connect(mock=True)

    with set_callback_filter(signal, lambda v: None):
        with pytest.raises(TimeoutError):
            await wait_for_value(signal, 0, timeout=0.1)

    # Filter removed on exit, so the signal is observable again
    await wait_for_value(signal, 0, timeout=DEFAULT_TIMEOUT)
