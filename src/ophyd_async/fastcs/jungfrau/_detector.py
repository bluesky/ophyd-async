from functools import cached_property

from ophyd_async.core import (
    DetectorLogic,
    PathProvider,
    StandardDetector,
    soft_signal_rw,
)
from ophyd_async.fastcs import odin
from ophyd_async.fastcs.core import fastcs_connector

from ._acquire_logic import JungfrauAcquireLogic
from ._io import AcquisitionType, JungfrauDriverIO
from ._trigger_logic import JungfrauTriggerLogic


class JungfrauDetector(StandardDetector):
    """Ophyd-async implementation of a Jungfrau Detector."""

    def __init__(
        self,
        prefix: str,
        path_provider: PathProvider,
        drv_suffix: str,
        hdf_suffix: str,
        name="",
    ):
        # Once FastCS Jungfrau has top level 'detector' and 'odin', follow
        # EigerDetector as an example of correct structure
        drv_connector = fastcs_connector(prefix + drv_suffix)
        self.detector = JungfrauDriverIO(connector=drv_connector)
        self.odin = odin.OdinIO(connector=fastcs_connector(prefix + hdf_suffix))
        self.acquisition_type = soft_signal_rw(
            AcquisitionType, AcquisitionType.STANDARD
        )
        self._path_provider = path_provider
        super().__init__(name=name)

    @cached_property
    def logic(self) -> DetectorLogic:
        return DetectorLogic(
            trigger=JungfrauTriggerLogic(self.detector, self.acquisition_type),
            acquire=JungfrauAcquireLogic(self.detector),
            data=[
                odin.OdinDataLogic(
                    path_provider=self._path_provider,
                    odin=self.odin,
                    detector_bit_depth=self.detector.bit_depth,
                )
            ],
        )
