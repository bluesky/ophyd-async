"""The building blocks for making devices."""

from ._command import (
    NO_ARG_VOID_SIGNATURE,
    Command,
    CommandBackend,
    SoftCommandBackend,
    TriggerableCommand,
    soft_command,
)
from ._data_providers import (
    ReadableDataProvider,
    SignalDataProvider,
    StreamableDataProvider,
    StreamResourceDataProvider,
    StreamResourceInfo,
)
from ._datatypes import Array1D, DTypeScalar_co, Table, TableSubclass
from ._derived_signal import (
    DerivedSignalFactory,
    derived_signal_r,
    derived_signal_rw,
    derived_signal_w,
)
from ._derived_signal_backend import Transform, merge_gathered_dicts
from ._detector import (
    DetectorAcquireLogic,
    DetectorDataLogic,
    DetectorTrigger,
    DetectorTriggerLogic,
    StandardDetector,
    TriggerInfo,
)
from ._device import (
    Device,
    DeviceConnector,
    DeviceMap,
    DeviceMock,
    DeviceProcessor,
    DeviceVector,
    LazyMock,
    default_mock_class,
    init_devices,
    print_connection_status,
)
from ._device_filler import DeviceAnnotation, DeviceFiller
from ._enums import (
    EnabledDisabled,
    EnableDisable,
    InOut,
    OnOff,
    YesNo,
)
from ._flyable import KICKED_OFF, FlyableLogic, FlyMotorInfo, StandardFlyable
from ._log import config_ophyd_async_logging, logger
from ._mock_signal_backend import MockSignalBackend
from ._mock_signal_utils import (
    MockPutHandle,
    callback_on_mock_execute,
    callback_on_mock_put,
    get_mock,
    get_mock_execute,
    get_mock_put,
    mock_puts_blocked,
    set_callback_filter,
    set_mock_attr,
    set_mock_precision,
    set_mock_put_proceeds,
    set_mock_units,
    set_mock_value,
    set_mock_values,
)
from ._movable import (
    InstantMovableMock,
    MovableLogic,
    StandardMovable,
    TimeoutCalculator,
    watch_readback,
)
from ._path_providers import (
    AutoIncrementFilenameProvider,
    AutoIncrementingPathProvider,
    AutoMaxIncrementingPathProvider,
    FilenameProvider,
    PathInfo,
    PathProvider,
    StaticFilenameProvider,
    StaticPathProvider,
    UUIDFilenameProvider,
    YMDPathProvider,
)
from ._protocol import (
    AsyncConfigurable,
    AsyncLocatable,
    AsyncMovable,
    AsyncPausable,
    AsyncReadable,
    AsyncStageable,
    Watcher,
)
from ._readable import (
    ReadableContribution,
    ReadableEntry,
    ReadableFormats,
    ReadFormat,
    SignalFormat,
    StandardReadable,
    StandardReadableFormat,
    get_readable_contributions,
    walk_readable_formats,
)
from ._settings import Settings, SettingsProvider
from ._signal import (
    Ignore,
    Signal,
    SignalDict,
    SignalR,
    SignalRW,
    SignalW,
    SignalX,
    observe_signals_value,
    observe_value,
    set_and_wait_for_other_value,
    set_and_wait_for_value,
    soft_signal_r_and_setter,
    soft_signal_rw,
    wait_for_value,
    walk_devices,
    walk_rw_signals,
    walk_signal_sources,
)
from ._signal_backend import (
    Primitive,
    SignalBackend,
    SignalDatatype,
    SignalDatatypeT,
    SignalMetadata,
    make_datakey,
)
from ._snapshot import DeviceSnapshot
from ._soft_signal_backend import SoftSignalBackend
from ._standard_base import Logic, StoppedError, TransitionError
from ._status import (
    AsyncStatus,
    WatchableAsyncStatus,
    completed_status,
    forward_watcher_updates,
)
from ._utils import (
    CALCULATE_TIMEOUT,
    DEFAULT_TIMEOUT,
    CalculatableTimeout,
    Callback,
    ConfinedModel,
    EnumTypes,
    NotConnectedError,
    Reference,
    StrictEnum,
    SubsetEnum,
    SupersetEnum,
    WatcherUpdate,
    abstract_cached_property,
    cancel_and_wait,
    error_if_none,
    gather_dict,
    get_dtype,
    get_enum_cls,
    get_ndim,
    get_unaliased_origin,
    get_unique,
    in_micros,
    non_zero,
    simulate_move,
    wait_for_connection,
)
from ._yaml_settings import YamlSettingsProvider


