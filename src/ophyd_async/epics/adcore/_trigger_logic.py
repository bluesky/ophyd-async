import asyncio
from dataclasses import dataclass

from ophyd_async.core import (
    DetectorTriggerLogic,
    EnableDisable,
    SignalR,
    TriggerInfo,
)

from ._io import (
    ADBaseDataType,
    ADBaseIO,
    ADImageMode,
    NDCircularBuffIO,
    NDProcessFilterCallbacks,
    NDProcessFilterType,
    NDProcessIO,
)


async def prepare_exposures(
    driver: ADBaseIO,
    num: int,
    livetime: float = 0.0,
    deadtime: float = 0.0,
) -> None:
    """Prepare the driver for a given num exposures with specified livetime, deadtime.

    :param driver: The ADBaseIO driver instance
    :param num: Number of exposures to prepare
    :param livetime: Exposure time for each image (default: 0.0)
    :param deadtime: Deadtime between exposures (default: 0.0)
    """
    image_mode = ADImageMode.CONTINUOUS if num == 0 else ADImageMode.MULTIPLE
    coros = [
        driver.image_mode.set(image_mode),
        driver.num_images.set(num),
    ]
    if livetime:
        coros.append(driver.acquire_time.set(livetime))
        if deadtime:
            coros.append(driver.acquire_period.set(livetime + deadtime))
    await asyncio.gather(*coros)


async def prepare_filter(
    process_plugin: NDProcessIO | None,
    num_filter: int = 1,
    filter_type: NDProcessFilterType | None = None,
) -> None:
    """Prepare the AD process plugin for a given number of images to filter.

    Filtering is disabled when num_filter == 1, in order to use the proc plugin in
    passthrough mode with a minimal performance overhead.

    :param process_plugin: The NDProcessIO plugin instance (optional)
    :param num_filter: Number of images to filter (default: 1)
    :param filter_type: Type of filter to apply (optional)
    """
    if process_plugin is None:
        if num_filter == 1:
            return
        raise ValueError("Process plugin must be provided to setup filtering!")
    else:
        if num_filter == 1:
            # prepare() always calls this, so a single exposure needs to disable
            # filtering to use the plugin in passthrough mode. Filtering even with a
            # single image carries a heavy performance penalty.
            await process_plugin.enable_filter.set(False)
        else:
            # Clear any already ingested frames
            await process_plugin.reset_filter.trigger()

            # By default, use whichever filter is configured in the IOC.
            if filter_type is not None:
                await process_plugin.filter_type.set(filter_type)

            # Setup the plugin to perform filtering for the specified number of images,
            # unless num_filter == 1, in which case filtering will be disabled.
            await asyncio.gather(
                process_plugin.num_filter.set(num_filter),
                process_plugin.enable_filter.set(True),
                process_plugin.auto_reset_filter.set(True),
                process_plugin.data_type_out.set(ADBaseDataType.AUTOMATIC),
                process_plugin.filter_callbacks.set(
                    NDProcessFilterCallbacks.ARRAY_N_ONLY
                ),
                process_plugin.enable_callbacks.set(EnableDisable.ENABLE),
            )


async def _exposures_per_collection_from_filter(
    process_plugin: NDProcessIO | None,
) -> int:
    """Read the exposures per collection from the process plugin's filter.

    :param process_plugin: The NDProcessIO plugin instance, if any
    :return: `num_filter` if the filter is enabled, otherwise 1
    :raises ValueError: If the filter is enabled with `num_filter` below 1
    """
    if process_plugin is None or not await process_plugin.enable_filter.get_value():
        return 1
    num_filter = await process_plugin.num_filter.get_value()
    if num_filter < 1:
        raise ValueError(
            f"{process_plugin.name}: filter enabled with "
            f"num_filter={num_filter}, set it to 1 or more"
        )
    return num_filter


async def trigger_info_from_driver(
    driver: ADBaseIO,
    process_plugin: NDProcessIO | None = None,
    has_acquire_period: bool = True,
    num_images_signal: SignalR[int] | None = None,
) -> TriggerInfo:
    """Read the default TriggerInfo for AD detectors back from the driver.

    :param driver: The driver to read num_images, acquire_time and acquire_period from
    :param process_plugin: The NDProcessIO plugin filtering exposures, if any
    :param has_acquire_period:
        Whether the detector has an acquire period. If not, it is not read back, so
        the implicit prepare never writes it.
    :param num_images_signal:
        The signal holding the images per trigger, if not the driver's
    """
    images, livetime = await asyncio.gather(
        (num_images_signal or driver.num_images).get_value(),
        driver.acquire_time.get_value(),
    )
    period = await driver.acquire_period.get_value() if has_acquire_period else livetime
    exposures_per_collection = await _exposures_per_collection_from_filter(
        process_plugin
    )
    return TriggerInfo(
        collections_per_event=max(1, images // exposures_per_collection),
        exposures_per_collection=exposures_per_collection,
        livetime=livetime,
        deadtime=max(0.0, period - livetime),
    )


@dataclass
class ADContAcqTriggerLogic(DetectorTriggerLogic):
    driver: ADBaseIO
    cb_plugin: NDCircularBuffIO
    process_plugin: NDProcessIO | None

    async def _ensure_driver_acquiring(self, livetime: float):
        # Check the current state of the system
        image_mode, acquiring, acquire_time = await asyncio.gather(
            self.driver.image_mode.get_value(),
            self.driver.acquire.get_value(),
            self.driver.acquire_time.get_value(),
        )
        # Ensure the detector is in continuous acquisition mode
        if image_mode != ADImageMode.CONTINUOUS or not acquiring:
            raise RuntimeError(
                "Driver must be acquiring in continuous mode to use the "
                "cont acq interface"
            )
        # Not all detectors allow for changing exposure times during an acquisition,
        # so in this least-common-denominator implementation check to see if
        # exposure time matches the current exposure time.
        if livetime and livetime != acquire_time:
            raise ValueError(
                f"Detector exposure time currently set to {acquire_time}, "
                f"but requested exposure is {livetime}"
            )

    async def prepare_internal(self, num: int, livetime: float, deadtime: float):
        await self._ensure_driver_acquiring(livetime)
        # Setup the CB plugin to emit `num` images
        await self.cb_plugin.post_count.set(num)

    async def prepare_exposures_per_collection(self, exposures_per_collection: int):
        await prepare_filter(self.process_plugin, exposures_per_collection)

    async def default_trigger_info(self) -> TriggerInfo:
        # The CB plugin's post_count sets the frames per trigger, not num_images
        return await trigger_info_from_driver(
            self.driver,
            self.process_plugin,
            num_images_signal=self.cb_plugin.post_count,
        )
