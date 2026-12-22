import asyncio
import os
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from unittest.mock import ANY, call

import pytest

from ophyd_async.core import (
    AutoIncrementingPathProvider,
    EnableDisable,
    StaticFilenameProvider,
    StaticPathProvider,
    TriggerInfo,
    get_mock,
    init_devices,
    set_mock_value,
)
from ophyd_async.epics import adcore, adsimdetector
from ophyd_async.epics.adcore import (
    ADHDFDataLogic,
    ADMultipartDataLogic,
    NDArrayDescription,
)
from ophyd_async.testing import assert_has_calls


@pytest.fixture
async def hdf_det(
    static_path_provider: StaticPathProvider,
) -> adcore.AreaDetector[adcore.ADBaseIO]:
    async with init_devices(mock=True):
        detector = adsimdetector.SimDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            plugins={"stats": adcore.NDStatsIO("PREFIX:STATS:")},
        )
    set_mock_value(detector.driver.array_size_x, 1024)
    set_mock_value(detector.driver.array_size_y, 768)
    set_mock_value(detector.driver.data_type, adcore.ADBaseDataType.UINT16)
    return detector


async def test_start_provider_opens_the_file_and_starts_capture(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
    static_path_provider: StaticPathProvider,
):
    writer = hdf_det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.file_path_exists, True)
    logic = ADHDFDataLogic(
        array_description=NDArrayDescription(
            shape_signals=[hdf_det.driver.array_size_y, hdf_det.driver.array_size_x],
            data_type_signal=hdf_det.driver.data_type,
            color_mode_signal=hdf_det.driver.color_mode,
        ),
        path_provider=static_path_provider,
        driver=hdf_det.driver,
        writer=writer,
    )

    assert await writer.capture.get_value() is False

    made = await logic.start_provider("det", 1, 0.1, 0)
    assert made is not None
    assert await writer.capture.get_value() is True
    assert await writer.file_name.get_value() != ""


@pytest.mark.parametrize(
    "always_enable,plugin_enabled,makes_provider",
    [
        # The default serves, whatever the plugin was set to
        (True, EnableDisable.DISABLE, True),
        # Following the plugin, a disabled one writes nothing...
        (False, EnableDisable.DISABLE, False),
        # ...and an enabled one still writes
        (False, EnableDisable.ENABLE, True),
    ],
)
async def test_hdf_follows_the_plugin_when_not_enabling_it(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
    static_path_provider: StaticPathProvider,
    always_enable: bool,
    plugin_enabled: EnableDisable,
    makes_provider: bool,
):
    writer = hdf_det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(writer.enable_callbacks, plugin_enabled)
    logic = ADHDFDataLogic(
        array_description=NDArrayDescription(
            shape_signals=[hdf_det.driver.array_size_y, hdf_det.driver.array_size_x],
            data_type_signal=hdf_det.driver.data_type,
            color_mode_signal=hdf_det.driver.color_mode,
        ),
        path_provider=static_path_provider,
        driver=hdf_det.driver,
        writer=writer,
        always_enable=always_enable,
    )

    made = await logic.start_provider("det", 1, 0.1, 0)
    assert (made is not None) is makes_provider
    # Starting switches the plugin on either way, and sitting out writes nothing
    assert await writer.capture.get_value() is makes_provider
    assert await writer.enable_callbacks.get_value() is (
        EnableDisable.ENABLE if makes_provider else EnableDisable.DISABLE
    )


@pytest.mark.parametrize("kind", ["hdf", "jpeg", "tiff"])
@pytest.mark.parametrize(
    "plugin_enabled,makes_provider",
    [
        (EnableDisable.DISABLE, False),
        (EnableDisable.ENABLE, True),
    ],
)
async def test_a_writer_follows_its_plugin_by_default(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
    static_path_provider: StaticPathProvider,
    kind: str,
    plugin_enabled: EnableDisable,
    makes_provider: bool,
):
    factory = getattr(adcore.ADWriterFactory, kind)(static_path_provider)
    writer, logic = factory("PREFIX:", hdf_det.driver, [])
    async with init_devices(mock=True):
        writer.set_name(kind)
        await writer.connect(mock=True)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(writer.enable_callbacks, plugin_enabled)

    made = await logic.start_provider("det", 1, 0.1, 0)

    assert (made is not None) is makes_provider


