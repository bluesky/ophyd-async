from dataclasses import dataclass
from functools import cached_property
from typing import Annotated as A

import numpy as np

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    MovableLogic,
    SignalR,
    SignalRW,
    StandardMovable,
    StandardReadable,
    TimeoutCalculator,
    TriggerableCommand,
    set_and_wait_for_other_value,
)
from ophyd_async.core import StandardReadableFormat as Format


@dataclass
class DemoMotorMoveLogic(MovableLogic[float]):
    velocity: SignalRW[float]
    stop_: TriggerableCommand

    async def ensure_stopped(self) -> None:
        """Stop the motor, which stops as soon as `stop_` has processed."""
        await self.stop_.trigger()

    async def calculate_timeout(
        self, old_position: float, new_position: float
    ) -> float:
        velocity = await self.velocity.get_value()
        return abs(new_position - old_position) / velocity + DEFAULT_TIMEOUT

    async def move(self, new_position: float, timeout: TimeoutCalculator) -> None:
        # If we are close to the desired position then break
        await set_and_wait_for_other_value(
            self.setpoint,
            new_position,
            self.readback,
            lambda v: bool(np.isclose(v, new_position)),
            timeout=timeout(),
        )


class DemoMotor(StandardReadable, StandardMovable[float]):
    """A demo movable that moves based on velocity.

    Has no PV prefix of its own: it is created and connected as a child of
    `DemoStage`, whose PVI structure says where its PVs are.
    """

    # Define some signals
    readback: A[SignalR[float], Format.HINTED_SIGNAL]
    velocity: A[SignalRW[float], Format.CONFIG_SIGNAL]
    setpoint: SignalRW[float]
    # If a signal name clashes with a bluesky verb add _ to the attribute name
    stop_: TriggerableCommand

    @cached_property
    def logic(self) -> MovableLogic:
        return DemoMotorMoveLogic(
            readback=self.readback,
            setpoint=self.setpoint,
            velocity=self.velocity,
            stop_=self.stop_,
        )
