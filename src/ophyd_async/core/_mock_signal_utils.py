import asyncio
import inspect
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar
from unittest.mock import AsyncMock, Mock

from ._command import Command, CommandConnector, MockCommandBackend, MockExecuteCallback
from ._device import Device, DeviceMock
from ._mock_signal_backend import MockCallbackFilter, MockPutCallback, MockSignalBackend
from ._signal import Signal, SignalConnector, SignalR
from ._signal_backend import SignalDatatypeT

MockT = TypeVar("MockT")
DeviceMockT = TypeVar("DeviceMockT", bound=DeviceMock)


def set_mock_attr(device: Device, attr: str, mock: MockT) -> MockT:
    """Override a Device attribute in a test, bypassing the reserved-name check.

    `Device` raises `NameError` if you assign to an attribute whose name collides
    with a bluesky protocol method (`set`, `read`, `trigger`, ...), to stop a
    Signal accidentally shadowing a verb. That guard gets in the way of the common
    test pattern of mocking out a verb, so use this to do it explicitly.

    Returns the `mock` it just set, so the override and the assertion can be a
    single expression.

    :param device: The Device to set the attribute on.
    :param attr: The attribute name to override, e.g. `"set"`.
    :param mock: The value to set it to, usually a mock. Returned unchanged.

    :example:
    ```python
    mock_set = set_mock_attr(motor, "set", MagicMock())
    await motor.kickoff()
    mock_set.assert_called_once_with(-3.0)
    ```
    """
    object.__setattr__(device, attr, mock)
    return mock


def get_mock(device: Device | Signal) -> Mock:
    """Return the mock (which may have child mocks attached) for a Device.

    The device must have been connected in mock mode.
    """
    return _get_device_mock(device)()


def get_device_mock(
    device: Device | Signal, mock_cls: type[DeviceMockT] = DeviceMock
) -> DeviceMockT:
    """Return the `DeviceMock` a Device was connected with, checking its type.

    Use this to reach the attributes of a `DeviceMock` subclass, such as one
    registered with `default_mock_class`. Use `get_mock` for the
    `unittest.mock.Mock` that records the calls made on the Device.

    :param device: The Device to get the `DeviceMock` for.
    :param mock_cls: The expected `DeviceMock` class.
    :return: The `DeviceMock` instance.
    :raises RuntimeError: If the Device is not connected in mock mode.
    :raises TypeError: If the `DeviceMock` is not an instance of `mock_cls`.
    """
    mock = _get_device_mock(device)
    if not isinstance(mock, mock_cls):
        msg = (
            f"Expected {device} mock to be a {mock_cls.__name__}, "
            f"got {type(mock).__name__}"
        )
        raise TypeError(msg)
    return mock


def _get_device_mock(device: Device | Signal) -> DeviceMock:
    mock = device._mock  # noqa: SLF001
    if not isinstance(mock, DeviceMock):
        msg = f"Device {device} not connected in mock mode"
        raise RuntimeError(msg)
    return mock


def _get_mock_signal_backend(signal: Signal) -> MockSignalBackend:
    connector = signal._connector  # noqa: SLF001
    if not isinstance(connector, SignalConnector):
        raise TypeError(f"Expected Signal, got {signal}")
    if not isinstance(connector.backend, MockSignalBackend):
        raise RuntimeError(f"Signal {signal} not connected in mock mode")
    return connector.backend


def set_mock_value(
    signal: Signal[SignalDatatypeT],
    value: SignalDatatypeT,
    timestamp: float | None = None,
    alarm_severity: int = 0,
):
    """Set the value of a signal that is in mock mode.

    :param signal: A signal connected in mock mode.
    :param value: The new value.
    :param timestamp: The reading timestamp, `None` means now.
    :param alarm_severity: The alarm severity, 0 means ok.
    """
    backend = _get_mock_signal_backend(signal)
    backend.set_value(value, timestamp, alarm_severity)


def set_mock_units(signal: Signal, units: str | None):
    """Set the units to be read back from a signal in mock mode.

    :param signal: A signal connected in mock mode.
    :param units: The units, or `None` for a signal with no units.
    """
    backend = _get_mock_signal_backend(signal)
    backend.set_units(units)


def set_mock_precision(signal: Signal, precision: int):
    """Set the precision to be read back from a signal in mock mode."""
    backend = _get_mock_signal_backend(signal)
    backend.set_precision(precision)