async def test_hdf_writer_file_not_found(hdf_det: adcore.AreaDetector[adcore.ADBaseIO]):
    await hdf_det.stage()
    with pytest.raises(
        FileNotFoundError, match=r"Path .* doesn't exist or not writable!"
    ):
        await hdf_det.prepare(TriggerInfo())


async def test_hdf_writer_passes_parent_name_to_path_provider(tmp_path: Path):
    pp = AutoIncrementingPathProvider(
        StaticFilenameProvider("test"), tmp_path, max_digits=3
    )
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:", adcore.ADWriterFactory.hdf(pp), name="sim_detector"
        )

    writer = det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    await det.stage()
    await det.prepare(TriggerInfo())
    assert (
        await writer.file_path.get_value()
        == str(tmp_path) + os.sep + "sim_detector_000" + os.sep
    )


async def test_prepare_hdf(
    static_path_provider: StaticPathProvider,
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
):
    writer = hdf_det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    await hdf_det.stage()
    # Only the calls after stage() are of interest
    get_mock(hdf_det).reset_mock()
    await hdf_det.prepare(TriggerInfo(number_of_events=3))
    assert_has_calls(
        hdf_det,
        [
            # From prepare
            call.driver.image_mode.put(adcore.ADImageMode.MULTIPLE),
            call.driver.num_images.put(3),
            call.hdf.num_frames_chunks.put(1),
            call.hdf.nd_attribute_chunk.put(16384),
            call.hdf.num_frames_flush.put(1),
            call.hdf.chunk_size_auto.put(True),
            call.hdf.num_extra_dims.put(0),
            call.hdf.lazy_open.put(True),
            call.hdf.swmr_mode.put(True),
            call.hdf.xml_file_name.put(""),
            call.hdf.enable_callbacks.put(EnableDisable.ENABLE),
            call.hdf.create_directory.put(0),
            call.hdf.file_path.put(f"{static_path_provider().directory_path}{os.sep}"),
            call.hdf.file_name.put("ophyd_async_tests"),
            call.hdf.file_template.put("%s%s.h5"),
            call.hdf.auto_increment.put(True),
            call.hdf.file_number.put(0),
            call.hdf.file_write_mode.put(adcore.ADFileWriteMode.STREAM),
            call.hdf.num_capture.put(0),
            call.hdf.capture.put(True),
        ],
    )


