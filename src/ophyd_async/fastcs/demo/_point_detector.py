from typing import Annotated as A

from bluesky.protocols import Triggerable

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    AsyncStatus,
    DeviceVector,
    SignalR,
    SignalRW,
    StandardReadable,
    TriggerableCommand,
)
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.fastcs.core import fastcs_connector

from ._point_detector_channel import DemoPointDetectorChannel


class DemoPointDetector(StandardReadable, Triggerable):
    """A demo detector that produces a point values based on X and Y motors."""

    acquire_time: A[SignalRW[float], Format.CONFIG_SIGNAL]
    start: TriggerableCommand
    acquiring: SignalR[bool]
    reset: TriggerableCommand
    channel: A[DeviceVector[DemoPointDetectorChannel], Format.CHILD]

    def __init__(self, prefix: str, name: str = "") -> None:
        super().__init__(name=name, connector=fastcs_connector(prefix))

    @AsyncStatus.wrap
    async def trigger(self):
        await self.reset.trigger()
        timeout = await self.acquire_time.get_value() + DEFAULT_TIMEOUT
        await self.start.trigger(timeout=timeout)
