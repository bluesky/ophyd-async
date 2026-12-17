import warnings
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated as A
from typing import TypeVar

import numpy as np

from ophyd_async.core import (
    Array1D,
    Device,
    DeviceConnector,
    DeviceVector,
    EnableDisable,
    SignalDatatypeT,
    SignalR,
    SignalRW,
    StrictEnum,
    SubsetEnum,
    SupersetEnum,
    TriggerableCommand,
    non_zero,
)
from ophyd_async.epics.core import (
    EpicsDevice,
    EpicsOptions,
    PvSuffix,
    epics_signal_r,
    epics_signal_rw_rbv,
)

# Common classes for drivers and plugins


def _rw_rbv_vector(
    datatype: type[SignalDatatypeT], pv_format: str, keys: Iterable[int]
) -> DeviceVector[SignalRW[SignalDatatypeT]]:
    """Make a DeviceVector of `pv_format.format(key)` (with _RBV readback)."""
    return DeviceVector(
        {key: epics_signal_rw_rbv(datatype, pv_format.format(key)) for key in keys}
    )


class ADBaseDataType(SupersetEnum):
    INT8 = "Int8"
    UINT8 = "UInt8"
    INT16 = "Int16"
    UINT16 = "UInt16"
    INT32 = "Int32"
    UINT32 = "UInt32"
    INT64 = "Int64"
    UINT64 = "UInt64"
    FLOAT32 = "Float32"
    FLOAT64 = "Float64"
    # Driver database override will blank the enum string if it doesn't
    # support a datatype
    UNDEFINED = ""
    # The NDProcess plugin adds an automatic datatype option,
    # which will set the data type to whatever is necessary to hold the data
    # after processing.
    AUTOMATIC = "Automatic"


class ADBaseColorMode(SupersetEnum):
    MONO = "Mono"
    BAYER = "Bayer"
    RGB1 = "RGB1"
    RGB2 = "RGB2"
    RGB3 = "RGB3"
    YUV444 = "YUV444"
    YUV422 = "YUV422"
    YUV421 = "YUV421"


class ADBaseBayerPattern(StrictEnum):
    RGGB = "RGGB"
    GBRG = "GBRG"
    GRBG = "GRBG"
    BGGR = "BGGR"


class NDAttributesStatus(StrictEnum):
    OK = "Attributes file OK"
    FILE_NOT_FOUND = "File not found"
    XML_SYNTAX_ERROR = "XML syntax error"
    MACRO_SUBSTITUTION_ERROR = "Macro substitution error"


class NDArrayBaseIO(EpicsDevice):
    """Class responsible for passing detector data from drivers to plugins.

    This mirrors the interface provided by ADCore/db/NDArrayBase.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDArray.html
    """

    port_name: A[SignalR[str], PvSuffix("PortName_RBV")]
    unique_id: A[SignalR[int], PvSuffix("UniqueId_RBV")]
    nd_attributes_file: A[SignalRW[str], PvSuffix("NDAttributesFile")]

    # The array_size_x/y/z signals are used when outputting an NDArray
    # (i.e. from a driver)
    array_size_x: A[SignalR[int], PvSuffix("ArraySizeX_RBV")]
    array_size_y: A[SignalR[int], PvSuffix("ArraySizeY_RBV")]
    array_size_z: A[SignalR[int], PvSuffix("ArraySizeZ_RBV")]

    # The array_size0/1/2 signals are used when receiving an NDArray
    # (i.e. in a plugin)
    array_size0: A[SignalR[int], PvSuffix("ArraySize0_RBV")]
    array_size1: A[SignalR[int], PvSuffix("ArraySize1_RBV")]
    array_size2: A[SignalR[int], PvSuffix("ArraySize2_RBV")]

    color_mode: A[SignalR[ADBaseColorMode], PvSuffix("ColorMode_RBV")]
    data_type: A[SignalR[ADBaseDataType], PvSuffix("DataType_RBV")]
    array_counter: A[SignalRW[int], PvSuffix.rbv("ArrayCounter")]

    # Version information may be useful to include in metadata
    ad_core_version: A[SignalR[str], PvSuffix("ADCoreVersion_RBV")]
    driver_version: A[SignalR[str], PvSuffix("DriverVersion_RBV")]

    # Array dimensions
    n_dimensions: A[SignalRW[int], PvSuffix.rbv("NDimensions")]
    dimensions: A[SignalRW[Array1D[np.int32]], PvSuffix.rbv("Dimensions")]
    array_size: A[SignalR[int], PvSuffix("ArraySize_RBV")]
    bayer_pattern: A[SignalR[ADBaseBayerPattern], PvSuffix("BayerPattern_RBV")]

    # Array timestamps
    time_stamp: A[SignalR[float], PvSuffix("TimeStamp_RBV")]
    epics_ts_sec: A[SignalR[int], PvSuffix("EpicsTSSec_RBV")]
    epics_ts_nsec: A[SignalR[int], PvSuffix("EpicsTSNsec_RBV")]

    array_callbacks: A[SignalRW[bool], PvSuffix.rbv("ArrayCallbacks")]

    # NDAttributes
    nd_attributes_macros: A[SignalRW[str], PvSuffix("NDAttributesMacros")]
    nd_attributes_status: A[SignalR[NDAttributesStatus], PvSuffix("NDAttributesStatus")]

    # NDArray pool
    pool_max_mem: A[SignalR[float], PvSuffix("PoolMaxMem")]
    pool_used_mem: A[SignalR[float], PvSuffix("PoolUsedMem")]
    pool_alloc_buffers: A[SignalR[int], PvSuffix("PoolAllocBuffers")]
    pool_free_buffers: A[SignalR[int], PvSuffix("PoolFreeBuffers")]

    def __init__(
        self,
        prefix: str = "",
        with_pvi: bool = False,
        name: str = "",
        connector: DeviceConnector | None = None,
    ):
        # The size of each of the (up to 10) dimensions of the array. The first
        # three are also available as array_size0/1/2
        self.array_sizes = DeviceVector(
            {i: epics_signal_r(int, f"{prefix}ArraySize{i}_RBV") for i in range(10)}
        )
        super().__init__(prefix, with_pvi, name, connector)


# Classes for drivers


class ADImageMode(SubsetEnum):
    SINGLE = "Single"
    MULTIPLE = "Multiple"
    CONTINUOUS = "Continuous"


class ADState(StrictEnum):
    """Default set of states of an AreaDetector driver.

    See definition in ADApp/ADSrc/ADDriver.h in https://github.com/areaDetector/ADCore.
    """

    IDLE = "Idle"
    ACQUIRE = "Acquire"
    READOUT = "Readout"
    CORRECT = "Correct"
    SAVING = "Saving"
    ABORTING = "Aborting"
    ERROR = "Error"
    WAITING = "Waiting"
    INITIALIZING = "Initializing"
    DISCONNECTED = "Disconnected"
    ABORTED = "Aborted"


#: TypeVar for any `ADBaseIO` subclass
ADBaseIOT = TypeVar("ADBaseIOT", bound="ADBaseIO")