@pytest.mark.parametrize(
    "factory_cls,extension",
    [
        (adcore.ADWriterFactory.jpeg, ".jpg"),
        (adcore.ADWriterFactory.tiff, ".tiff"),
    ],
)
async def test_prepare_multipart(
    static_path_provider: StaticPathProvider, factory_cls, extension: str
):
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector("PREFIX:", factory_cls(static_path_provider))
    name = factory_cls.__name__
    writer = det.get_plugin(name, adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    await det.stage()
    # Only the calls after stage() are of interest
    get_mock(det).reset_mock()
    await det.prepare(TriggerInfo(number_of_events=3))
    assert_has_calls(
        writer,
        [
            call.lazy_open.put(True),
            call.enable_callbacks.put(EnableDisable.ENABLE),
            call.create_directory.put(0),
            call.file_path.put(f"{static_path_provider().directory_path}{os.sep}"),
            call.file_name.put("ophyd_async_tests"),
            call.file_template.put("%s%s_%6.6d" + extension),
            call.auto_increment.put(True),
            call.file_number.put(0),
            call.file_write_mode.put(adcore.ADFileWriteMode.STREAM),
            call.num_capture.put(0),
            call.capture.put(True),
        ],
    )


# A frame is 768 * 1024 * 2 bytes
FRAME_BYTES = 1572864


@pytest.mark.parametrize(
    "flush_period,livetime,deadtime,exposures_per_collection,compression,"
    "max_chunk_bytes,expected_frames_per_chunk",
    [
        # 0.5s flush / 0.01s period -> 50 frames per chunk (#1309)
        (0.5, 0.01, 0.0, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 50),
        # 0.5s flush / 0.05s period -> 10 frames per chunk
        (0.5, 0.04, 0.01, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 10),
        # A sub-frame flush period floors to a single frame per chunk
        (0.001, 0.05, 0.0, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 1),
        # 5 exposures of 0.01s make each frame written, so 0.5s holds 10
        (0.5, 0.01, 0.0, 5, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 10),
        # No flush period: readable as soon as written
        (0.0, 0.01, 0.0, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 1),
        # Unknown collection period
        (0.5, 0.0, 0.0, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 1),
        # 211 frames per flush, but only 100 fit in the cap
        (2.11, 0.01, 0.0, 1, adcore.NDFileHDF5Compression.NONE, 100 * FRAME_BYTES, 100),
        # Compressed chunks are never flushed part filled
        (0.5, 0.01, 0.0, 1, adcore.NDFileHDF5Compression.ZLIB, 100 * FRAME_BYTES, 1),
    ],
)
async def test_hdf_chunk_sized_from_flush_period(
    static_path_provider: StaticPathProvider,
    flush_period: float,
    livetime: float,
    deadtime: float,
    exposures_per_collection: int,
    compression: adcore.NDFileHDF5Compression,
    max_chunk_bytes: int,
    expected_frames_per_chunk: int,
):
    """A TriggerInfo flush_period sizes the HDF chunk from the collection period."""
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(
                static_path_provider, max_chunk_bytes=max_chunk_bytes
            ),
            # Averages the exposures of each collection into one frame
            plugins={"proc": adcore.NDProcessIO("PREFIX:PROC:")},
        )
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)
    set_mock_value(det.driver.data_type, adcore.ADBaseDataType.UINT16)
    writer = det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(writer.compression, compression)
    await det.stage()
    await det.prepare(
        TriggerInfo(
            livetime=livetime,
            deadtime=deadtime,
            exposures_per_collection=exposures_per_collection,
            number_of_events=3,
            flush_period=flush_period,
        )
    )
    assert await writer.num_frames_chunks.get_value() == expected_frames_per_chunk
    assert await writer.num_frames_flush.get_value() == expected_frames_per_chunk
    assert await writer.nd_attribute_chunk.get_value() == 16384
    await det.kickoff()
    (sr, *_) = [doc async for doc in det.collect_asset_docs(3)]
    await det.unstage()
    assert sr[0] == "stream_resource"
    assert sr[1]["parameters"]["chunk_shape"] == (
        expected_frames_per_chunk,
        768,
        1024,
    )


@pytest.fixture
async def ioc_chunking_det(
    static_path_provider: StaticPathProvider,
) -> adcore.AreaDetector[adcore.ADBaseIO]:
    async with init_devices(mock=True):
        detector = adsimdetector.SimDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider, calculate_chunking=False),
        )
    set_mock_value(detector.driver.array_size_x, 1024)
    set_mock_value(detector.driver.array_size_y, 768)
    set_mock_value(detector.driver.data_type, adcore.ADBaseDataType.UINT16)
    set_mock_value(
        detector.get_plugin("hdf", adcore.NDFileHDF5IO).file_path_exists, True
    )
    return detector


@pytest.mark.parametrize(
    "ioc_chunk,ioc_attribute_chunk,expected_chunk",
    # A fresh IOC reads 0 for both
    [(0, 0, 1), (8, 200, 8)],
)
async def test_hdf_without_calculate_chunking_uses_the_ioc_chunks(
    ioc_chunking_det: adcore.AreaDetector[adcore.ADBaseIO],
    ioc_chunk: int,
    ioc_attribute_chunk: int,
    expected_chunk: int,
):
    writer = ioc_chunking_det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.num_frames_chunks, ioc_chunk)
    set_mock_value(writer.nd_attribute_chunk, ioc_attribute_chunk)
    await ioc_chunking_det.stage()

    await ioc_chunking_det.prepare(
        TriggerInfo(livetime=0.01, number_of_events=3, flush_period=0.5)
    )

    (sr, *_) = [doc async for doc in ioc_chunking_det.collect_asset_docs(3)]
    assert sr[0] == "stream_resource"
    assert sr[1]["parameters"]["chunk_shape"] == (expected_chunk, 768, 1024)
    assert await writer.num_frames_flush.get_value() == expected_chunk
    # The IOC's chunks are left as they were
    assert await writer.num_frames_chunks.get_value() == ioc_chunk
    assert await writer.nd_attribute_chunk.get_value() == ioc_attribute_chunk


