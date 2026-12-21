from collections.abc import Mapping, Sequence
from typing import Generic

from ophyd_async.core import (
    DetectorAcquireLogic,
    DetectorTriggerLogic,
    SignalR,
    StandardDetector,
)

from ._acquire_logic import ADContAcqAcquireLogic
from ._data_logic import ADWriterFactory
from ._io import (
    ADBaseIO,
    ADBaseIOT,
    NDCircularBuffIO,
    NDPluginBaseIO,
    NDPluginBaseIOT,
    NDProcessIO,
    NDProcessWithTIFFIO,
)
from ._trigger_logic import ADContAcqTriggerLogic


class AreaDetector(StandardDetector, Generic[ADBaseIOT]):
    def __init__(
        self,
        driver: ADBaseIOT,
        prefix: str | None = None,
        *writer_factories: ADWriterFactory,
        acquire_logic: DetectorAcquireLogic | None = None,
        trigger_logic: DetectorTriggerLogic | None = None,
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
        config_sigs: Sequence[SignalR] = (),
        name: str = "",
    ) -> None:
        self.driver = driver
        if plugins is not None:
            for plugin_name, plugin in plugins.items():
                setattr(self, plugin_name, plugin)
        if trigger_logic:
            self.add_detector_logics(trigger_logic)
        if acquire_logic:
            self.add_detector_logics(acquire_logic)
        if writer_factories:
            if prefix is None:
                raise ValueError("prefix is required when writer_factories are given")
            names = [f.writer_name for f in writer_factories]
            if len(names) != len(set(names)):
                duplicates = sorted({n for n in names if names.count(n) > 1})
                raise ValueError(
                    f"Duplicate writer_name(s) in writer_factories: {duplicates}"
                )
            plugin_list = list(plugins.values()) if plugins else []
            for factory in writer_factories:
                writer, data_logic = factory(prefix, driver, plugin_list)
                setattr(self, factory.writer_name, writer)
                self.add_detector_logics(data_logic)
        self.add_config_signals(
            self.driver.acquire_period, self.driver.acquire_time, *config_sigs
        )
        super().__init__(name=name)

    def get_plugin(
        self, name: str, plugin_type: type[NDPluginBaseIOT] = NDPluginBaseIO
    ) -> NDPluginBaseIOT:
        """Get a plugin by name and type.

        :param name: Name of the plugin attribute
        :param plugin_type: Expected type of the plugin
        :return: The plugin instance
        :raises AttributeError: If the plugin does not exist
        :raises TypeError: If the plugin is not of the expected type
        """
        plugin = getattr(self, name, None)
        if plugin is None:
            raise AttributeError(f"{self.name} has no plugin named '{name}'")
        elif not isinstance(plugin, plugin_type):
            raise TypeError(
                f"Expected {self.name}.{name} to be a {plugin_type.__name__}, "
                f"got {type(plugin).__name__}"
            )
        return plugin


def plugins_with_proc(
    plugins: Mapping[str, NDPluginBaseIO] | None,
    prefix: str,
    proc_suffix: str | None,
    proc_with_tiff: bool = False,
) -> tuple[dict[str, NDPluginBaseIO], NDProcessIO | None]:
    """Add a process plugin made from proc_suffix to plugins.

    :param plugins: The caller's plugins, which must not include "proc"
    :param prefix: The detector's PV prefix
    :param proc_suffix: The process plugin's PV suffix, if it has one
    :param proc_with_tiff:
        Create the process plugin as an NDProcessWithTIFFIO, with the TIFF plugin
        the IOC loads at `TIFF:` to read background and flat field files,
        defaults to False
    :returns: The plugins with "proc" added, and the process plugin
    """
    plugins = dict(plugins or {})
    if "proc" in plugins:
        msg = "Pass proc_suffix to add a process plugin, not plugins['proc']"
        raise ValueError(msg)
    proc = None
    proc_cls = NDProcessWithTIFFIO if proc_with_tiff else NDProcessIO
    if proc_suffix:
        proc = proc_cls(prefix + proc_suffix)
        plugins["proc"] = proc
    return plugins, proc


class ContAcqDetector(AreaDetector[ADBaseIOT]):
    """Create an continuously acquiring AreaDetector instance.

    :param prefix: EPICS PV prefix for the detector
    :param writer_factories: Factories for file writer plugins and their data logics
    :param driver_cls: IO class for the driver, defaults to ADBaseIO
    :param driver_suffix: Suffix for the driver PV, defaults to "cam1:"
    :param cb_suffix: Suffix for the circular buffer plugin PV, defaults to "CB1:"
    :param proc_suffix: Suffix for the NDProcessIO plugin PV, if any, defaults to None
    :param proc_with_tiff:
        Create the process plugin as an NDProcessWithTIFFIO, with the TIFF plugin
        the IOC loads at `TIFF:` to read background and flat field files,
        defaults to True
    :param num_frames_to_skip:
        Incoming frames to skip before each CB gate opening, defaults to 0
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
        driver_cls: type[ADBaseIOT] = ADBaseIO,
        driver_suffix: str = "cam1:",
        cb_suffix: str = "CB1:",
        proc_suffix: str | None = None,
        proc_with_tiff: bool = True,
        num_frames_to_skip: int = 0,
        plugins: dict[str, NDPluginBaseIO] | None = None,
        config_sigs: Sequence[SignalR] = (),
        name: str = "",
    ) -> None:
        driver = driver_cls(prefix + driver_suffix)
        cb_plugin = NDCircularBuffIO(prefix + cb_suffix)
        plugins, proc = plugins_with_proc(
            plugins, prefix, proc_suffix, proc_with_tiff=proc_with_tiff
        )
        super().__init__(
            driver,
            prefix,
            *writer_factories,
            acquire_logic=ADContAcqAcquireLogic(driver, cb_plugin, num_frames_to_skip),
            trigger_logic=ADContAcqTriggerLogic(driver, cb_plugin, proc),
            plugins={**plugins, "cb": cb_plugin},
            config_sigs=config_sigs,
            name=name,
        )