class ADBaseIO(NDArrayBaseIO):
    """Base class from which areaDetector drivers are derived.

    This mirrors the interface provided by ADCore/db/ADBase.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/ADDriver.html

    The interface deviates from the most up to date version of ADBase as it contains
    some signals that are now in NDArrayBaseIO. This is to maintain backwards
    compatibility with changes made in https://github.com/areaDetector/ADCore/blob/master/RELEASE.md#asynndarraydriver-addriver
    """

    acquire_time: A[SignalRW[float], PvSuffix.rbv("AcquireTime")]
    acquire_period: A[SignalRW[float], PvSuffix.rbv("AcquirePeriod")]
    num_images: A[SignalRW[int], PvSuffix.rbv("NumImages")]
    image_mode: A[SignalRW[ADImageMode], PvSuffix.rbv("ImageMode")]
    detector_state: A[SignalR[ADState], PvSuffix("DetectorState_RBV")]

    # The following signals have been moved from NDArrayBaseIO for backwards
    # compatibility
    acquire: A[SignalRW[bool], PvSuffix.rbv("Acquire"), EpicsOptions(wait=non_zero)]

    # There is no _RBV for this one
    wait_for_plugins: A[SignalRW[bool], PvSuffix("WaitForPlugins")]

    manufacturer: A[SignalR[str], PvSuffix("Manufacturer_RBV")]
    model: A[SignalR[str], PvSuffix("Model_RBV")]
    serial_number: A[SignalR[str], PvSuffix("SerialNumber_RBV")]
    sdk_version: A[SignalR[str], PvSuffix("SDKVersion_RBV")]
    firmware_version: A[SignalR[str], PvSuffix("FirmwareVersion_RBV")]


# Classes for plugins
#: TypeVar for any `NDPluginBaseIO` subclass
NDPluginBaseIOT = TypeVar("NDPluginBaseIOT", bound="NDPluginBaseIO")


class NDPluginSortMode(StrictEnum):
    UNSORTED = "Unsorted"
    SORTED = "Sorted"


class NDPluginBaseIO(NDArrayBaseIO):
    """Base class from which plugins are derived.

    This mirrors the interface provided by ADCore/db/NDPluginBase.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginDriver.html

    :param plugins:
        Plugins attached to this one, such as a time series plugin fed by a stats
        plugin, each added as a child under its key. Use `get_plugin` to get one
        back with its type.
    """

    nd_array_port: A[SignalRW[str], PvSuffix.rbv("NDArrayPort")]
    enable_callbacks: A[SignalRW[EnableDisable], PvSuffix.rbv("EnableCallbacks")]
    nd_array_address: A[SignalRW[int], PvSuffix.rbv("NDArrayAddress")]
    queue_size: A[SignalRW[int], PvSuffix.rbv("QueueSize")]

    plugin_type: A[SignalR[str], PvSuffix("PluginType_RBV")]
    min_callback_time: A[SignalRW[float], PvSuffix.rbv("MinCallbackTime")]
    execution_time: A[SignalR[float], PvSuffix("ExecutionTime_RBV")]
    process_plugin: A[TriggerableCommand, PvSuffix("ProcessPlugin.PROC")]
    blocking_callbacks: A[SignalRW[bool], PvSuffix.rbv("BlockingCallbacks")]
    dropped_arrays: A[SignalRW[int], PvSuffix.rbv("DroppedArrays")]
    queue_free: A[SignalR[int], PvSuffix("QueueFree")]
    num_threads: A[SignalRW[int], PvSuffix.rbv("NumThreads")]
    max_threads: A[SignalR[int], PvSuffix("MaxThreads_RBV")]

    # Sorting of output arrays when using multiple threads
    sort_mode: A[SignalRW[NDPluginSortMode], PvSuffix.rbv("SortMode")]
    sort_time: A[SignalRW[float], PvSuffix.rbv("SortTime")]
    sort_size: A[SignalRW[int], PvSuffix.rbv("SortSize")]
    sort_free: A[SignalR[int], PvSuffix("SortFree")]
    dropped_output_arrays: A[SignalRW[int], PvSuffix.rbv("DroppedOutputArrays")]
    disordered_arrays: A[SignalRW[int], PvSuffix.rbv("DisorderedArrays")]

    def __init__(
        self,
        prefix: str = "",
        with_pvi: bool = False,
        name: str = "",
        connector: DeviceConnector | None = None,
        plugins: Mapping[str, "NDPluginBaseIO"] | None = None,
    ):
        for plugin_name, plugin in (plugins or {}).items():
            if hasattr(self, plugin_name) or any(
                plugin_name in getattr(cls, "__annotations__", {})
                for cls in type(self).__mro__
            ):
                raise ValueError(
                    f"Cannot attach plugin '{plugin_name}' to {type(self).__name__}, "
                    "it already has a child with that name"
                )
            setattr(self, plugin_name, plugin)
        super().__init__(prefix, with_pvi, name, connector)

    def get_plugin(
        self, name: str, plugin_type: type[NDPluginBaseIOT] | None = None
    ) -> NDPluginBaseIOT:
        """Get an attached plugin by name and type.

        :param name: Name the plugin was attached under
        :param plugin_type: Expected type of the plugin, defaults to `NDPluginBaseIO`
        :return: The plugin instance
        :raises AttributeError: If the plugin does not exist
        :raises TypeError: If the plugin is not of the expected type
        """
        return _get_plugin(self, name, plugin_type or NDPluginBaseIO)  # type: ignore


def _get_plugin(
    device: Device, name: str, plugin_type: type[NDPluginBaseIOT]
) -> NDPluginBaseIOT:
    """Get the plugin attached to a device under name, checking its type."""
    plugin = getattr(device, name, None)
    if plugin is None:
        raise AttributeError(f"{device.name} has no plugin named '{name}'")
    elif not isinstance(plugin, plugin_type):
        raise TypeError(
            f"Expected {device.name}.{name} to be a {plugin_type.__name__}, "
            f"got {type(plugin).__name__}"
        )
    return plugin


class NDROIIO(NDPluginBaseIO):
    """Plugin for taking a region of an NDArray.

    This mirrors the interface provided by ADCore/db/NDROI.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginROI.html
    """

    size_x: A[SignalRW[int], PvSuffix.rbv("SizeX")]
    size_y: A[SignalRW[int], PvSuffix.rbv("SizeY")]
    size_z: A[SignalRW[int], PvSuffix.rbv("SizeZ")]

    bin_x: A[SignalRW[int], PvSuffix.rbv("BinX")]
    bin_y: A[SignalRW[int], PvSuffix.rbv("BinY")]
    bin_z: A[SignalRW[int], PvSuffix.rbv("BinZ")]

    name_: A[SignalRW[str], PvSuffix.rbv("Name")]

    min_x: A[SignalRW[int], PvSuffix.rbv("MinX")]
    min_y: A[SignalRW[int], PvSuffix.rbv("MinY")]
    min_z: A[SignalRW[int], PvSuffix.rbv("MinZ")]

    auto_size_x: A[SignalRW[bool], PvSuffix.rbv("AutoSizeX")]
    auto_size_y: A[SignalRW[bool], PvSuffix.rbv("AutoSizeY")]
    auto_size_z: A[SignalRW[bool], PvSuffix.rbv("AutoSizeZ")]

    max_size_x: A[SignalR[int], PvSuffix("MaxSizeX_RBV")]
    max_size_y: A[SignalR[int], PvSuffix("MaxSizeY_RBV")]
    max_size_z: A[SignalR[int], PvSuffix("MaxSizeZ_RBV")]

    reverse_x: A[SignalRW[bool], PvSuffix.rbv("ReverseX")]
    reverse_y: A[SignalRW[bool], PvSuffix.rbv("ReverseY")]
    reverse_z: A[SignalRW[bool], PvSuffix.rbv("ReverseZ")]

    enable_x: A[SignalRW[bool], PvSuffix.rbv("EnableX")]
    enable_y: A[SignalRW[bool], PvSuffix.rbv("EnableY")]
    enable_z: A[SignalRW[bool], PvSuffix.rbv("EnableZ")]

    enable_scale: A[SignalRW[bool], PvSuffix.rbv("EnableScale")]
    scale: A[SignalRW[float], PvSuffix.rbv("Scale")]
    data_type_out: A[SignalRW[ADBaseDataType], PvSuffix.rbv("DataTypeOut")]
    collapse_dims: A[SignalRW[bool], PvSuffix.rbv("CollapseDims")]