async def test_hdf_compressed_ioc_chunk_of_many_frames_raises(
    ioc_chunking_det: adcore.AreaDetector[adcore.ADBaseIO],
):
    writer = ioc_chunking_det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.compression, adcore.NDFileHDF5Compression.BLOSC)
    set_mock_value(writer.num_frames_chunks, 8)
    await ioc_chunking_det.stage()

    with pytest.raises(ValueError, match="NumFramesChunks.*is 8"):
        await ioc_chunking_det.prepare(
            TriggerInfo(livetime=0.01, number_of_events=3, flush_period=0.5)
        )


@pytest.mark.parametrize(
    "factory_cls,is_hdf",
    [
        (adcore.ADWriterFactory.hdf, True),
        (adcore.ADWriterFactory.jpeg, False),
        (adcore.ADWriterFactory.tiff, False),
    ],
)
async def test_can_specify_different_uri_and_path(
    tmp_path: Path,
    factory_cls,
    is_hdf: bool,
):
    # Create a static path provider that will return a specific directory
    expected_uri = f"file://nfs-share-host{tmp_path.absolute().as_posix()}/different/"
    path_provider = StaticPathProvider(
        StaticFilenameProvider("test"), tmp_path, directory_uri=expected_uri
    )
    path_info = path_provider()

    async with init_devices(mock=True):
        det = adsimdetector.SimDetector("PREFIX:", factory_cls(path_provider))
    writer = det.get_plugin(factory_cls.__name__, adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    await det.stage()
    await det.prepare(TriggerInfo())
    await det.kickoff()
    docs = [doc async for doc in det.collect_asset_docs(1)]
    await det.unstage()

    # Make sure we set the write path to the directory_path attr from our path info
    assert await writer.file_path.get_value() == str(tmp_path) + os.sep

    # Then, check to make sure our resource doc uses the overridden URI
    assert len(docs) == 2
    assert docs[0][0] == "stream_resource"
    stream_resource = docs[0][1]

    # With HDF writer, the URI points directly to the file. For other writers, since a
    # dataset is many files, point to the directory instead.
    if is_hdf:
        expected_uri += path_info.filename + ".h5"

    assert stream_resource["uri"] == expected_uri


@pytest.mark.parametrize(
    "expected_separator,write_path",
    [
        (
            "\\",
            PureWindowsPath("C:\\Users\\test\\AppData\\Local\\Temp\\ophyd_async_tests"),
        ),
        (
            "/",
            PurePosixPath("/tmp/ophyd_async_tests"),
        ),
    ],
)
@pytest.mark.parametrize(
    "factory_cls,is_hdf",
    [
        (adcore.ADWriterFactory.hdf, True),
        (adcore.ADWriterFactory.jpeg, False),
        (adcore.ADWriterFactory.tiff, False),
    ],
)
async def test_can_override_uri_with_different_path_semantics(
    expected_separator: str,
    write_path: PurePath,
    factory_cls,
    is_hdf: bool,
):
    expected_uri = "file://nfs-share/something/"
    path_provider = StaticPathProvider(
        StaticFilenameProvider("test"), write_path, directory_uri=expected_uri
    )
    path_info = path_provider()

    async with init_devices(mock=True):
        det = adsimdetector.SimDetector("PREFIX:", factory_cls(path_provider))
    writer = det.get_plugin(factory_cls.__name__, adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    await det.stage()
    await det.prepare(TriggerInfo())
    await det.kickoff()
    docs = [doc async for doc in det.collect_asset_docs(1)]
    await det.unstage()

    assert await writer.file_path.get_value() == f"{write_path}{expected_separator}"
    assert len(docs) == 2
    assert docs[0][0] == "stream_resource"
    stream_resource = docs[0][1]

    # With HDF writer, the URI points directly to the file. For other writers, since a
    # dataset is many files, point to the directory instead.
    if is_hdf:
        expected_uri += path_info.filename + ".h5"

    assert stream_resource["uri"] == expected_uri


async def test_stats_describe_raises_error_with_dbr_native(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
):
    stats = hdf_det.get_plugin("stats")
    writer = hdf_det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(
        stats.nd_attributes_file,
        """<?xml version='1.0' encoding='utf-8'?>
<Attributes>
    <Attribute
        name="mydetector-Temperature"
        type="EPICS_PV"
        source="LINKAM:TEMP"
        dbrtype="DBR_NATIVE"/>
</Attributes>
""",
    )
    await hdf_det.stage()
    with pytest.raises(
        RuntimeError,
        match="NDAttribute mydetector-Temperature has dbrtype DBR_NATIVE,"
        " which is not supported",
    ):
        await hdf_det.trigger()


@pytest.mark.parametrize(
    "color_mode,shape",
    [
        (adcore.ADBaseColorMode.MONO, [1, 768, 1024]),
        (adcore.ADBaseColorMode.BAYER, RuntimeError),
        (adcore.ADBaseColorMode.RGB1, [1, 3, 768, 1024]),
        (adcore.ADBaseColorMode.RGB2, RuntimeError),
        (adcore.ADBaseColorMode.RGB3, RuntimeError),
        (adcore.ADBaseColorMode.YUV444, RuntimeError),
        (adcore.ADBaseColorMode.YUV422, RuntimeError),
        (adcore.ADBaseColorMode.YUV421, RuntimeError),
    ],
)
async def test_describe_different_color_modes(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
    color_mode: adcore.ADBaseColorMode,
    shape: list[int] | type[RuntimeError],
):
    writer = hdf_det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(hdf_det.driver.color_mode, color_mode)
    await hdf_det.stage()
    if shape is RuntimeError:
        # Expected to fail for this mode
        with pytest.raises(
            RuntimeError,
            match=f"Unsupported ColorMode {color_mode.value}!"
            " Only Mono and RGB1 are supported.",
        ):
            await hdf_det.prepare(TriggerInfo())
    else:
        # Expected to give the right shape in the descriptor
        await hdf_det.prepare(TriggerInfo())
        describe = await hdf_det.describe()
        assert describe == {
            "detector": {
                "dtype": "array",
                "dtype_numpy": "<u2",
                "external": "STREAM:",
                "shape": shape,
                "source": ANY,
            },
        }


async def test_3d_dataset_shape(hdf_det: adcore.AreaDetector[adcore.ADBaseIO]):
    writer = hdf_det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(hdf_det.driver.array_size_z, 10)
    await hdf_det.stage()
    await hdf_det.prepare(TriggerInfo())
    describe = await hdf_det.describe()
    assert describe == {
        "detector": {
            "dtype": "array",
            "dtype_numpy": "<u2",
            "external": "STREAM:",
            "shape": [1, 10, 768, 1024],
            "source": ANY,
        },
    }


async def _start_waits_for_a_zero_counter(logic, counter, previous: int = 5) -> None:
    set_mock_value(counter, previous)
    starting = asyncio.create_task(logic.start_provider("det", 1, 0.1, 0))
    await asyncio.sleep(0.1)
    # The IOC has not yet reset NumCaptured, so the detector's baseline would
    # be the previous scan's count
    assert not starting.done()
    set_mock_value(counter, 0)
    assert await asyncio.wait_for(starting, timeout=1) is not None


async def test_hdf_start_waits_for_num_captured_to_read_zero(
    hdf_det: adcore.AreaDetector[adcore.ADBaseIO],
    static_path_provider: StaticPathProvider,
):
    writer = hdf_det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(writer.file_path_exists, True)
    logic = ADHDFDataLogic(
        array_description=NDArrayDescription(
            shape_signals=[hdf_det.driver.array_size_y, hdf_det.driver.array_size_x],
            data_type_signal=hdf_det.driver.data_type,
            color_mode_signal=hdf_det.driver.color_mode,
        ),
        path_provider=static_path_provider,
        driver=hdf_det.driver,
        writer=writer,
    )
    await _start_waits_for_a_zero_counter(logic, writer.num_captured)


async def test_multipart_start_waits_for_num_captured_to_read_zero(
    static_path_provider: StaticPathProvider,
):
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:", adcore.ADWriterFactory.tiff(static_path_provider)
        )
    writer = det.get_plugin("tiff", adcore.NDPluginFileIO)
    set_mock_value(writer.file_path_exists, True)
    logic = ADMultipartDataLogic(
        array_description=NDArrayDescription(
            shape_signals=[det.driver.array_size_y, det.driver.array_size_x],
            data_type_signal=det.driver.data_type,
            color_mode_signal=det.driver.color_mode,
        ),
        path_provider=static_path_provider,
        writer=writer,
        extension=".tiff",
        mimetype="multipart/related;type=image/tiff",
    )
    await _start_waits_for_a_zero_counter(logic, writer.num_captured)
