"""Support for the ADMerlin areaDetector driver.

https://github.com/areaDetector/ADMerlin.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated as A

from ophyd_async.core import (
    DetectorTriggerLogic,
    SignalDict,
    SignalR,
    SignalRW,
    StrictEnum,
    SupersetEnum,
    derived_signal_r,
)
from ophyd_async.epics.core import PvSuffix

from .adcore import (
    ADAcquireLogic,
    ADBaseDataType,
    ADBaseIO,
    ADWriterFactory,
    AreaDetector,
    NDPluginBaseIO,
    NDProcessIO,
    plugins_with_proc,
    prepare_exposures,
    prepare_filter,
    trigger_info_from_driver,
)

__all__ = [
    "MerlinCounterDepth",
    "MerlinDetector",
    "MerlinDriverIO",
    "MerlinTriggerLogic",
    "MerlinTriggerMode",
]

_MIN_DEAD_TIME = 0.002


class MerlinTriggerMode(SupersetEnum):
    """Trigger modes for ADMerlin detector."""

    INTERNAL = "Internal"
    TRIGGER_ENABLE = "Trigger Enable"
    TRIGGER_START_RISING = "Trigger start rising"
    TRIGGER_START_FALLING = "Trigger start falling"
    TRIGGER_BOTH_RISING = "Trigger both rising"
    LVDS_TRIG_ENABLE = "LVDS Trig Enable"
    LVDS_TRIG_START_RISING = "LVDS Trig start rising"
    LVDS_TRIG_START_FALLING = "LVDS Trig start falling"
    LVDS_TRIG_BOTH_RISING = "LVDS Trig both rising"
    SOFTWARE = "Software"


class MerlinCounterDepth(StrictEnum):
    """Counter Depth options for Merlin detector."""

    BIT_12 = "12 bit"
    BIT_24 = "24 bit"


class MerlinDriverIO(ADBaseIO):
    """Driver for merlin model:DU897_BV as deployed on p99.

    This mirrors the interface provided by ADMerlin/db/merlin.template.
    https://github.com/areaDetector/ADMerlin/blob/master/merlinApp/Db/merlin.template
    """

    trigger_mode: A[SignalRW[MerlinTriggerMode], PvSuffix.rbv("TriggerMode")]
    counter_depth: A[SignalRW[MerlinCounterDepth], PvSuffix.rbv("CounterDepth")]

    def __init__(self, prefix: str, name: str = "") -> None:
        super().__init__(prefix, name=name)
        self.data_type = derived_signal_r(
            self._infer_data_type, counter_depth=self.counter_depth
        )

    def _infer_data_type(self, counter_depth: MerlinCounterDepth) -> ADBaseDataType:
        if counter_depth == MerlinCounterDepth.BIT_12:
            return ADBaseDataType.UINT16
        return ADBaseDataType.UINT32


# The deadtime of an Merlin controller varies depending on the exact model of camera.
# Ideally we would maximize performance by dynamically retrieving the deadtime at
# runtime. See https://github.com/bluesky/ophyd-async/issues/308
@dataclass
class MerlinTriggerLogic(DetectorTriggerLogic):
    """Trigger logic for MerlinDriverIO."""

    driver: MerlinDriverIO
    process_plugin: NDProcessIO | None

    def get_deadtime(self, config_values: SignalDict) -> float:
        return _MIN_DEAD_TIME

    async def prepare_internal(self, num: int, livetime: float, deadtime: float):
        await self.driver.trigger_mode.set(MerlinTriggerMode.INTERNAL)
        await prepare_exposures(self.driver, num, livetime, deadtime)

    async def prepare_edge(self, num: int, livetime: float):
        # Is this the right trigger mode?
        await self.driver.trigger_mode.set(MerlinTriggerMode.TRIGGER_START_RISING)
        await prepare_exposures(self.driver, num, livetime)

    async def prepare_exposures_per_collection(self, exposures_per_collection: int):
        await prepare_filter(self.process_plugin, exposures_per_collection)

    async def default_trigger_info(self):
        return await trigger_info_from_driver(
            self.driver.num_images, self.process_plugin
        )


class MerlinDetector(AreaDetector[MerlinDriverIO]):
    """Create an ADMerlin AreaDetector instance.

    :param prefix: EPICS PV prefix for the detector
    :param writer_factories: Factories for file writer plugins and their data logics
    :param driver_suffix: Suffix for the driver PV, defaults to "cam1:"
    :param proc_suffix: If provided, an NDProcessIO plugin is created at this suffix
    :param proc_with_tiff:
        Create the process plugin as an NDProcessWithTIFFIO, with the TIFF plugin
        the IOC loads at `TIFF:` to read background and flat field files,
        defaults to True
    :param plugins:
        Additional areaDetector plugins to include. "proc" is reserved: use
        proc_suffix instead.
    :param config_sigs: Additional signals to include in configuration
    :param name: Name for the detector device
    """

    def __init__(
        self,
        prefix: str,
        *writer_factories: ADWriterFactory,
        driver_suffix="cam1:",
        proc_suffix: str | None = None,
        proc_with_tiff: bool = True,
        plugins: dict[str, NDPluginBaseIO] | None = None,
        config_sigs: Sequence[SignalR] = (),
        name: str = "",
    ) -> None:
        driver = MerlinDriverIO(prefix + driver_suffix)
        plugins, proc = plugins_with_proc(
            plugins, prefix, proc_suffix, proc_with_tiff=proc_with_tiff
        )
        super().__init__(
            driver,
            prefix,
            *writer_factories,
            acquire_logic=ADAcquireLogic(driver),
            trigger_logic=MerlinTriggerLogic(driver, proc),
            plugins=plugins,
            config_sigs=config_sigs,
            name=name,
        )