class _SetValuesIterator(Iterator[SignalDatatypeT]):
    # Garbage collected by the time __del__ is called unless we put it as a
    # global attrbute here.
    require_all_consumed: bool = False

    def __init__(
        self,
        signal: SignalR[SignalDatatypeT],
        values: Iterable[SignalDatatypeT],
        require_all_consumed: bool = False,
    ):
        self.signal = signal
        self.values = values
        self.require_all_consumed = require_all_consumed
        self.index = 0
        self.iterator = enumerate(values, start=1)

    def __next__(self) -> SignalDatatypeT:
        # Will propogate StopIteration
        self.index, next_value = next(self.iterator)
        set_mock_value(self.signal, next_value)
        return next_value

    def __del__(self):
        if self.require_all_consumed:
            # Values is cast to a list here because the user has supplied
            # require_all_consumed=True, we can therefore assume they
            # supplied a finite list.
            # In the case of require_all_consumed=False, an infinite
            # iterble is permitted
            values = list(self.values)
            if self.index != len(values):
                # Report the values consumed and the values yet to be
                # consumed
                consumed = values[0 : self.index]
                to_be_consumed = values[self.index :]
                raise AssertionError(
                    f"{self.signal.name}: {consumed} were consumed "
                    f"but {to_be_consumed} were not consumed"
                )


def set_mock_values(
    signal: SignalR[SignalDatatypeT],
    values: Iterable[SignalDatatypeT],
    require_all_consumed: bool = False,
) -> Iterator[SignalDatatypeT]:
    """Set a signal to a sequence of values, optionally repeating.

    :param signal: A signal connected in mock mode.
    :param values:
        An iterable of the values to set the signal to, on each iteration the
        next value will be set.
    :param require_all_consumed:
        If True, an AssertionError will be raised if the iterator is deleted
        before all values have been consumed.

    :example:
    ```python
    for value_set in set_mock_values(signal, range(3)):
        # do something

    cm = set_mock_values(signal, [1, 3, 8], require_all_consumed=True):
    next(cm) # do something
    ```
    """
    return _SetValuesIterator(
        signal,
        values,
        require_all_consumed=require_all_consumed,
    )


class MockPutHandle:
    """The callback set by `callback_on_mock_put`, which can cancel running puts.

    Use it as a context manager to unset the callback on exit.
    """

    def __init__(self, backend: MockSignalBackend, callback: MockPutCallback):
        self._backend = backend
        self._callback = callback
        self._running: set[asyncio.Future] = set()
        self._cancelled: set[asyncio.Future] = set()
        backend.set_mock_put_callback(self._call)

    async def _call(self, value: Any) -> Any:
        result = self._callback(value)
        if not inspect.isawaitable(result):
            return result
        running = asyncio.ensure_future(result)
        self._running.add(running)
        try:
            return await running
        except asyncio.CancelledError:
            # Only swallow a cancel that came from cancel()
            if running in self._cancelled:
                return None
            raise
        finally:
            self._running.discard(running)
            self._cancelled.discard(running)

    def cancel(self):
        """Cancel the async callbacks that are still running.

        There is more than one if the signal was put to again before an earlier
        put completed. Each put they belong to completes without error, as if its
        callback had returned None. This mimics a stop PV ending a put callback in
        progress.
        """
        for running in self._running:
            self._cancelled.add(running)
            running.cancel()

    def __enter__(self) -> "MockPutHandle":
        return self

    def __exit__(self, *exc_info):
        self._backend.set_mock_put_callback(None)


def callback_on_mock_put(
    signal: Signal[SignalDatatypeT], callback: MockPutCallback
) -> MockPutHandle:
    """For setting a callback when a backend is put to.

    Can either be used in a context, with the callback being unset on exit, or
    as an ordinary function. Either way it returns a `MockPutHandle` whose
    `cancel()` interrupts a running async callback, completing its put.

    The value that the callback returns (if not None) will be set to the signal
    readback. If None is returned then the readback will be set to the setpoint.

    :param signal: A signal with a `MockSignalBackend` backend.
    :param callback:
        The callback to call when the backend is put to during the context. It
        takes the value being put, and may be either a sync function or an
        `async def` coroutine function; an async callback is awaited before the
        put completes, so it can `await` other Signals.

    :example:
    ```python
    # Sync: mirror the setpoint into the readback
    def mirror(value: float) -> None:
        set_mock_value(motor.readback, value)

    with callback_on_mock_put(motor.setpoint, mirror):
        await motor.setpoint.set(10.0)

    # Async: await something else before the put completes
    async def on_put(value: float) -> None:
        await other_signal.set(value * 2)

    with callback_on_mock_put(motor.setpoint, on_put):
        await motor.setpoint.set(10.0)
    ```
    """
    return MockPutHandle(_get_mock_signal_backend(signal), callback)


