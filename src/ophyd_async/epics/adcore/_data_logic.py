import asyncio
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Generic
from xml.etree import ElementTree as ET

import numpy as np

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    EnableDisable,
    PathInfo,
    PathProvider,
    SignalR,
    StreamResourceDataProvider,
    StreamResourceInfo,
    UnboundedDataLogic,
    set_and_wait_for_value,
    wait_for_value,
)
from ophyd_async.epics.core import stop_busy_record

from ._io import (
    ADBaseColorMode,
    ADBaseDataType,
    ADBaseIO,
    ADFileWriteMode,
    NDArrayBaseIO,
    NDFileHDF5Compression,
    NDFileHDF5IO,
    NDFileJPEGIO,
    NDFileTIFFIO,
    NDPluginBaseIO,
    NDPluginBaseIOT,
    NDPluginFileIO,
    plugin_is_enabled,
)
from ._ndattribute import NDAttributeDataType, NDAttributePvDbrType

# Values in an NDAttribute chunk, which the IOC falls back to when it is 0
_NDATTRIBUTE_CHUNK = 16384

# The DLS GPFS block size
_MAX_CHUNK_BYTES = 16 * 1024 * 1024


@dataclass
class NDArrayDescription:
    """Signals that describe the shape and data type of an NDArray frame.

    :param shape_signals: Signals providing the frame dimensions (e.g.
        ``size_y``, ``size_x``).  Zero-valued entries are filtered out, so it
        is safe to include ``array_size_z`` for 2-D detectors.
    :param data_type_signal: Signal providing the pixel data type.
    :param color_mode_signal: Signal providing the colour mode (MONO or RGB1).
    """

    shape_signals: Sequence[SignalR[int]]
    data_type_signal: SignalR[ADBaseDataType]
    color_mode_signal: SignalR[ADBaseColorMode]


async def get_ndarray_shape_and_dtype(
    array_description: NDArrayDescription,
) -> tuple[tuple[int, ...], np.dtype]:
    """The shape of one NDArray frame and its numpy data type."""
    shape, datatype, color_mode = await asyncio.gather(
        asyncio.gather(*[sig.get_value() for sig in array_description.shape_signals]),
        array_description.data_type_signal.get_value(),
        array_description.color_mode_signal.get_value(),
    )
    # Remove entries in shape that are zero
    shape = [x for x in shape if x > 0]
    if datatype is ADBaseDataType.UNDEFINED:
        raise ValueError(
            f"{array_description.data_type_signal.source} is blank, "
            "this is not supported"
        )
    if color_mode == ADBaseColorMode.RGB1:
        shape = [3, *shape]
    elif color_mode != ADBaseColorMode.MONO:
        raise RuntimeError(
            f"Unsupported ColorMode {color_mode}! Only Mono and RGB1 are supported."
        )
    return tuple(shape), np.dtype(datatype.value.lower())


async def get_ndattribute_dtype_source(
    elements: Sequence[NDArrayBaseIO],
) -> dict[str, tuple[str, str]]:
    nd_attribute_xmls = await asyncio.gather(
        *[x.nd_attributes_file.get_value() for x in elements]
    )
    ndattribute_dtypes: dict[str, tuple[str, str]] = {}
    for maybe_xml in nd_attribute_xmls:
        # This is the check that ADCore does to see if it is an XML string
        # rather than a filename to parse
        if "<Attributes>" in maybe_xml:
            root = ET.fromstring(maybe_xml)
            for child in root:
                if child.attrib.get("type", "EPICS_PV") == "EPICS_PV":
                    dbrtype = child.attrib.get("dbrtype", "DBR_NATIVE")
                    if dbrtype == "DBR_NATIVE":
                        raise RuntimeError(
                            f"NDAttribute {child.attrib['name']} has dbrtype "
                            "DBR_NATIVE, which is not supported"
                        )
                    dtype_numpy = NDAttributePvDbrType[dbrtype].value
                    source = "ca://" + child.attrib["source"]
                else:
                    datatype = child.attrib.get("datatype", "INT")
                    dtype_numpy = NDAttributeDataType[datatype].value
                    source = ""
                ndattribute_dtypes[child.attrib["name"]] = (dtype_numpy, source)
    return ndattribute_dtypes


