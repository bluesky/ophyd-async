"""Support for the SimDetector areaDetector driver.

https://github.com/areaDetector/ADSimDetector.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from ophyd_async.core import (
    DetectorTriggerLogic,
    SignalR,
)

from .adcore import (
    ADAcquireLogic,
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
    "SimDetector",
    "SimDetectorTriggerLogic",
]


@dataclass
class SimDetectorTriggerLogic(DetectorTriggerLogic):
    """Trigger logic for ADSimDetector."""

    driver: ADBaseIO
    process_plugin: NDProcessIO | None

    async def prepare_internal(self, num: int, livetime: float, deadtime: float):
        await prepare_exposures(self.driver, num, livetime, deadtime)

    async def prepare_exposures_per_collection(self, exposures_per_collection: int):
        await prepare_filter(self.process_plugin, exposures_per_collection)

    async def default_trigger_info(self):
        return await trigger_info_from_driver(
            self.driver.num_images, self.process_plugin
        )


class SimDetector(AreaDetector[ADBaseIO]):
    """Create an ADSimDetector AreaDetector instance.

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
        driver = ADBaseIO(prefix + driver_suffix)
        plugins, proc = plugins_with_proc(
            plugins, prefix, proc_suffix, proc_with_tiff=proc_with_tiff
        )
        super().__init__(
            driver,
            prefix,
            *writer_factories,
            acquire_logic=ADAcquireLogic(driver),
            trigger_logic=SimDetectorTriggerLogic(driver, proc),
            plugins=plugins,
            config_sigs=config_sigs,
            name=name,
        )
