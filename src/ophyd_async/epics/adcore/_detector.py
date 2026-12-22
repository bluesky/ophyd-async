from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import Generic

from ophyd_async.core import (
    DetectorAcquireLogic,
    DetectorLogic,
    DetectorTriggerLogic,
    SignalR,
    StandardDetector,
    UnboundedDataLogic,
    logger,
)
from ophyd_async.core import StandardReadableFormat as Format

from ._acquire_logic import ADContAcqAcquireLogic
from ._data_logic import ADWriterFactory
from ._io import (
    ADBaseIO,
    ADBaseIOT,
    NDCircularBuffIO,
    NDPluginBaseIO,
    NDPluginBaseIOT,
    NDProcessIO,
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
                self._set_unique(plugin_name, plugin)
        self._trigger_logic = trigger_logic
        self._acquire_logic = acquire_logic
        data_logics: list[UnboundedDataLogic] = []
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
                self._set_unique(factory.writer_name, writer)
                data_logics.append(data_logic)
        self._data_logics = tuple(data_logics)
        # The driver is always wired up, so register it whole and let ADBaseIO
        # declare which of its signals are configuration. Plugins are
        # deliberately *not* registered: a detector normally carries far more
        # plugins than are wired into the chain, so opt in per plugin with
        # `set_readable_format(det.stats, Format.CHILD)` instead.
        self.set_readable_format(self.driver, Format.CHILD)
        for signal in config_sigs:
            self.set_readable_format(signal, Format.CONFIG_SIGNAL)
        super().__init__(name=name)

    def _set_unique(self, attr: str, value: NDPluginBaseIO) -> None:
        if attr in self.__dict__ or hasattr(type(self), attr):
            raise ValueError(
                f"Cannot add {type(value).__name__} as attribute '{attr}': "
                f"{type(self).__name__} already has an attribute with that name"
            )
        setattr(self, attr, value)

    @cached_property
    def logic(self) -> DetectorLogic:
        return DetectorLogic(
            trigger=self._trigger_logic,
            acquire=self._acquire_logic,
            data=self._data_logics,
        )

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


def find_proc_plugin(
    plugins: Mapping[str, NDPluginBaseIO] | None,
) -> NDProcessIO | None:
    """Find the process plugin to filter exposures into collections with.

    This is the plugin called "proc", or failing that the first `NDProcessIO`
    in `plugins`, with a warning. Only the detector's trigger logic uses it, so
    it stays under its own name in `plugins`.

    :param plugins: The detector's plugins
    :returns: The process plugin, or None if there isn't one
    :raises TypeError: If the plugin called "proc" is not an `NDProcessIO`
    """
    return _find_plugin(
        plugins, NDProcessIO, "proc", "filter exposures into collections"
    )


def _find_plugin(
    plugins: Mapping[str, NDPluginBaseIO] | None,
    plugin_type: type[NDPluginBaseIOT],
    name: str,
    purpose: str,
) -> NDPluginBaseIOT | None:
    """Find the plugin called `name`, or failing that the first `plugin_type`.

    :param plugins: The detector's plugins
    :param plugin_type: The type of the plugin
    :param name: The conventional name of the plugin
    :param purpose: What the plugin is used to do, for the warning
    :returns: The plugin, or None if there isn't one
    :raises TypeError: If the plugin called `name` is not a `plugin_type`
    """
    plugins = plugins or {}
    if name in plugins:
        named = plugins[name]
        if not isinstance(named, plugin_type):
            msg = (
                f"plugins['{name}'] must be an {plugin_type.__name__}, "
                f"got {type(named).__name__}"
            )
            raise TypeError(msg)
        return named
    for other_name, plugin in plugins.items():
        if isinstance(plugin, plugin_type):
            logger.warning(
                f"No plugin called '{name}', so using plugins['{other_name}'] to "
                f"{purpose}. Call it '{name}' to silence this warning"
            )
            return plugin
    return None


class ContAcqDetector(AreaDetector[ADBaseIOT]):
    """Create an continuously acquiring AreaDetector instance.

    :param prefix: EPICS PV prefix for the detector
    :param writer_factories: Factories for file writer plugins and their data logics
    :param driver_cls: IO class for the driver, defaults to ADBaseIO
    :param driver_suffix: Suffix for the driver PV, defaults to "cam1:"
    :param num_frames_to_skip:
        Incoming frames to skip before each CB gate opening, defaults to 0
    :param plugins:
        Additional areaDetector plugins to include. The `NDCircularBuffIO`
        called "cb", or failing that the first one, gates acquisition. The
        `NDProcessIO` called "proc", or failing that the first one, is used to
        filter exposures into collections.
    :param config_sigs: Additional signals to include in configuration
    :param name: Name for the detector device
    """

    def __init__(
        self,
        prefix: str,
        *writer_factories: ADWriterFactory,
        driver_cls: type[ADBaseIOT] = ADBaseIO,
        driver_suffix: str = "cam1:",
        num_frames_to_skip: int = 0,
        plugins: dict[str, NDPluginBaseIO] | None = None,
        config_sigs: Sequence[SignalR] = (),
        name: str = "",
    ) -> None:
        driver = driver_cls(prefix + driver_suffix)
        cb_plugin = _find_plugin(plugins, NDCircularBuffIO, "cb", "gate acquisition")
        if cb_plugin is None:
            msg = "No NDCircularBuffIO in plugins, pass one as plugins['cb']"
            raise ValueError(msg)
        proc = find_proc_plugin(plugins)
        super().__init__(
            driver,
            prefix,
            *writer_factories,
            acquire_logic=ADContAcqAcquireLogic(driver, cb_plugin, num_frames_to_skip),
            trigger_logic=ADContAcqTriggerLogic(driver, cb_plugin, proc),
            plugins=plugins,
            config_sigs=config_sigs,
            name=name,
        )