# Back compat - delete before 1.0
def __getattr__(name):
    import warnings

    renames = {
        "NotConnected": NotConnectedError,
    }
    rename = renames.get(name)
    if rename is not None:
        warnings.warn(
            DeprecationWarning(
                f"{name!r} is deprecated, use {rename.__name__!r} instead"
            ),
            stacklevel=2,
        )
        return rename
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # Device
    "Device",
    "DeviceConnector",
    "DeviceFiller",
    "DeviceAnnotation",
    "DeviceMap",
    "DeviceVector",
    "DeviceProcessor",
    "init_devices",
    "print_connection_status",
    # Movable
    "MovableLogic",
    "StoppedError",
    "Logic",
    "StandardMovable",
    "InstantMovableMock",
    "TimeoutCalculator",
    "watch_readback",
    # Protocols
    "AsyncReadable",
    "AsyncConfigurable",
    "AsyncLocatable",
    "AsyncMovable",
    "AsyncPausable",
    "AsyncStageable",
    "Watcher",
    # Status
    "AsyncStatus",
    "WatchableAsyncStatus",
    "WatcherUpdate",
    "completed_status",
    "forward_watcher_updates",
    # Signal
    "Signal",
    "SignalR",
    "SignalW",
    "SignalRW",
    "SignalX",
    "SignalBackend",
    # Signal Types
    "SignalDatatype",
    "SignalDatatypeT",
    "DTypeScalar_co",
    "Array1D",
    "StrictEnum",
    "SubsetEnum",
    "SupersetEnum",
    "EnumTypes",
    "Table",
    "TransitionError",
    "SignalMetadata",
    "Primitive",
    # Soft signal
    "SoftSignalBackend",
    "soft_signal_r_and_setter",
    "soft_signal_rw",
    # Mock signal
    "DeviceMock",
    "LazyMock",
    "MockSignalBackend",
    "default_mock_class",
    # Mocking utilities
    "get_mock",
    "set_mock_attr",
    "set_mock_value",
    "set_mock_values",
    "get_mock_put",
    "get_mock_execute",
    "callback_on_mock_put",
    "MockPutHandle",
    "callback_on_mock_execute",
    "mock_puts_blocked",
    "set_mock_put_proceeds",
    "set_callback_filter",
    "set_mock_units",
    "set_mock_precision",
    # Signal utilities
    "observe_value",
    "observe_signals_value",
    "wait_for_value",
    "set_and_wait_for_value",
    "set_and_wait_for_other_value",
    "walk_rw_signals",
    "walk_devices",
    "walk_signal_sources",
    "SignalDict",
    # Readable
    "StandardReadable",
    "StandardReadableFormat",
    "ReadableEntry",
    "ReadableContribution",
    "ReadableFormats",
    "ReadFormat",
    "SignalFormat",
    "get_readable_contributions",
    "walk_readable_formats",
    # Detector
    "DetectorTrigger",
    "TriggerInfo",
    "DetectorTriggerLogic",
    "DetectorAcquireLogic",
    "DetectorDataLogic",
    "StandardDetector",
    # Path
    "PathInfo",
    "PathProvider",
    "StaticPathProvider",
    "AutoIncrementingPathProvider",
    "YMDPathProvider",
    "FilenameProvider",
    "StaticFilenameProvider",
    "AutoIncrementFilenameProvider",
    "AutoMaxIncrementingPathProvider",
    "UUIDFilenameProvider",
    # Data Providers
    "ReadableDataProvider",
    "StreamableDataProvider",
    "SignalDataProvider",
    "StreamResourceInfo",
    "StreamResourceDataProvider",
    # Flyer
    "StandardFlyable",
    "FlyMotorInfo",
    "FlyableLogic",
    "KICKED_OFF",
    # Settings
    "Settings",
    "SettingsProvider",
    "YamlSettingsProvider",
    "DeviceSnapshot",
    # Utils
    "config_ophyd_async_logging",
    "logger",
    "CALCULATE_TIMEOUT",
    "CalculatableTimeout",
    "DEFAULT_TIMEOUT",
    "Callback",
    "ConfinedModel",
    "NotConnectedError",
    "Reference",
    "cancel_and_wait",
    "error_if_none",
    "gather_dict",
    "get_unaliased_origin",
    "get_dtype",
    "get_enum_cls",
    "get_ndim",
    "get_unique",
    "in_micros",
    "make_datakey",
    "wait_for_connection",
    "Ignore",
    "abstract_cached_property",
    "non_zero",
    "simulate_move",
    # Derived signal
    "derived_signal_r",
    "derived_signal_rw",
    "derived_signal_w",
    "Transform",
    "DerivedSignalFactory",
    "merge_gathered_dicts",
    # Standard enums
    "EnabledDisabled",
    "EnableDisable",
    "InOut",
    "OnOff",
    "YesNo",
    "TableSubclass",
    # Commands
    "Command",
    "CommandBackend",
    "NO_ARG_VOID_SIGNATURE",
    "SoftCommandBackend",
    "soft_command",
    "TriggerableCommand",
]
