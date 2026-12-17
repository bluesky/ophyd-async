"""Demo FastCS Devices for the tutorial."""

from pathlib import Path

from ._motor import DemoMotor
from ._point_detector import DemoPointDetector
from ._point_detector_channel import DemoPointDetectorChannel, EnergyMode
from ._stage import DemoStage

#: Path to the standalone script serving this tutorial's FastCS server - pass to
#: `ophyd_async.fastcs.testing.start_fastcs_server`.
SERVER = Path(__file__).parent / "_fastcs_server.py"

__all__ = [
    "SERVER",
    "DemoMotor",
    "DemoStage",
    "EnergyMode",
    "DemoPointDetectorChannel",
    "DemoPointDetector",
]