class NDStatsIO(NDPluginBaseIO):
    """Plugin for computing statistics from an image or ROI within an image.

    This mirrors the interface provided by ADCore/db/NDStats.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginStats.html
    """

    # Basic statistics
    compute_statistics: A[SignalRW[bool], PvSuffix.rbv("ComputeStatistics")]
    bgd_width: A[SignalRW[int], PvSuffix.rbv("BgdWidth")]
    total: A[SignalR[float], PvSuffix("Total_RBV")]
    mean_value: A[SignalR[float], PvSuffix("MeanValue_RBV")]
    min_value: A[SignalR[float], PvSuffix("MinValue_RBV")]
    max_value: A[SignalR[float], PvSuffix("MaxValue_RBV")]
    sigma: A[SignalR[float], PvSuffix("Sigma_RBV")]
    net: A[SignalR[float], PvSuffix("Net_RBV")]
    min_x: A[SignalR[float], PvSuffix("MinX_RBV")]
    min_y: A[SignalR[float], PvSuffix("MinY_RBV")]
    max_x: A[SignalR[float], PvSuffix("MaxX_RBV")]
    max_y: A[SignalR[float], PvSuffix("MaxY_RBV")]
    # Centroid statistics
    compute_centroid: A[SignalRW[bool], PvSuffix.rbv("ComputeCentroid")]
    centroid_threshold: A[SignalRW[float], PvSuffix.rbv("CentroidThreshold")]
    centroid_total: A[SignalR[float], PvSuffix("CentroidTotal_RBV")]
    centroid_x: A[SignalR[float], PvSuffix("CentroidX_RBV")]
    centroid_y: A[SignalR[float], PvSuffix("CentroidY_RBV")]
    sigma_x: A[SignalR[float], PvSuffix("SigmaX_RBV")]
    sigma_y: A[SignalR[float], PvSuffix("SigmaY_RBV")]
    sigma_xy: A[SignalR[float], PvSuffix("SigmaXY_RBV")]
    skew_x: A[SignalR[float], PvSuffix("SkewX_RBV")]
    skew_y: A[SignalR[float], PvSuffix("SkewY_RBV")]
    kurtosis_x: A[SignalR[float], PvSuffix("KurtosisX_RBV")]
    kurtosis_y: A[SignalR[float], PvSuffix("KurtosisY_RBV")]
    eccentricity: A[SignalR[float], PvSuffix("Eccentricity_RBV")]
    orientation: A[SignalR[float], PvSuffix("Orientation_RBV")]
    # X and Y Profiles
    compute_profiles: A[SignalRW[bool], PvSuffix.rbv("ComputeProfiles")]
    profile_size_x: A[SignalR[int], PvSuffix("ProfileSizeX_RBV")]
    profile_size_y: A[SignalR[int], PvSuffix("ProfileSizeY_RBV")]
    cursor_x: A[SignalRW[int], PvSuffix.rbv("CursorX")]
    cursor_y: A[SignalRW[int], PvSuffix.rbv("CursorY")]
    profile_average_x: A[SignalR[Array1D[np.float64]], PvSuffix("ProfileAverageX_RBV")]
    profile_average_y: A[SignalR[Array1D[np.float64]], PvSuffix("ProfileAverageY_RBV")]
    profile_threshold_x: A[
        SignalR[Array1D[np.float64]], PvSuffix("ProfileThresholdX_RBV")
    ]
    profile_threshold_y: A[
        SignalR[Array1D[np.float64]], PvSuffix("ProfileThresholdY_RBV")
    ]
    profile_centroid_x: A[
        SignalR[Array1D[np.float64]], PvSuffix("ProfileCentroidX_RBV")
    ]
    profile_centroid_y: A[
        SignalR[Array1D[np.float64]], PvSuffix("ProfileCentroidY_RBV")
    ]
    profile_cursor_x: A[SignalR[Array1D[np.float64]], PvSuffix("ProfileCursorX_RBV")]
    profile_cursor_y: A[SignalR[Array1D[np.float64]], PvSuffix("ProfileCursorY_RBV")]
    # Array Histogram
    compute_histogram: A[SignalRW[bool], PvSuffix.rbv("ComputeHistogram")]
    hist_size: A[SignalRW[int], PvSuffix.rbv("HistSize")]
    hist_min: A[SignalRW[float], PvSuffix.rbv("HistMin")]
    hist_max: A[SignalRW[float], PvSuffix.rbv("HistMax")]
    hist_below: A[SignalR[int], PvSuffix("HistBelow_RBV")]
    hist_above: A[SignalR[int], PvSuffix("HistAbove_RBV")]
    hist_entropy: A[SignalR[float], PvSuffix("HistEntropy_RBV")]
    histogram: A[SignalR[Array1D[np.float64]], PvSuffix("Histogram_RBV")]


class NDROIStatNIO(EpicsDevice):
    """Defines the parameters for a single ROI used for statistics calculation.

    Each instance represents a single ROI, with attributes for its position
    (min_x, min_y) and size (size_x, size_y), as well as a name and use status.

    This mirrors the interface provided by ADCore/db/NDROIStatN.template.
    See definition in ADApp/pluginSrc/NDPluginROIStat.h in https://github.com/areaDetector/ADCore.

    Attributes:
        name: The name of the ROI.
        use: Flag indicating whether the ROI is used.
        min_x: The start X-coordinate of the ROI.
        min_y: The start Y-coordinate of the ROI.
        size_x: The width of the ROI.
        size_y: The height of the ROI.
        min_value: Minimum count value in the ROI.
        max_value: Maximum count value in the ROI.
        mean_value: Mean counts value in the ROI.
        total: Total counts in the ROI.
        net: Net (background subtracted) counts in the ROI.
        bgd_width: Width of the border used for background subtraction.
        max_size_x: Maximum size of the ROI in X, from the input array.
        max_size_y: Maximum size of the ROI in Y, from the input array.
        reset: Reset the statistics of this ROI.
    """

    name_: A[SignalRW[str], PvSuffix("Name")]
    use: A[SignalRW[bool], PvSuffix.rbv("Use")]
    min_x: A[SignalRW[int], PvSuffix.rbv("MinX")]
    min_y: A[SignalRW[int], PvSuffix.rbv("MinY")]
    size_x: A[SignalRW[int], PvSuffix.rbv("SizeX")]
    size_y: A[SignalRW[int], PvSuffix.rbv("SizeY")]
    # stats
    min_value: A[SignalR[float], PvSuffix("MinValue_RBV")]
    max_value: A[SignalR[float], PvSuffix("MaxValue_RBV")]
    mean_value: A[SignalR[float], PvSuffix("MeanValue_RBV")]
    total: A[SignalR[float], PvSuffix("Total_RBV")]
    net: A[SignalR[float], PvSuffix("Net_RBV")]
    bgd_width: A[SignalRW[int], PvSuffix.rbv("BgdWidth")]
    max_size_x: A[SignalR[int], PvSuffix("MaxSizeX_RBV")]
    max_size_y: A[SignalR[int], PvSuffix("MaxSizeY_RBV")]
    reset: A[SignalRW[bool], PvSuffix("Reset")]


