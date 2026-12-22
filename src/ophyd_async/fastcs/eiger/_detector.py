from functools import cached_property

from ophyd_async.core import (
    DetectorLogic,
    PathProvider,
    SignalR,
    StandardDetector,
    StandardReadableFormat,
    TriggerableCommand,
    soft_signal_rw,
)
from ophyd_async.fastcs import odin
from ophyd_async.fastcs.core import fastcs_connector

from ._acquire_logic import EigerAcquireLogic
from ._io import EigerDetectorIO, EigerMonitorIO, EigerStreamIO
from ._trigger_logic import EigerTriggerLogic


class EigerDetector(StandardDetector):
    """Ophyd-async implementation of an Eiger Detector."""

    stale_parameters: SignalR[bool]
    monitor: EigerMonitorIO
    stream: EigerStreamIO
    detector: EigerDetectorIO
    od: odin.OdinIO
    arm_when_ready: TriggerableCommand

    def __init__(
        self,
        prefix: str,
        path_provider: PathProvider,
        name="",
    ):
        self.pixel_mask = soft_signal_rw(str)

        connector = fastcs_connector(prefix)
        self._path_provider = path_provider
        self.set_readable_format(self.pixel_mask, StandardReadableFormat.CONFIG_SIGNAL)

        super().__init__(name=name, connector=connector)

    @cached_property
    def logic(self) -> DetectorLogic:
        return DetectorLogic(
            trigger=EigerTriggerLogic(self.detector),
            acquire=EigerAcquireLogic(self.detector, self.arm_when_ready),
            data=[
                odin.OdinDataLogic(
                    path_provider=self._path_provider,
                    odin=self.od,
                    detector_bit_depth=self.detector.bit_depth_image,
                    pixel_mask=self.pixel_mask,
                )
            ],
        )