async def prepare_file_paths(
    path_info: PathInfo, file_template: str, writer: NDPluginFileIO
):
    # Set the directory creation depth first, since dir creation callback happens
    # when directory path PV is processed.
    await writer.create_directory.set(path_info.create_dir_depth)
    # When setting the path for windows based AD IOCs, areaDetector adds a '/'
    # rather than a '\\', which will cause the readback to never register the
    # same value.
    # Ensure that trailing separator is added to the directory path to avoid this.
    if isinstance(path_info.directory_path, PureWindowsPath):
        directory_path = f"{path_info.directory_path}\\"
    else:
        directory_path = f"{path_info.directory_path}/"
    await asyncio.gather(
        writer.file_path.set(directory_path),
        writer.file_name.set(path_info.filename),
        writer.file_template.set(file_template),
        writer.auto_increment.set(True),
        writer.file_number.set(0),
        writer.file_write_mode.set(ADFileWriteMode.STREAM),
    )
    # Check the path exists on the host
    if not await writer.file_path_exists.get_value():
        msg = f"Path {directory_path} doesn't exist or not writable!"
        raise FileNotFoundError(msg)
    # Overwrite num_capture to go forever
    await writer.num_capture.set(0)


async def _start_capture(writer: NDPluginFileIO) -> None:
    await set_and_wait_for_value(writer.capture, True, wait_for_set_completion=False)
    # Capturing resets NumCaptured, which the detector reads as its baseline
    await wait_for_value(writer.num_captured, 0, timeout=DEFAULT_TIMEOUT)