class NDROIStatIO(NDPluginBaseIO):
    """Plugin for calculating basic statistics for multiple ROIs.

    Each ROI is implemented as an instance of NDROIStatNIO,
    and the collection of ROIs is held as a DeviceVector.

    This mirrors the interface provided by ADCore/db/NDROIStat.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginROIStat.html
    """

    reset_all: A[SignalRW[bool], PvSuffix("ResetAll")]

    def __init__(
        self,
        prefix,
        num_channels=8,
        with_pvi=False,
        name="",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.channels = DeviceVector(
            {i: NDROIStatNIO(f"{prefix}{i}:") for i in range(1, num_channels + 1)}
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDTimeSeriesAcquireMode(StrictEnum):
    FIXED_LENGTH = "Fixed length"
    CIRCULAR_BUFFER = "Circ. buffer"


class NDTimeSeriesNIO(EpicsDevice):
    """Time series data for a single signal of the time series plugin.

    This mirrors the interface provided by ADCore/db/NDTimeSeriesN.template.
    """

    name_: A[SignalRW[str], PvSuffix("Name")]
    time_series: A[SignalR[Array1D[np.float64]], PvSuffix("TimeSeries")]


class NDTimeSeriesIO(NDPluginBaseIO):
    """Plugin for creating time series arrays from callback data.

    Each signal is implemented as an instance of NDTimeSeriesNIO at
    `{prefix}{i}:`, and the collection of signals is held as a DeviceVector.
    `NDTimeSeriesN.template` is not loaded by default, so `num_channels` is 0
    unless set.

    This mirrors the interface provided by ADCore/db/NDTimeSeries.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginTimeSeries.html
    """

    # The busy record only completes when the acquisition finishes, which never
    # happens in circular buffer mode, so don't wait for it
    ts_acquire: A[SignalRW[bool], PvSuffix("TSAcquire"), EpicsOptions(wait=False)]
    ts_acquiring: A[SignalR[bool], PvSuffix("TSAcquiring")]
    ts_read: A[TriggerableCommand, PvSuffix("TSRead.PROC")]
    ts_num_points: A[SignalRW[int], PvSuffix("TSNumPoints")]
    ts_current_point: A[SignalR[int], PvSuffix("TSCurrentPoint")]
    ts_time_per_point: A[SignalRW[float], PvSuffix.rbv("TSTimePerPoint")]
    ts_averaging_time: A[SignalRW[float], PvSuffix.rbv("TSAveragingTime")]
    ts_num_average: A[SignalR[int], PvSuffix("TSNumAverage")]
    ts_elapsed_time: A[SignalR[float], PvSuffix("TSElapsedTime")]
    ts_acquire_mode: A[SignalRW[NDTimeSeriesAcquireMode], PvSuffix.rbv("TSAcquireMode")]
    ts_timestamp: A[SignalR[Array1D[np.float64]], PvSuffix("TSTimestamp")]
    ts_time_axis: A[SignalR[Array1D[np.float64]], PvSuffix("TSTimeAxis")]

    def __init__(
        self,
        prefix: str,
        num_channels: int = 0,
        with_pvi: bool = False,
        name: str = "",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.channels = DeviceVector(
            {i: NDTimeSeriesNIO(f"{prefix}{i}:") for i in range(1, num_channels + 1)}
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDCBFlushOnSoftTrgMode(StrictEnum):
    ON_NEW_IMAGE = "OnNewImage"
    IMMEDIATELY = "Immediately"


class NDCircularBuffIO(NDPluginBaseIO):
    """Plugin for flow control of arrays based on NDAttributes.

    This mirrors the interface provided by ADCore/db/NDCircularBuff.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginCircularBuff.html
    """

    pre_count: A[SignalRW[int], PvSuffix.rbv("PreCount")]
    post_count: A[SignalRW[int], PvSuffix.rbv("PostCount")]
    preset_trigger_count: A[SignalRW[int], PvSuffix.rbv("PresetTriggerCount")]
    # Disable put completion for trigger, since the busy record reset is broken
    # upstream. See https://github.com/areaDetector/ADCore/issues/604
    trigger_: A[SignalRW[bool], PvSuffix.rbv("Trigger"), EpicsOptions(wait=False)]
    capture: A[SignalRW[bool], PvSuffix.rbv("Capture"), EpicsOptions(wait=non_zero)]
    status_message: A[SignalR[str], PvSuffix("StatusMessage")]
    trigger_a: A[SignalRW[str], PvSuffix.rbv("TriggerA")]
    trigger_b: A[SignalRW[str], PvSuffix.rbv("TriggerB")]
    trigger_a_val: A[SignalR[float], PvSuffix("TriggerAVal")]
    trigger_b_val: A[SignalR[float], PvSuffix("TriggerBVal")]
    trigger_calc: A[SignalRW[str], PvSuffix.rbv("TriggerCalc")]
    trigger_calc_val: A[SignalR[float], PvSuffix("TriggerCalcVal")]
    current_qty: A[SignalR[int], PvSuffix("CurrentQty_RBV")]
    post_trigger_qty: A[SignalR[int], PvSuffix("PostTriggerQty_RBV")]
    actual_trigger_count: A[SignalR[int], PvSuffix("ActualTriggerCount_RBV")]

    # Added in ADCore R3-4
    flush_on_soft_trg: A[
        SignalRW[NDCBFlushOnSoftTrgMode], PvSuffix.rbv("FlushOnSoftTrg")
    ]


class NDProcessFilterCallbacks(StrictEnum):
    EVERY_ARRAY = "Every array"
    ARRAY_N_ONLY = "Array N only"


class NDProcessFilterType(StrictEnum):
    RECURSIVE_AVG = "RecursiveAve"
    AVERAGE = "Average"
    SUM = "Sum"
    DIFFERENCE = "Difference"
    RECURSIVE_AVG_DIFFERENCE = "RecursiveAveDiff"
    COPY_TO_FILTER = "CopyToFilter"


class NDProcessIO(NDPluginBaseIO):
    """Plugin for processing NDArray data.

    :param tiff_suffix:
        Deprecated, attach the TIFF plugin that loads background and flat field
        files with `plugins={"tiff": NDFileTIFFIO(prefix + tiff_suffix)}` instead.

    This mirrors the interface provided by ADCore/db/NDProcess.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginProcess.html
    """

    data_type_out: A[SignalRW[ADBaseDataType], PvSuffix.rbv("DataTypeOut")]
    save_background: A[SignalRW[bool], PvSuffix.rbv("SaveBackground")]
    enable_background: A[SignalRW[bool], PvSuffix.rbv("EnableBackground")]
    valid_background: A[SignalR[bool], PvSuffix("ValidBackground_RBV")]
    # Added in ADCore R3-3
    read_background_tiff_seq: A[
        TriggerableCommand, PvSuffix("ReadBackgroundTIFFSeq.PROC")
    ]

    save_flat_field: A[SignalRW[bool], PvSuffix.rbv("SaveFlatField")]
    enable_flat_field: A[SignalRW[bool], PvSuffix.rbv("EnableFlatField")]
    valid_flat_field: A[SignalR[bool], PvSuffix("ValidFlatField_RBV")]
    scale_flat_field: A[SignalRW[float], PvSuffix.rbv("ScaleFlatField")]
    # Added in ADCore R3-3
    read_flat_field_tiff_seq: A[
        TriggerableCommand, PvSuffix("ReadFlatFieldTIFFSeq.PROC")
    ]

    enable_offset_scale: A[SignalRW[bool], PvSuffix.rbv("EnableOffsetScale")]
    auto_offset_scale: A[SignalRW[bool], PvSuffix("AutoOffsetScale")]
    offset: A[SignalRW[float], PvSuffix.rbv("Offset")]
    scale: A[SignalRW[float], PvSuffix.rbv("Scale")]
    enable_low_clip: A[SignalRW[bool], PvSuffix.rbv("EnableLowClip")]
    enable_high_clip: A[SignalRW[bool], PvSuffix.rbv("EnableHighClip")]

    # The below signals were renamed in ADCore 3-13. Since
    # This is a relatively recent release, we are omitting them from the
    # IO class for now.
    # low_clip_thresh: A[SignalRW[float], PvSuffix.rbv("LowClipThresh")]
    # low_clip_value: A[SignalRW[float], PvSuffix.rbv("LowClipValue")]
    # high_clip_thresh: A[SignalRW[float], PvSuffix.rbv("HighClipThresh")]
    # high_clip_value: A[SignalRW[float], PvSuffix.rbv("HighClipValue")]

    enable_filter: A[SignalRW[bool], PvSuffix.rbv("EnableFilter")]
    reset_filter: A[TriggerableCommand, PvSuffix.rbv("ResetFilter")]
    auto_reset_filter: A[SignalRW[bool], PvSuffix.rbv("AutoResetFilter")]
    filter_type: A[SignalRW[NDProcessFilterType], PvSuffix("FilterType")]
    filter_callbacks: A[
        SignalRW[NDProcessFilterCallbacks], PvSuffix.rbv("FilterCallbacks")
    ]
    num_filter: A[SignalRW[int], PvSuffix.rbv("NumFilter")]
    num_filter_recip: A[SignalR[float], PvSuffix("NumFilterRecip")]
    num_filtered: A[SignalR[int], PvSuffix("NumFiltered_RBV")]
    o_offset: A[SignalRW[float], PvSuffix.rbv("OOffset")]
    o_scale: A[SignalRW[float], PvSuffix.rbv("OScale")]
    f_offset: A[SignalRW[float], PvSuffix.rbv("FOffset")]
    f_scale: A[SignalRW[float], PvSuffix.rbv("FScale")]
    r_offset: A[SignalRW[float], PvSuffix.rbv("ROffset")]

    def __init__(
        self,
        prefix: str,
        name: str = "",
        tiff_suffix: str | None = None,
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        plugins = dict(plugins or {})
        if tiff_suffix is not None:
            warnings.warn(
                "tiff_suffix is deprecated, pass "
                "plugins={'tiff': NDFileTIFFIO(prefix + tiff_suffix)} instead",
                DeprecationWarning,
                stacklevel=2,
            )
            if "tiff" in plugins:
                raise ValueError("Pass either tiff_suffix or plugins['tiff'], not both")
            plugins["tiff"] = NDFileTIFFIO(prefix + tiff_suffix)
        elif "tiff" not in plugins:
            # Until tiff_suffix is removed, keep tiff as None when there isn't one
            self.tiff = None
        # Recursive filter coefficients OC1-4, FC1-4 and RC1-2
        self.oc = _rw_rbv_vector(float, prefix + "OC{}", range(1, 5))
        self.fc = _rw_rbv_vector(float, prefix + "FC{}", range(1, 5))
        self.rc = _rw_rbv_vector(float, prefix + "RC{}", range(1, 3))
        super().__init__(prefix, name=name, plugins=plugins)


# Codec/compression classes


class ADBloscCompressor(StrictEnum):
    BLOSCLZ = "BloscLZ"
    LZ4 = "LZ4"
    LZ4HC = "LZ4HC"
    SNAPPY = "SNAPPY"
    ZLIB = "ZLIB"
    ZSTD = "ZSTD"


class ADBloscShuffle(StrictEnum):
    NONE = "None"
    BYTE = "Byte"
    BIT = "Bit"


class ADCompressMode(StrictEnum):
    COMPRESS = "Compress"
    DECOMPRESS = "Decompress"


# Compressor is superset enum, because LZ4HDF5 and Zlib were added only in ADCore R3-15
class ADCompressor(SupersetEnum):
    NONE = "None"
    JPEG = "JPEG"
    ZLIB = "Zlib"
    BLOSC = "Blosc"
    LZ4 = "LZ4"
    LZ4HDF5 = "LZ4HDF5"
    BSLZ4 = "BSLZ4"


class NDCodecStatus(StrictEnum):
    SUCCESS = "Success"
    WARNING = "Warning"
    ERROR = "Error"


class NDCodecIO(NDPluginBaseIO):
    """Plugin for compressing and decompressing NDArray data.

    This plugin was added in ADCore R3-4.

    This mirrors the interface provided by ADCore/db/NDCodec.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginCodec.html
    """

    # Added in ADCore R3-4
    compressor: A[SignalRW[ADCompressor], PvSuffix.rbv("Compressor")]
    mode: A[SignalRW[ADCompressMode], PvSuffix.rbv("Mode")]
    comp_factor: A[SignalR[float], PvSuffix("CompFactor_RBV")]
    jpeg_quality: A[SignalRW[int], PvSuffix.rbv("JPEGQuality")]
    blosc_compressor: A[SignalRW[ADBloscCompressor], PvSuffix.rbv("BloscCompressor")]
    blosc_c_level: A[SignalRW[int], PvSuffix.rbv("BloscCLevel")]
    blosc_shuffle: A[SignalRW[ADBloscShuffle], PvSuffix.rbv("BloscShuffle")]
    blosc_num_threads: A[SignalRW[int], PvSuffix.rbv("BloscNumThreads")]
    codec_status: A[SignalR[NDCodecStatus], PvSuffix("CodecStatus")]
    codec_error: A[SignalR[str], PvSuffix("CodecError")]

    # Added in ADCore R3-15
    # zlib_c_level: A[SignalRW[int], PvSuffix.rbv("ZlibCLevel")]
    # lz4_hdf5_block_size: A[SignalRW[int], PvSuffix.rbv("LZ4HDF5BlockSize")]


class NDAttributeNIO(EpicsDevice):
    """A single NDAttribute tracked by the attribute plugin.

    This mirrors the interface provided by ADCore/db/NDAttributeN.template.
    """

    attr_name: A[SignalRW[str], PvSuffix.rbv("AttrName")]
    value: A[SignalR[float], PvSuffix("Value_RBV")]
    value_sum: A[SignalR[float], PvSuffix("ValueSum_RBV")]


class NDAttributeIO(NDPluginBaseIO):
    """Plugin for exposing NDAttribute values as EPICS PVs.

    Each attribute is implemented as an instance of NDAttributeNIO at
    `{prefix}{i}:`, and the collection of attributes is held as a DeviceVector.

    This mirrors the interface provided by ADCore/db/NDAttribute.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginAttribute.html
    """

    reset: A[SignalRW[bool], PvSuffix("Reset")]

    def __init__(
        self,
        prefix,
        num_channels=8,
        with_pvi=False,
        name="",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.channels = DeviceVector(
            {i: NDAttributeNIO(f"{prefix}{i}:") for i in range(1, num_channels + 1)}
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDAttrPlotDataIO(Device):
    """A single data block of the attribute plot plugin.

    This mirrors the interface provided by ADCore/db/NDAttrPlotData.template.

    :param prefix: The PV prefix of the attribute plot plugin
    :param axis: The `AXIS` macro the data block was loaded with
    :param index: The `DATA_IND` macro the data block was loaded with
    """

    def __init__(self, prefix: str, axis: str, index: int, name: str = ""):
        block = f"{prefix}{axis}:"
        self.data = epics_signal_r(Array1D[np.float64], f"{block}Data{index}")
        self.data_label = epics_signal_r(str, f"{block}DataLabel{index}")
        self.data_select = epics_signal_rw_rbv(int, f"{block}DataSelect{index}")
        super().__init__(name)


class NDAttrPlotIO(NDPluginBaseIO):
    """Plugin for caching NDAttribute values for plotting.

    The attribute names are held in the `attrs` DeviceVector, and the exposed
    data blocks in the `data` DeviceVector, in the order given.

    This mirrors the interface provided by ADCore/db/NDAttrPlot.template,
    NDAttrPlotAttr.template and NDAttrPlotData.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginAttrPlot.html

    :param prefix: The PV prefix of the plugin
    :param num_attributes:
        The number of NDAttrPlotAttr.template instances, loaded with `ATTR_IND`
        from 0 to `num_attributes - 1`
    :param data_blocks:
        The `(AXIS, DATA_IND)` macros of each NDAttrPlotData.template instance
    """

    n_pts: A[SignalR[int], PvSuffix("NPts")]
    reset: A[TriggerableCommand, PvSuffix("Reset.PROC")]

    def __init__(
        self,
        prefix: str,
        num_attributes: int = 0,
        data_blocks: Sequence[tuple[str, int]] = (),
        with_pvi: bool = False,
        name: str = "",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.attrs = DeviceVector(
            {i: epics_signal_r(str, f"{prefix}Attr{i}") for i in range(num_attributes)}
        )
        self.data = DeviceVector(
            {
                i: NDAttrPlotDataIO(prefix, axis, index)
                for i, (axis, index) in enumerate(data_blocks)
            }
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDColorConvertFalseColor(StrictEnum):
    NONE = "None"
    RAINBOW = "Rainbow"
    IRON = "Iron"


class NDColorConvertIO(NDPluginBaseIO):
    """Plugin for converting between color modes.

    This mirrors the interface provided by ADCore/db/NDColorConvert.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginColorConvert.html
    """

    color_mode_out: A[SignalRW[ADBaseColorMode], PvSuffix.rbv("ColorModeOut")]
    false_color: A[SignalRW[NDColorConvertFalseColor], PvSuffix.rbv("FalseColor")]


class NDFFTDirection(StrictEnum):
    TIME_TO_FREQ = "Time to freq."
    FREQ_TO_TIME = "Freq. to time"


class NDFFTIO(NDPluginBaseIO):
    """Plugin for computing Fast Fourier Transforms of 1-D or 2-D arrays.

    This mirrors the interface provided by ADCore/db/NDFFT.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginFFT.html
    """

    name_: A[SignalRW[str], PvSuffix("Name")]
    fft_time_per_point: A[SignalRW[float], PvSuffix.rbv("FFTTimePerPoint")]
    fft_direction: A[SignalRW[NDFFTDirection], PvSuffix.rbv("FFTDirection")]
    fft_suppress_dc: A[SignalRW[bool], PvSuffix.rbv("FFTSuppressDC")]
    fft_num_average: A[SignalRW[int], PvSuffix.rbv("FFTNumAverage")]
    fft_num_averaged: A[SignalR[int], PvSuffix("FFTNumAveraged")]
    fft_reset_average: A[TriggerableCommand, PvSuffix("FFTResetAverage.PROC")]
    fft_time_axis: A[SignalR[Array1D[np.float64]], PvSuffix("FFTTimeAxis")]
    fft_freq_axis: A[SignalR[Array1D[np.float64]], PvSuffix("FFTFreqAxis")]
    fft_time_series: A[SignalR[Array1D[np.float64]], PvSuffix("FFTTimeSeries")]
    fft_real: A[SignalR[Array1D[np.float64]], PvSuffix("FFTReal")]
    fft_imaginary: A[SignalR[Array1D[np.float64]], PvSuffix("FFTImaginary")]
    fft_abs_value: A[SignalR[Array1D[np.float64]], PvSuffix("FFTAbsValue")]


class NDGatherIO(NDPluginBaseIO):
    """Plugin for gathering NDArrays from multiple ports into a single stream.

    The input ports and addresses `NDArrayPort_N` and `NDArrayAddress_N` are held
    in the `nd_array_ports` and `nd_array_addresses` DeviceVectors, keyed by N.

    This mirrors the interface provided by ADCore/db/NDGather.template and
    NDGatherN.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginGather.html
    """

    def __init__(
        self,
        prefix,
        num_inputs=8,
        with_pvi=False,
        name="",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        inputs = range(1, num_inputs + 1)
        self.nd_array_ports = _rw_rbv_vector(str, prefix + "NDArrayPort_{}", inputs)
        self.nd_array_addresses = _rw_rbv_vector(
            int, prefix + "NDArrayAddress_{}", inputs
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDOverlayShape(StrictEnum):
    CROSS = "Cross"
    RECTANGLE = "Rectangle"
    ELLIPSE = "Ellipse"
    TEXT = "Text"


class NDOverlayDrawMode(StrictEnum):
    SET = "Set"
    XOR = "XOR"


class NDOverlayFont(StrictEnum):
    FONT_6X13 = "6x13"
    FONT_6X13_BOLD = "6x13 Bold"
    FONT_9X15 = "9x15"
    FONT_9X15_BOLD = "9x15 Bold"


class NDOverlayNIO(EpicsDevice):
    """A single overlay drawn by the overlay plugin.

    This mirrors the interface provided by ADCore/db/NDOverlayN.template.
    """

    name_: A[SignalRW[str], PvSuffix.rbv("Name")]
    use: A[SignalRW[bool], PvSuffix.rbv("Use")]
    position_x: A[SignalRW[int], PvSuffix.rbv("PositionX")]
    position_y: A[SignalRW[int], PvSuffix.rbv("PositionY")]
    center_x: A[SignalRW[int], PvSuffix.rbv("CenterX")]
    center_y: A[SignalRW[int], PvSuffix.rbv("CenterY")]
    size_x: A[SignalRW[int], PvSuffix.rbv("SizeX")]
    size_y: A[SignalRW[int], PvSuffix.rbv("SizeY")]
    width_x: A[SignalRW[int], PvSuffix.rbv("WidthX")]
    width_y: A[SignalRW[int], PvSuffix.rbv("WidthY")]
    shape: A[SignalRW[NDOverlayShape], PvSuffix.rbv("Shape")]
    draw_mode: A[SignalRW[NDOverlayDrawMode], PvSuffix.rbv("DrawMode")]
    red: A[SignalRW[int], PvSuffix.rbv("Red")]
    green: A[SignalRW[int], PvSuffix.rbv("Green")]
    blue: A[SignalRW[int], PvSuffix.rbv("Blue")]
    display_text: A[SignalRW[str], PvSuffix.rbv("DisplayText")]
    time_stamp_format: A[SignalRW[str], PvSuffix.rbv("TimeStampFormat")]
    font: A[SignalRW[NDOverlayFont], PvSuffix.rbv("Font")]


class NDOverlayIO(NDPluginBaseIO):
    """Plugin for adding graphics overlays to an NDArray.

    Each overlay is implemented as an instance of NDOverlayNIO at
    `{prefix}{i}:`, and the collection of overlays is held as a DeviceVector.

    This mirrors the interface provided by ADCore/db/NDOverlay.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginOverlay.html
    """

    max_size_x: A[SignalR[int], PvSuffix("MaxSizeX_RBV")]
    max_size_y: A[SignalR[int], PvSuffix("MaxSizeY_RBV")]

    def __init__(
        self,
        prefix,
        num_channels=8,
        with_pvi=False,
        name="",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.channels = DeviceVector(
            {i: NDOverlayNIO(f"{prefix}{i}:") for i in range(1, num_channels + 1)}
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDPosPluginMode(StrictEnum):
    DISCARD = "Discard"
    KEEP = "Keep"


class NDPosPluginIO(NDPluginBaseIO):
    """Plugin for attaching positional information to NDArrays.

    This mirrors the interface provided by ADCore/db/NDPosPlugin.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginPos.html
    """

    filename: A[SignalRW[str], PvSuffix.rbv("Filename")]
    file_valid: A[SignalR[bool], PvSuffix("FileValid_RBV")]
    # The busy record only completes when all positions have been used, so
    # don't wait for it
    running: A[SignalRW[bool], PvSuffix.rbv("Running"), EpicsOptions(wait=False)]
    reset: A[SignalRW[bool], PvSuffix("Reset")]
    delete: A[SignalRW[bool], PvSuffix("Delete")]
    mode: A[SignalRW[NDPosPluginMode], PvSuffix.rbv("Mode")]
    qty: A[SignalR[int], PvSuffix("Qty_RBV")]
    index: A[SignalR[int], PvSuffix("Index_RBV")]
    position: A[SignalR[str], PvSuffix("Position_RBV")]
    missing: A[SignalRW[int], PvSuffix.rbv("Missing")]
    duplicate: A[SignalRW[int], PvSuffix.rbv("Duplicate")]
    expected_id: A[SignalR[int], PvSuffix("ExpectedID_RBV")]
    id_name: A[SignalRW[str], PvSuffix.rbv("IDName")]
    id_start: A[SignalRW[int], PvSuffix.rbv("IDStart")]
    id_difference: A[SignalRW[int], PvSuffix.rbv("IDDifference")]


class NDPvaIO(NDPluginBaseIO):
    """Plugin for serving NDArrays as NTNDArrays over pvAccess.

    Also use this for NDPluginPvxs (added in ADCore R3-15), which reimplements
    NDPluginPva using the PVXS library and is loaded with the same template.

    This mirrors the interface provided by ADCore/db/NDPva.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginPva.html
    and https://areadetector.github.io/areaDetector/ADCore/NDPluginPvxs.html

    :param prefix: The PV prefix of the plugin
    :param image_pv:
        The NTNDArray PV served by the plugin, which is set by the `pvName`
        argument of `NDPvaConfigure` or `NDPvxsConfigure` rather than in the
        template. Defaults to `{prefix}Image`, as in the example IOC. It is
        always accessed over pvAccess.
    """

    pv_name: A[SignalR[str], PvSuffix("PvName_RBV")]

    def __init__(
        self,
        prefix: str,
        image_pv: str | None = None,
        name: str = "",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        if image_pv is None:
            image_pv = prefix + "Image"
        # NTNDArrays are only available over pvAccess, so replace any protocol
        self.image = epics_signal_r(np.ndarray, "pva://" + image_pv.split("://", 1)[-1])
        super().__init__(prefix, name=name, plugins=plugins)


class NDScatterMethod(SubsetEnum):
    ROUND_ROBIN = "Round robin"


class NDScatterIO(NDPluginBaseIO):
    """Plugin for distributing NDArrays across multiple downstream plugins.

    This mirrors the interface provided by ADCore/db/NDScatter.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginScatter.html
    """

    scatter_method: A[SignalRW[NDScatterMethod], PvSuffix.rbv("ScatterMethod")]


class NDStdArraysIO(NDPluginBaseIO):
    """Plugin for exposing NDArray data as an EPICS waveform.

    This mirrors the interface provided by ADCore/db/NDStdArrays.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginStdArrays.html

    :param prefix: The PV prefix of the plugin
    :param dtype:
        The numpy dtype of the `ArrayData` waveform, which must match the `FTVL`
        macro the template was loaded with
    """

    def __init__(
        self,
        prefix: str,
        dtype: type[np.number] = np.uint8,
        name: str = "",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        self.array_data: SignalR[Array1D[np.number]] = epics_signal_r(
            Array1D[dtype], f"{prefix}ArrayData"
        )
        super().__init__(prefix, name=name, plugins=plugins)


class NDTransformType(StrictEnum):
    NONE = "None"
    ROT90 = "Rot90"
    ROT180 = "Rot180"
    ROT270 = "Rot270"
    MIRROR = "Mirror"
    ROT90_MIRROR = "Rot90Mirror"
    ROT180_MIRROR = "Rot180Mirror"
    ROT270_MIRROR = "Rot270Mirror"


class NDTransformIO(NDPluginBaseIO):
    """Plugin for rotating and mirroring NDArrays.

    This mirrors the interface provided by ADCore/db/NDTransform.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginTransform.html
    """

    type: A[SignalRW[NDTransformType], PvSuffix("Type")]


class NDBadPixelIO(NDPluginBaseIO):
    """Plugin for replacing bad pixels in NDArrays.

    This plugin was added in ADCore R3-11.

    This mirrors the interface provided by ADCore/db/NDBadPixel.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginBadPixel.html
    """

    # Added in ADCore R3-11
    file_name: A[SignalRW[str], PvSuffix("FileName")]


# Classes for filewriters


class ADFileWriteMode(StrictEnum):
    SINGLE = "Single"
    CAPTURE = "Capture"
    STREAM = "Stream"


class NDFileIO(NDArrayBaseIO):
    """Base class from which file writing drivers are derived.

    This mirrors the interface provided by ADCore/ADApp/Db/NDFile.template.
    It does not include any plugin-related fields, for that see NDFilePluginIO.
    """

    file_path: A[SignalRW[str], PvSuffix.rbv("FilePath")]
    file_name: A[SignalRW[str], PvSuffix.rbv("FileName")]
    file_path_exists: A[SignalR[bool], PvSuffix("FilePathExists_RBV")]
    file_template: A[SignalRW[str], PvSuffix.rbv("FileTemplate")]
    full_file_name: A[SignalR[str], PvSuffix("FullFileName_RBV")]
    file_number: A[SignalRW[int], PvSuffix("FileNumber")]
    auto_increment: A[SignalRW[bool], PvSuffix("AutoIncrement")]
    file_write_mode: A[SignalRW[ADFileWriteMode], PvSuffix.rbv("FileWriteMode")]
    num_capture: A[SignalRW[int], PvSuffix.rbv("NumCapture")]
    num_captured: A[SignalR[int], PvSuffix("NumCaptured_RBV")]
    capture: A[SignalRW[bool], PvSuffix.rbv("Capture"), EpicsOptions(wait=non_zero)]
    array_size0: A[SignalR[int], PvSuffix("ArraySize0")]
    array_size1: A[SignalR[int], PvSuffix("ArraySize1")]
    create_directory: A[SignalRW[int], PvSuffix("CreateDirectory")]
    lazy_open: A[SignalRW[bool], PvSuffix.rbv("LazyOpen")]
    auto_save: A[SignalRW[bool], PvSuffix.rbv("AutoSave")]
    write_file: A[SignalRW[bool], PvSuffix.rbv("WriteFile")]
    read_file: A[SignalRW[bool], PvSuffix.rbv("ReadFile")]
    # Each file plugin defines its own choices, so use str rather than an enum.
    # FileFormat and FileFormat_RBV have different choices, so only use FileFormat
    file_format: A[SignalRW[str], PvSuffix("FileFormat")]
    delete_driver_file: A[SignalRW[bool], PvSuffix.rbv("DeleteDriverFile")]
    write_status: A[SignalR[bool], PvSuffix("WriteStatus")]
    write_message: A[SignalR[str], PvSuffix("WriteMessage")]
    temp_suffix: A[SignalRW[str], PvSuffix.rbv("TempSuffix")]


NDPluginFileIOT = TypeVar("NDPluginFileIOT", bound="NDPluginFileIO")


class NDPluginFileIO(NDPluginBaseIO, NDFileIO):
    """Base class from which file plugins are derived.

    This mirrors the interface provided by ADCore/db/NDFile.template when added to
    NDPluginBase.template
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDPluginFile.html
    """

    ...


class NDFileHDF5Compression(StrictEnum):
    NONE = "None"
    NBIT = "N-bit"
    SZIP = "szip"
    ZLIB = "zlib"
    BLOSC = "Blosc"
    BSLZ4 = "BSLZ4"
    LZ4 = "LZ4"
    JPEG = "JPEG"


class NDFileHDF5IO(NDPluginFileIO):
    """Plugin for storing data in HDF5 file format.

    This mirrors the interface provided by ADCore/db/NDFileHDF5.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDFileHDF5.html
    """

    position_mode: A[SignalRW[bool], PvSuffix.rbv("PositionMode")]
    compression: A[SignalRW[NDFileHDF5Compression], PvSuffix.rbv("Compression")]
    num_extra_dims: A[SignalRW[int], PvSuffix.rbv("NumExtraDims")]
    swmr_mode: A[SignalRW[bool], PvSuffix.rbv("SWMRMode")]
    num_frames_flush: A[SignalRW[int], PvSuffix.rbv("NumFramesFlush")]
    xml_file_name: A[SignalRW[str], PvSuffix.rbv("XMLFileName")]
    num_frames_chunks: A[SignalRW[int], PvSuffix.rbv("NumFramesChunks")]

    # Chunking and alignment
    num_row_chunks: A[SignalRW[int], PvSuffix.rbv("NumRowChunks")]
    num_col_chunks: A[SignalRW[int], PvSuffix.rbv("NumColChunks")]
    nd_attribute_chunk: A[SignalRW[int], PvSuffix.rbv("NDAttributeChunk")]
    boundary_align: A[SignalRW[int], PvSuffix.rbv("BoundaryAlign")]
    boundary_threshold: A[SignalRW[int], PvSuffix.rbv("BoundaryThreshold")]
    fill_value: A[SignalRW[float], PvSuffix.rbv("FillValue")]

    # Attributes and performance
    store_attr: A[SignalRW[bool], PvSuffix.rbv("StoreAttr")]
    store_perform: A[SignalRW[bool], PvSuffix.rbv("StorePerform")]
    dim_att_datasets: A[SignalRW[bool], PvSuffix.rbv("DimAttDatasets")]
    run_time: A[SignalR[float], PvSuffix("RunTime")]
    io_speed: A[SignalR[float], PvSuffix("IOSpeed")]

    # XML layout
    xml_valid: A[SignalR[bool], PvSuffix("XMLValid_RBV")]
    xml_error_msg: A[SignalR[str], PvSuffix("XMLErrorMsg_RBV")]

    # SWMR
    swmr_supported: A[SignalR[bool], PvSuffix("SWMRSupported_RBV")]
    swmr_active: A[SignalR[bool], PvSuffix("SWMRActive_RBV")]
    swmr_cb_counter: A[SignalR[int], PvSuffix("SWMRCbCounter_RBV")]

    # Compression options
    s_zip_num_pixels: A[SignalRW[int], PvSuffix.rbv("SZipNumPixels")]
    z_level: A[SignalRW[int], PvSuffix.rbv("ZLevel")]
    num_data_bits: A[SignalRW[int], PvSuffix.rbv("NumDataBits")]
    data_bits_offset: A[SignalRW[int], PvSuffix.rbv("DataBitsOffset")]

    # Added in ADCore R3-2
    blosc_shuffle: A[SignalRW[ADBloscShuffle], PvSuffix.rbv("BloscShuffle")]
    blosc_compressor: A[SignalRW[ADBloscCompressor], PvSuffix.rbv("BloscCompressor")]
    blosc_level: A[SignalRW[int], PvSuffix.rbv("BloscLevel")]

    # Added in ADCore R3-5
    flush_now: A[SignalRW[bool], PvSuffix("FlushNow")]

    # Added in ADCore R3-6
    chunk_size_auto: A[SignalRW[bool], PvSuffix.rbv("ChunkSizeAuto")]
    jpeg_quality: A[SignalRW[int], PvSuffix.rbv("JPEGQuality")]

    def __init__(
        self,
        prefix: str = "",
        with_pvi: bool = False,
        name: str = "",
        plugins: Mapping[str, NDPluginBaseIO] | None = None,
    ):
        # Extra dimensions are keyed 0-9, which correspond to the N, X, Y, 3-9
        # suffixes of their PVs
        suffixes = dict(enumerate(["N", "X", "Y", *map(str, range(3, 10))]))
        self.extra_dim_size = DeviceVector(
            {
                i: epics_signal_rw_rbv(int, f"{prefix}ExtraDimSize{s}")
                for i, s in suffixes.items()
            }
        )
        self.extra_dim_name = DeviceVector(
            {
                i: epics_signal_r(str, f"{prefix}ExtraDimName{s}_RBV")
                for i, s in suffixes.items()
            }
        )
        # There is no chunking PV for the N dimension
        self.extra_dim_chunk = DeviceVector(
            {
                i: epics_signal_rw_rbv(int, f"{prefix}ExtraDimChunk{s}")
                for i, s in suffixes.items()
                if i > 0
            }
        )
        # Position mode dimension names and indices
        self.pos_name_dim = DeviceVector(
            {
                i: epics_signal_rw_rbv(str, f"{prefix}PosNameDim{s}")
                for i, s in suffixes.items()
            }
        )
        self.pos_index_dim = DeviceVector(
            {
                i: epics_signal_rw_rbv(str, f"{prefix}PosIndexDim{s}")
                for i, s in suffixes.items()
            }
        )
        super().__init__(prefix, with_pvi, name, plugins=plugins)


class NDFileJPEGIO(NDPluginFileIO):
    """Plugin for storing data in JPEG file format.

    This mirrors the interface provided by ADCore/db/NDFileJPEG.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDFileJPEG.html
    """

    jpeg_quality: A[SignalRW[int], PvSuffix.rbv("JPEGQuality")]


class NDFileTIFFIO(NDPluginFileIO):
    """Plugin for storing data in TIFF file format.

    Added even without extra signals, to allow differentiation from other file writers,
    for example to assign a default mock class.

    This mirrors the interface provided by ADCore/db/NDFileTIFF.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDFileTIFF.html
    """

    ...


# The 32 bit depth was added in ADCore R3-1
class NDFileMagickBitDepth(SupersetEnum):
    BITS_1 = "1"
    BITS_8 = "8"
    BITS_16 = "16"
    BITS_32 = "32"


class NDFileMagickCompressType(StrictEnum):
    NONE = "None"
    BZIP = "BZip"
    FAX = "FAX"
    GROUP_4 = "Group 4"
    JPEG = "JPEG"
    LZW = "LZW"
    RLE = "RLE"
    ZIP = "Zip"


class NDFileMagickIO(NDPluginFileIO):
    """Plugin for storing data in any file format supported by GraphicsMagick.

    This mirrors the interface provided by ADCore/db/NDFileMagick.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDFileMagick.html
    """

    quality: A[SignalRW[int], PvSuffix.rbv("Quality")]
    bit_depth: A[SignalRW[NDFileMagickBitDepth], PvSuffix.rbv("BitDepth")]
    compress_type: A[SignalRW[NDFileMagickCompressType], PvSuffix.rbv("CompressType")]


class NDFileNexusIO(NDPluginFileIO):
    """Plugin for storing data in NeXus file format.

    This mirrors the interface provided by ADCore/db/NDFileNexus.template.
    See HTML docs at https://areadetector.github.io/areaDetector/ADCore/NDFileNexus.html
    """

    template_file_path: A[SignalRW[str], PvSuffix.rbv("TemplateFilePath")]
    template_file_name: A[SignalRW[str], PvSuffix.rbv("TemplateFileName")]
    file_template_valid: A[SignalR[bool], PvSuffix("FileTemplateValid")]