@contextmanager
def _unset_callback_filter_cm(backend: MockSignalBackend):
    try:
        yield
    finally:
        backend.set_mock_callback_filter(None)


def set_callback_filter(signal: Signal[SignalDatatypeT], filter: MockCallbackFilter):
    """Modify or veto values on their way to subscribers of a mock signal.

    Can either be used in a context, with the filter being unset on exit, or as
    an ordinary function.

    The filter is called with each value as it is about to be delivered to a
    subscriber. Return a value to substitute it, or None to drop the update
    entirely. Dropping every update includes the initial value emitted when a
    subscription is made, so waits on the signal will time out as if the control
    system had stopped sending monitor updates.

    Set the filter before anything subscribes to the signal. A live
    `_SignalCache` serves new subscribers from its stored reading without
    consulting the backend, so a filter set afterwards will not affect the first
    value they receive (though it will affect subsequent updates).

    :param signal: A signal with a `MockSignalBackend` backend.
    :param filter: Called with each value, returning a replacement or None to
        drop it.
    """
    backend = _get_mock_signal_backend(signal)
    backend.set_mock_callback_filter(filter)
    return _unset_callback_filter_cm(backend)


def set_mock_put_proceeds(signal: Signal, proceeds: bool):
    """Allow or block a put with wait=True from proceeding."""
    backend = _get_mock_signal_backend(signal)

    if proceeds:
        backend.put_proceeds.set()
    else:
        backend.put_proceeds.clear()


@contextmanager
def mock_puts_blocked(*signals: Signal):
    """Context manager to block puts at the start and unblock at the end."""
    for signal in signals:
        set_mock_put_proceeds(signal, False)
    yield
    for signal in signals:
        set_mock_put_proceeds(signal, True)


def get_mock_put(signal: Signal) -> AsyncMock:
    """Get the mock associated with the put call on the signal."""
    return _get_mock_signal_backend(signal).put_mock


def _get_mock_command_backend(command: Command) -> MockCommandBackend:
    connector = command._connector  # noqa: SLF001
    if not isinstance(connector, CommandConnector):
        raise TypeError(f"Expected Command, got {command}")
    if not isinstance(connector.backend, MockCommandBackend):
        raise RuntimeError(f"Command {command} not connected in mock mode")
    return connector.backend


def get_mock_execute(command: Command) -> AsyncMock:
    """Get the mock associated with the execute call on a command.

    The command must have been connected in mock mode.
    """
    return _get_mock_command_backend(command).execute_mock


@contextmanager
def _unset_execute_callback_cm(backend: MockCommandBackend):
    yield
    backend.set_mock_execute_callback(None)


def callback_on_mock_execute(command: Command, callback: MockExecuteCallback):
    """Set a callback to be called whenever a Command is executed in mock mode.

    Can either be used as a context manager, with the callback cleared on exit,
    or as a plain function call for a persistent override.

    When the initial backend is a `SoftCommandBackend` the original Python
    function is used by default; set a callback here to suppress it and return
    something else instead.

    :param command: A command connected in mock mode.
    :param callback:
        The callback to call when the command is executed. It takes the same
        arguments as the command, and may be either a sync function or an
        `async def` coroutine function; an async callback is awaited before
        `execute()` returns. Its return value becomes the command's result.

    :example:
    ```python
    # Sync
    with callback_on_mock_execute(det.arm, lambda: 3):
        assert await det.arm.execute() == 3

    # Async
    async def slow_arm() -> int:
        await asyncio.sleep(0.1)
        return 3

    with callback_on_mock_execute(det.arm, slow_arm):
        assert await det.arm.execute() == 3
    ```
    """
    backend = _get_mock_command_backend(command)
    backend.set_mock_execute_callback(callback)
    return _unset_execute_callback_cm(backend)
