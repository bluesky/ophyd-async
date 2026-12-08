from typing import Annotated as A

from ophyd_async.core import StandardReadable
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.fastcs.core import fastcs_connector

from ._motor import DemoMotor


class DemoStage(StandardReadable):
    """A simulated sample stage with X and Y movables."""

    x: A[DemoMotor, Format.CHILD]
    y: A[DemoMotor, Format.CHILD]

    def __init__(self, prefix: str, name: str = "") -> None:
        super().__init__(name=name, connector=fastcs_connector(prefix))
