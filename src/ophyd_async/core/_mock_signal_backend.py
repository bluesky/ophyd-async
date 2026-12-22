from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import cached_property
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

from bluesky.protocols import Location, Reading
from event_model import DataKey

from ._derived_signal_backend import DerivedSignalBackend
from ._signal_backend import SignalBackend, SignalDatatypeT
from ._soft_signal_backend import SoftSignalBackend
from ._utils import Callback

if TYPE_CHECKING:
    from ._device import DeviceMock

MockPutCallback = (
    Callable[[SignalDatatypeT], SignalDatatypeT | None]
    | Callable[[SignalDatatypeT], Awaitable[SignalDatatypeT | None]]
)
MockCallbackFilter = Callable[[SignalDatatypeT], SignalDatatypeT | None]


class MockSignalBackend(SignalBackend[SignalDatatypeT]):
    """Signal backend for testing, created by ``Device.connect(mock=True)``."""

    def __init__(
        self,
        initial_backend: SignalBackend[SignalDatatypeT],
        mock: DeviceMock,
    ) -> None:
        if isinstance(initial_backend, MockSignalBackend):
            raise ValueError("Cannot make a MockSignalBackend for a MockSignalBackend")

        self.initial_backend = initial_backend

        if isinstance(self.initial_backend, SoftSignalBackend | DerivedSignalBackend):
            # Backend is already a SoftSignalBackend, so use it
            self.soft_backend = self.initial_backend
        else:
            # Backend is not a SoftSignalBackend, so create one to mimic it
            self.soft_backend = SoftSignalBackend(
                datatype=self.initial_backend.datatype
            )

        # use existing Mock if provided
        self.mock = mock
        self._mock_put_callback: MockPutCallback | None = None
        self._callback_filter: MockCallbackFilter | None = None
        super().__init__(datatype=self.initial_backend.datatype)

    def set_mock_put_callback(self, callback: MockPutCallback | None):
        self._mock_put_callback = callback
        if "put_mock" in self.__dict__:
            # put_mock cached property exists, so set the side effect on it
            self.put_mock.side_effect = callback

    def set_mock_callback_filter(self, filter: MockCallbackFilter | None):
        self._callback_filter = filter

    @cached_property
    def put_mock(self) -> AsyncMock:
        """The mock that will track calls to `put()`."""
        put_mock = AsyncMock(
            name="put",
            spec=Callable,
            side_effect=self._mock_put_callback
            if self._mock_put_callback
            else lambda v: None,
        )
        self.mock().attach_mock(put_mock, "put")
        return put_mock

    def set_value(
        self,
        value: SignalDatatypeT,
        timestamp: float | None = None,
        alarm_severity: int = 0,
    ):
        """Set the value, timestamp and alarm severity of the signal.

        :param value: The new value.
        :param timestamp: The reading timestamp, `None` means now.
        :param alarm_severity: The alarm severity, 0 means ok.
        """
        self.soft_backend.set_value(value, timestamp, alarm_severity)

    def set_units(self, units: str | None):
        if units is None:
            self.soft_backend.metadata.pop("units", None)
        else:
            self.soft_backend.metadata["units"] = units

    def set_precision(self, precision: int):
        self.soft_backend.metadata["precision"] = precision

    def source(self, name: str, read: bool) -> str:
        return f"mock+{self.initial_backend.source(name, read)}"

    async def connect(self, timeout: float) -> None:
        raise RuntimeError("It is not possible to connect a MockSignalBackend")

    @cached_property
    def put_proceeds(self) -> asyncio.Event:
        """An Event that will block `put()` until set.

        The Event is initially set, but can be unset to block `put()`.
        """
        put_proceeds = asyncio.Event()
        put_proceeds.set()
        return put_proceeds

    async def put(self, value: SignalDatatypeT | None):
        new_value = await self.put_mock(value)
        if new_value is None:
            new_value = value
        await self.soft_backend.put(new_value)
        await self.put_proceeds.wait()

    async def get_reading(self) -> Reading:
        return await self.soft_backend.get_reading()

    async def get_value(self) -> SignalDatatypeT:
        return await self.soft_backend.get_value()

    async def get_location(self) -> Location[SignalDatatypeT]:
        return await self.soft_backend.get_location()

    async def get_datakey(self, source: str) -> DataKey:
        return await self.soft_backend.get_datakey(source)

    def set_callback(self, callback: Callback[Reading[SignalDatatypeT]] | None) -> None:
        # None pass through
        if callback is None:
            self.soft_backend.set_callback(None)
            return

        def filtered(reading: Reading[SignalDatatypeT]) -> None:
            if self._callback_filter is not None:
                value = self._callback_filter(reading["value"])
                # None means veto: the subscriber never sees this update. This
                # includes the initial value the soft backend emits synchronously
                # at subscribe time, which is what makes waits time out for real.
                if value is None:
                    return
                # Copy rather than mutate
                reading = {**reading, "value": value}
            callback(reading)

        self.soft_backend.set_callback(filtered)