@dataclass
class ADHDFDataLogic(UnboundedDataLogic[StreamResourceDataProvider]):
    """Data logic for AreaDetector HDF5 writer plugin.

    :param array_description: Signals describing the NDArray shape and data type.
    :param path_provider: Callable that provides path information for file writing.
    :param writer: The NDFileHDFIO plugin instance.
    :param driver: The AreaDetector driver instance to extract NDAttributes from.
    :param plugins: Additional NDPluginBaseIO instances to extract NDAttributes from.
    :param datakey_suffix: Suffix to append to the data key for the main dataset
    :param hinted: Include the image in hints. Set False for BestEffortCallback.
    :param calculate_chunking: Set `NumFramesChunks` and `NDAttributeChunk` from the
        flush period and `max_chunk_bytes`. If False they are read from the IOC, which
        must be set to 1 frame per chunk when the frames are compressed upstream of
        the writer. `NumFramesFlush` is set either way.
    :param max_chunk_bytes: The most bytes of images a chunk may hold.
    """

    array_description: NDArrayDescription
    path_provider: PathProvider
    writer: NDFileHDF5IO
    driver: NDArrayBaseIO | None = None
    plugins: Sequence[NDPluginBaseIO] = ()
    datakey_suffix: str = ""
    hinted: bool = True
    #: False sits out the scans of a stage if the plugin's EnableCallbacks PV is
    #: off at the first prepare. True serves every scan. Starting switches it on.
    always_enable: bool = False
    calculate_chunking: bool = True
    max_chunk_bytes: int = _MAX_CHUNK_BYTES

    async def start_provider(
        self,
        name: str,
        collections_per_event: int,
        collection_period: float,
        flush_period: float,
    ) -> StreamResourceDataProvider | None:
        if not self.always_enable and not await plugin_is_enabled(self.writer):
            return None
        datakey_name = name + self.datakey_suffix
        path_info = self.path_provider(datakey_name)
        (shape, dtype), ndattribute_dtype_sources = await asyncio.gather(
            get_ndarray_shape_and_dtype(self.array_description),
            get_ndattribute_dtype_source(
                (self.driver, *self.plugins) if self.driver else (*self.plugins,)
            ),
        )
        frame_bytes = math.prod(shape) * dtype.itemsize
        frames_per_chunk, attribute_chunk = await self._calculate_chunk_sizes(
            frame_bytes, collection_period, flush_period
        )
        main_dataset = StreamResourceInfo(
            data_key=datakey_name,
            shape=shape,
            chunk_shape=(frames_per_chunk, *shape),
            dtype_numpy=dtype.str,
            parameters={"dataset": "/entry/data/data"},
        )
        ndattribute_datasets = [
            StreamResourceInfo(
                data_key=attr_name,
                shape=(),
                chunk_shape=(attribute_chunk,),
                dtype_numpy=dtype_numpy,
                source=source,
                parameters={"dataset": f"/entry/instrument/NDAttributes/{attr_name}"},
            )
            for attr_name, (dtype_numpy, source) in ndattribute_dtype_sources.items()
        ]
        # ADCore refuses a flush period shorter than the chunk, so set the chunk first
        if self.calculate_chunking:
            await self.writer.num_frames_chunks.set(frames_per_chunk)
            await self.writer.nd_attribute_chunk.set(attribute_chunk)
        await self.writer.num_frames_flush.set(frames_per_chunk)
        # Setup the HDF writer
        await asyncio.gather(
            # Whole frames per chunk, so chunk_shape is right
            self.writer.chunk_size_auto.set(True),
            self.writer.num_extra_dims.set(0),
            self.writer.lazy_open.set(True),
            self.writer.swmr_mode.set(True),
            self.writer.xml_file_name.set(""),
            self.writer.enable_callbacks.set(EnableDisable.ENABLE),
            prepare_file_paths(
                path_info=path_info, file_template="%s%s.h5", writer=self.writer
            ),
        )
        await _start_capture(self.writer)
        return StreamResourceDataProvider(
            uri=f"{path_info.directory_uri}{path_info.filename}.h5",
            resources=[main_dataset] + ndattribute_datasets,
            mimetype="application/x-hdf5",
            collections_written_signal=self.writer.num_captured,
            collections_per_event=collections_per_event,
            flush_signal=self.writer.flush_now,
        )

    async def _calculate_chunk_sizes(
        self, frame_bytes: int, collection_period: float, flush_period: float
    ) -> tuple[int, int]:
        """Return the frames per image chunk and the values per NDAttribute chunk."""
        compressed = await self.writer.compression.get_value() != (
            NDFileHDF5Compression.NONE
        )
        if self.calculate_chunking:
            attribute_chunk = _NDATTRIBUTE_CHUNK
            if compressed:
                frames_per_chunk = 1
            else:
                frames_per_flush = 1
                if flush_period > 0 and collection_period > 0:
                    frames_per_flush = max(1, round(flush_period / collection_period))
                frames_in_cap = max(1, self.max_chunk_bytes // frame_bytes)
                frames_per_chunk = min(frames_per_flush, frames_in_cap)
        else:
            # An IOC that has never been set reads 0 for both
            frames_per_chunk = await self.writer.num_frames_chunks.get_value() or 1
            attribute_chunk = (
                await self.writer.nd_attribute_chunk.get_value() or _NDATTRIBUTE_CHUNK
            )
            if compressed and frames_per_chunk > 1:
                raise ValueError(
                    f"{self.writer.compression.source} is not None, so a chunk "
                    f"must hold 1 frame, but {self.writer.num_frames_chunks.source} "
                    f"is {frames_per_chunk}. Set it to 1 on the IOC."
                )
        return frames_per_chunk, attribute_chunk

    async def ensure_stopped(self) -> None:
        await stop_busy_record(self.writer.capture)

    def get_hinted_fields(self, name: str) -> Sequence[str]:
        return [name + self.datakey_suffix] if self.hinted else []


@dataclass
class ADMultipartDataLogic(UnboundedDataLogic[StreamResourceDataProvider]):
    """Data logic for multipart AreaDetector file writers (e.g. JPEG, TIFF).

    :param array_description: Signals describing the NDArray shape and data type.
    :param path_provider: Callable that provides path information for file writing.
    :param writer: The NDFilePluginIO instance.
    :param extension: File extension for the written files (e.g. ".jpg", ".tiff").
    :param mimetype:
        Mimetype for the written files (e.g. "multipart/related;type=image/jpeg").
    :param datakey_suffix: Suffix to append to the data key for the main dataset
    :param hinted: Include the image in hints. Set False for BestEffortCallback.
    :param always_enable:
        False sits out the scans of a stage if the plugin's EnableCallbacks PV
        is off at the first prepare. True serves every scan. Starting switches
        it on.
    """

    array_description: NDArrayDescription
    path_provider: PathProvider
    writer: NDPluginFileIO
    extension: str
    mimetype: str
    datakey_suffix: str = ""
    hinted: bool = True
    always_enable: bool = False

    async def start_provider(
        self,
        name: str,
        collections_per_event: int,
        collection_period: float,
        flush_period: float,
    ) -> StreamResourceDataProvider | None:
        # A multipart writer writes one file per frame, so there is nothing to
        # size from the periods
        if not self.always_enable and not await plugin_is_enabled(self.writer):
            return None
        datakey_name = name + self.datakey_suffix
        path_info = self.path_provider(datakey_name)
        shape, dtype = await get_ndarray_shape_and_dtype(self.array_description)
        main_dataset = StreamResourceInfo(
            data_key=datakey_name,
            shape=shape,
            chunk_shape=(1, *shape),
            dtype_numpy=dtype.str,
            parameters={"template": path_info.filename + "_{:06d}" + self.extension},
        )
        # Setup the file writer
        await asyncio.gather(
            self.writer.lazy_open.set(True),
            prepare_file_paths(
                path_info=path_info,
                file_template="%s%s_%6.6d" + self.extension,
                writer=self.writer,
            ),
            self.writer.enable_callbacks.set(EnableDisable.ENABLE),
        )
        await _start_capture(self.writer)
        return StreamResourceDataProvider(
            uri=path_info.directory_uri,
            resources=[main_dataset],
            mimetype=self.mimetype,
            collections_written_signal=self.writer.num_captured,
            collections_per_event=collections_per_event,
        )

    async def ensure_stopped(self) -> None:
        await stop_busy_record(self.writer.capture)

    def get_hinted_fields(self, name: str) -> Sequence[str]:
        return [name + self.datakey_suffix] if self.hinted else []


@dataclass
class ADWriterFactory(Generic[NDPluginBaseIOT]):
    """Factory that creates a plugin and its matching data logic.

    Construct using the static methods `hdf`, `jpeg` or `tiff`, then pass one
    or more instances to `AreaDetector` as positional `*writer_factories`
    arguments.  When the detector is initialised
    `__call__` is invoked with the detector's PV `prefix`, its `driver`, and the
    flat list of extra `plugins`; it returns the writer device and the
    corresponding data logic.

    :param writer_cls: Concrete `NDPluginBaseIO` subclass to instantiate.
    :param writer_suffix: PV suffix appended to *prefix* to form the writer's PV prefix.
    :param writer_name:
        Attribute name under which the writer device is stored on the
        `AreaDetector` instance.  Each static method defaults to its own name
        (``"hdf"``, ``"jpeg"``, ``"tiff"``); override when passing multiple
        factories so each writer gets a distinct name.
    :param datakey_suffix: Suffix appended to the datakey name in stream resources.
    :param array_description:
        Override the array shape/type description built from the driver.
        May be an `NDArrayDescription` instance or a callable
        ``(driver) → NDArrayDescription``; use a callable when the description
        depends on signals that are only available once the driver has been
        constructed (e.g. inside a detector subclass that creates its own driver).
    :param data_logic_factory:
        Callable `(writer, array_description, driver, plugins) → data logic`
        that builds the data logic given the already-constructed writer.
    """

    writer_cls: type[NDPluginBaseIOT]
    writer_suffix: str
    writer_name: str
    datakey_suffix: str
    array_description: (
        NDArrayDescription | Callable[[ADBaseIO], NDArrayDescription] | None
    )
    data_logic_factory: Callable[
        [NDPluginBaseIOT, NDArrayDescription, ADBaseIO, Sequence[NDPluginBaseIO]],
        UnboundedDataLogic,
    ]

    def __call__(
        self,
        prefix: str,
        driver: ADBaseIO,
        plugins: Sequence[NDPluginBaseIO],
    ) -> tuple[NDPluginBaseIOT, UnboundedDataLogic]:
        """Instantiate the writer plugin and build the data logic.

        :param prefix: EPICS PV prefix for the detector (same as `AreaDetector.prefix`).
        :param driver: The detector driver, used to read array shape/type metadata.
        :param plugins: Additional plugins whose NDAttribute XML files should be
            included in HDF5 metadata.
        :return: ``(writer, data_logic)`` tuple ready to attach to the detector.
        """
        writer = self.writer_cls(prefix + self.writer_suffix)
        if callable(self.array_description):
            array_description = self.array_description(driver)
        elif self.array_description is not None:
            array_description = self.array_description
        else:
            array_description = NDArrayDescription(
                shape_signals=[
                    driver.array_size_z,
                    driver.array_size_y,
                    driver.array_size_x,
                ],
                data_type_signal=driver.data_type,
                color_mode_signal=driver.color_mode,
            )
        data_logic = self.data_logic_factory(writer, array_description, driver, plugins)
        return writer, data_logic

    @staticmethod
    def hdf(
        path_provider: PathProvider,
        writer_suffix: str = "HDF1:",
        writer_name: str = "hdf",
        datakey_suffix: str = "",
        array_description: NDArrayDescription
        | Callable[[ADBaseIO], NDArrayDescription]
        | None = None,
        hinted: bool = True,
        always_enable: bool = False,
        calculate_chunking: bool = True,
        max_chunk_bytes: int = _MAX_CHUNK_BYTES,
    ) -> "ADWriterFactory[NDFileHDF5IO]":
        """Create a factory for an HDF5 file writer.

        :param path_provider: Provides file path information for each acquisition.
        :param writer_suffix: PV suffix for the NDFileHDF5 plugin, defaults to
            ``HDF1:``.
        :param writer_name:
            Attribute name for the writer on the detector, defaults to
            ``"hdf"``.
        :param datakey_suffix: Suffix appended to the datakey name, defaults to ``""``.
        :param array_description:
            Override the array shape/type description built from the driver.
            Pass an `NDArrayDescription` or a callable ``(driver) → NDArrayDescription``
            when the shape/type comes from a plugin rather than the main driver
            (e.g. an ROI plugin).
        :param hinted: Include the image in hints. Set False for BestEffortCallback.
        :param always_enable: False (the default) sits out the scans of a stage
            if the plugin's EnableCallbacks PV is off at the first prepare, so
            another data logic can serve them. True serves every scan. Starting
            switches the plugin on either way.
        :param calculate_chunking: See `ADHDFDataLogic`. Pass False when frames
            are compressed upstream of the writer.
        :param max_chunk_bytes: See `ADHDFDataLogic`.
        """
        return ADWriterFactory(
            writer_cls=NDFileHDF5IO,
            writer_suffix=writer_suffix,
            writer_name=writer_name,
            datakey_suffix=datakey_suffix,
            array_description=array_description,
            data_logic_factory=lambda writer, desc, driver, plugins: ADHDFDataLogic(
                array_description=desc,
                path_provider=path_provider,
                writer=writer,
                driver=driver,
                plugins=list(plugins),
                datakey_suffix=datakey_suffix,
                hinted=hinted,
                always_enable=always_enable,
                calculate_chunking=calculate_chunking,
                max_chunk_bytes=max_chunk_bytes,
            ),
        )

    @staticmethod
    def jpeg(
        path_provider: PathProvider,
        writer_suffix: str = "JPEG1:",
        writer_name: str = "jpeg",
        datakey_suffix: str = "",
        array_description: NDArrayDescription
        | Callable[[ADBaseIO], NDArrayDescription]
        | None = None,
        hinted: bool = True,
        always_enable: bool = False,
    ) -> "ADWriterFactory[NDFileJPEGIO]":
        """Create a factory for a JPEG file writer.

        :param path_provider: Provides file path information for each acquisition.
        :param writer_suffix: PV suffix for the NDPluginFile plugin, defaults to
            ``JPEG1:``.
        :param writer_name:
            Attribute name for the writer on the detector, defaults to
            ``"jpeg"``.
        :param datakey_suffix: Suffix appended to the datakey name, defaults to ``""``.
        :param array_description:
            Override the array shape/type description built from the driver.
            Pass an `NDArrayDescription` or a callable ``(driver) → NDArrayDescription``
            when the shape/type comes from a plugin.
        :param hinted: Include the image in hints. Set False for BestEffortCallback.
        :param always_enable: False (the default) sits out the scans of a stage
            if the plugin's EnableCallbacks PV is off at the first prepare, so
            another data logic can serve them. True serves every scan. Starting
            switches the plugin on either way.
        """
        return ADWriterFactory(
            writer_cls=NDFileJPEGIO,
            writer_suffix=writer_suffix,
            writer_name=writer_name,
            datakey_suffix=datakey_suffix,
            array_description=array_description,
            data_logic_factory=lambda writer, desc, driver, plugins: (
                ADMultipartDataLogic(
                    array_description=desc,
                    path_provider=path_provider,
                    writer=writer,
                    extension=".jpg",
                    mimetype="multipart/related;type=image/jpeg",
                    datakey_suffix=datakey_suffix,
                    hinted=hinted,
                    always_enable=always_enable,
                )
            ),
        )

    @staticmethod
    def tiff(
        path_provider: PathProvider,
        writer_suffix: str = "TIFF1:",
        writer_name: str = "tiff",
        datakey_suffix: str = "",
        array_description: NDArrayDescription
        | Callable[[ADBaseIO], NDArrayDescription]
        | None = None,
        hinted: bool = True,
        always_enable: bool = False,
    ) -> "ADWriterFactory[NDFileTIFFIO]":
        """Create a factory for a TIFF file writer.

        :param path_provider: Provides file path information for each acquisition.
        :param writer_suffix: PV suffix for the NDPluginFile plugin, defaults to
            ``TIFF1:``.
        :param writer_name:
            Attribute name for the writer on the detector, defaults to
            ``"tiff"``.
        :param datakey_suffix: Suffix appended to the datakey name, defaults to ``""``.
        :param array_description:
            Override the array shape/type description built from the driver.
            Pass an `NDArrayDescription` or a callable ``(driver) → NDArrayDescription``
            when the shape/type comes from a plugin.
        :param hinted: Include the image in hints. Set False for BestEffortCallback.
        :param always_enable: False (the default) sits out the scans of a stage
            if the plugin's EnableCallbacks PV is off at the first prepare, so
            another data logic can serve them. True serves every scan. Starting
            switches the plugin on either way.
        """
        return ADWriterFactory(
            writer_cls=NDFileTIFFIO,
            writer_suffix=writer_suffix,
            writer_name=writer_name,
            datakey_suffix=datakey_suffix,
            array_description=array_description,
            data_logic_factory=lambda writer, desc, driver, plugins: (
                ADMultipartDataLogic(
                    array_description=desc,
                    path_provider=path_provider,
                    writer=writer,
                    extension=".tiff",
                    mimetype="multipart/related;type=image/tiff",
                    datakey_suffix=datakey_suffix,
                    hinted=hinted,
                    always_enable=always_enable,
                )
            ),
        )
