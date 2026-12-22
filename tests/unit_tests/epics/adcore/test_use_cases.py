from unittest.mock import ANY

import pytest

from ophyd_async.core import (
    EnableDisable,
    StaticPathProvider,
    TransitionError,
    TriggerInfo,
    callback_on_mock_put,
    init_devices,
    set_mock_value,
)
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.epics import adaravis, adcore, adsimdetector
from ophyd_async.epics.core import epics_signal_r
from ophyd_async.testing import assert_reading, wait_for_pending_wakeups

DRIVER_CONFIG = {
    "det-driver-acquire_period",
    "det-driver-acquire_time",
    "det-driver-firmware_version",
    "det-driver-image_mode",
    "det-driver-manufacturer",
    "det-driver-model",
    "det-driver-num_images",
    "det-driver-sdk_version",
    "det-driver-serial_number",
}
STATS_CONFIG = {
    "det-stats-bgd_width",
    "det-stats-centroid_threshold",
    "det-stats-compute_centroid",
    "det-stats-compute_histogram",
    "det-stats-compute_profiles",
    "det-stats-compute_statistics",
    "det-stats-cursor_x",
    "det-stats-cursor_y",
    "det-stats-hist_max",
    "det-stats-hist_min",
    "det-stats-hist_size",
}
STATS_SCALARS = {
    "det-stats-max_value",
    "det-stats-max_x",
    "det-stats-max_y",
    "det-stats-mean_value",
    "det-stats-min_value",
    "det-stats-min_x",
    "det-stats-min_y",
    "det-stats-total",
}


async def test_step_scan_hdf_detector_with_stats_and_temp(
    static_path_provider: StaticPathProvider,
):
    stat = adcore.NDStatsIO("PREFIX:STATS:")
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            plugins={"stats": stat},
        )
        temp = epics_signal_r(float, "SAMP:TEMP:RBV")
    # Plugins are not registered automatically; opt this one in
    det.set_readable_format(stat, Format.CHILD)
    ndattributes = [
        adcore.NDAttributeParam(
            name="det-sum",
            param="TOTAL",
            datatype=adcore.NDAttributeDataType.DOUBLE,
            description="Sum of the array",
        ),
        adcore.NDAttributePv(
            name="sample-temp",
            signal=temp,
            dbrtype=adcore.NDAttributePvDbrType.DBR_DOUBLE,
            description="Temperature of the sample",
        ),
    ]
    set_mock_value(stat.nd_attributes_file, adcore.ndattributes_to_xml(ndattributes))
    writer = det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(det.driver.acquire_period, 0.1)
    set_mock_value(det.driver.acquire_time, 0.05)
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)

    await det.stage()
    # ensure_ready sets WaitForPlugins so read() sees this frame's scalars
    assert await det.driver.wait_for_plugins.get_value() is True
    config_description = await det.describe_configuration()
    assert set(config_description) == DRIVER_CONFIG | STATS_CONFIG
    config = await det.read_configuration()
    assert set(config) == DRIVER_CONFIG | STATS_CONFIG
    assert config["det-driver-acquire_period"]["value"] == 0.1
    assert config["det-driver-acquire_time"]["value"] == 0.05
    with pytest.raises(TransitionError, match="describe needs a successful prepare"):
        await det.describe()
    # Need to tell it the path is valid
    set_mock_value(writer.file_path_exists, True)
    # When arm is pressed, then make a single frame
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 1)
    )
    # Trigger a single frame then describe, get hints and read
    await det.trigger()
    path_info = static_path_provider()
    uri = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/{path_info.filename}.h5"
    description = await det.describe()
    stats_description = {k: v for k, v in description.items() if k in STATS_SCALARS}
    assert set(stats_description) == STATS_SCALARS
    assert {k: v for k, v in description.items() if k not in STATS_SCALARS} == {
        "det": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [1, 768, 1024],
            "source": uri,
        },
        "det-sum": {
            "dtype": "number",
            "dtype_numpy": "<f8",
            "external": "STREAM:",
            "shape": [1],
            "source": uri,
        },
        "sample-temp": {
            "dtype": "number",
            "dtype_numpy": "<f8",
            "external": "STREAM:",
            "shape": [1],
            "source": "ca://SAMP:TEMP:RBV",
        },
    }
    assert det.hints == {
        "fields": [
            "det-stats-min_value",
            "det-stats-max_value",
            "det-stats-mean_value",
            "det-stats-total",
            "det",
        ]
    }
    reading = await det.read()
    # Stats scalar signals appear in read alongside stream data
    assert set(reading) == STATS_SCALARS
    docs = [doc async for doc in det.collect_asset_docs()]
    sr = docs[:3]
    sd = docs[3:]
    assert sr == [
        (
            "stream_resource",
            {
                "data_key": "det",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (1, 768, 1024),
                    "dataset": "/entry/data/data",
                },
                "uid": ANY,
                "uri": uri,
            },
        ),
        (
            "stream_resource",
            {
                "data_key": "det-sum",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (16384,),
                    "dataset": "/entry/instrument/NDAttributes/det-sum",
                },
                "uid": ANY,
                "uri": uri,
            },
        ),
        (
            "stream_resource",
            {
                "data_key": "sample-temp",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (16384,),
                    "dataset": "/entry/instrument/NDAttributes/sample-temp",
                },
                "uid": ANY,
                "uri": uri,
            },
        ),
    ]
    assert sd == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 1},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": sr[i][1]["uid"],
                "uid": ANY,
            },
        )
        for i in range(3)
    ]
    # Check we can prepare and do a second one
    await det.prepare(TriggerInfo(collection_timeout=0.1))
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 2)
    )
    await det.trigger()
    readings = await det.read()
    assert set(readings) == STATS_SCALARS
    docs = [doc async for doc in det.collect_asset_docs()]
    # Each prepare starts new resources in the same file, the indices carrying on
    new_sr, sd = docs[:3], docs[3:]
    assert new_sr == [(name, {**doc, "uid": ANY}) for name, doc in sr]
    assert {doc["uid"] for _, doc in new_sr}.isdisjoint(doc["uid"] for _, doc in sr)
    assert sd == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 1, "stop": 2},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": new_sr[i][1]["uid"],
                "uid": ANY,
            },
        )
        for i in range(3)
    ]
    # And if we trigger again without updating num_captured then we timeout
    with pytest.raises(
        TimeoutError, match="Timeout Error while waiting 0.1s to update"
    ):
        await det.trigger()


async def test_step_scan_tiff_detector(
    static_path_provider: StaticPathProvider,
):
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:", adcore.ADWriterFactory.tiff(static_path_provider)
        )

    writer = det.get_plugin("tiff", adcore.NDPluginFileIO)
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)

    await det.stage()
    # Need to tell it the path is valid
    set_mock_value(writer.file_path_exists, True)
    # When arm is pressed, then make a single frame
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 1)
    )
    # Trigger a single frame then describe and read
    await det.trigger()
    path_info = static_path_provider()
    description = await det.describe()
    uri_dir = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/"
    assert description == {
        "det": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [1, 768, 1024],
            "source": uri_dir,
        },
    }
    assert det.hints == {"fields": ["det"]}
    readings = await det.read()
    assert readings == {}
    docs = [doc async for doc in det.collect_asset_docs()]
    sr = docs[:1]
    sd = docs[1:]
    assert sr == [
        (
            "stream_resource",
            {
                "data_key": "det",
                "mimetype": "multipart/related;type=image/tiff",
                "parameters": {
                    "chunk_shape": (1, 768, 1024),
                    "template": "ophyd_async_tests_{:06d}.tiff",
                },
                "uid": ANY,
                "uri": uri_dir,
            },
        ),
    ]
    assert sd == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 1},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": sr[0][1]["uid"],
                "uid": ANY,
            },
        ),
    ]


async def test_flyscan_aravis_detector(static_path_provider: StaticPathProvider):
    async with init_devices(mock=True):
        det = adaravis.AravisDetector(
            "PREFIX:", adcore.ADWriterFactory.hdf(static_path_provider)
        )

    writer = det.get_plugin("hdf", adcore.NDPluginFileIO)
    set_mock_value(det.driver.model, "A funny model")
    set_mock_value(det.driver.acquire_period, 0.1)
    set_mock_value(det.driver.acquire_time, 0.05)
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)
    await det.stage()
    # Check the model is in the configuration too
    config_description = await det.describe_configuration()
    assert set(config_description) == DRIVER_CONFIG
    config = await det.read_configuration()
    assert set(config) == DRIVER_CONFIG
    assert config["det-driver-acquire_period"]["value"] == 0.1
    assert config["det-driver-acquire_time"]["value"] == 0.05
    assert config["det-driver-model"]["value"] == "A funny model"
    # Prepare for N frames
    set_mock_value(writer.file_path_exists, True)
    await det.prepare(TriggerInfo(collections_per_event=3, number_of_events=5))
    # Check it is making 3 collections in each event
    path_info = static_path_provider()
    description = await det.describe()
    uri = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/{path_info.filename}.h5"
    assert description == {
        "det": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [3, 768, 1024],
            "source": uri,
        },
    }
    assert det.hints == {"fields": ["det"]}
    # Kick it off and start it completing
    await det.kickoff()
    status = det.complete()
    # Check it makes nothing
    docs = [doc async for doc in det.collect_asset_docs()]
    assert docs == []
    # Make 2 and 1/3 events and check they are produced
    set_mock_value(writer.num_captured, 7)
    docs = [doc async for doc in det.collect_asset_docs()]
    sr = docs[:1]
    assert docs == [
        (
            "stream_resource",
            {
                "data_key": "det",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (1, 768, 1024),
                    "dataset": "/entry/data/data",
                },
                "uid": ANY,
                "uri": uri,
            },
        ),
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 2},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": ANY,
                "uid": ANY,
            },
        ),
    ]
    assert not status.done
    # Update and check it completes
    set_mock_value(writer.num_captured, 15)
    docs = [doc async for doc in det.collect_asset_docs()]
    assert docs == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 2, "stop": 5},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": ANY,
                "uid": ANY,
            },
        ),
    ]
    await wait_for_pending_wakeups()
    assert status.done
    # Check that another kickoff without prepare is not allowed
    with pytest.raises(
        RuntimeError,
        match="cannot go to FLYING from FLOWN",
    ):
        await det.kickoff()
    # But preparing again is ok
    await det.prepare(TriggerInfo(collections_per_event=3, number_of_events=3))
    await det.kickoff()
    # Completing starts a new resource in the same file, the indices carrying on
    status = det.complete()
    set_mock_value(writer.num_captured, 24)
    docs = [doc async for doc in det.collect_asset_docs()]
    new_sr = docs[:1]
    assert new_sr == [(name, {**doc, "uid": ANY}) for name, doc in sr]
    assert new_sr[0][1]["uid"] != sr[0][1]["uid"]
    assert docs[1:] == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 5, "stop": 8},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": new_sr[0][1]["uid"],
                "uid": ANY,
            },
        ),
    ]
    await wait_for_pending_wakeups()
    assert status.done


async def test_2_rois_with_hdf(tmp_path):
    path_provider = StaticPathProvider(
        lambda datakey_name=None: str(datakey_name), tmp_path
    )
    roi1 = adcore.NDROIIO("PREFIX:ROI1")
    roi2 = adcore.NDROIIO("PREFIX:ROI2")
    async with init_devices(mock=True):
        det = adaravis.AravisDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(
                path_provider,
                writer_suffix="HDF1:",
                writer_name="hdf1",
                datakey_suffix="-roi1",
                array_description=lambda driver: adcore.NDArrayDescription(
                    shape_signals=(roi1.size_y, roi1.size_x),
                    data_type_signal=driver.data_type,
                    color_mode_signal=driver.color_mode,
                ),
            ),
            adcore.ADWriterFactory.hdf(
                path_provider,
                writer_suffix="HDF2:",
                writer_name="hdf2",
                datakey_suffix="-roi2",
                array_description=lambda driver: adcore.NDArrayDescription(
                    shape_signals=(roi2.size_y, roi2.size_x),
                    data_type_signal=driver.data_type,
                    color_mode_signal=driver.color_mode,
                ),
            ),
            plugins={"roi1": roi1, "roi2": roi2},
        )
    hdf1 = det.get_plugin("hdf1", adcore.NDFileHDF5IO)
    hdf2 = det.get_plugin("hdf2", adcore.NDFileHDF5IO)
    await det.stage()

    # When arm is pressed, then make a single frame on each HDF
    def publish_captured(v):
        set_mock_value(hdf1.num_captured, 1)
        set_mock_value(hdf2.num_captured, 1)

    callback_on_mock_put(det.driver.acquire, publish_captured)
    # Setup the size of the rois and say the directory exists
    set_mock_value(roi1.size_x, 400)
    set_mock_value(roi1.size_y, 300)
    set_mock_value(roi2.size_x, 200)
    set_mock_value(roi2.size_y, 100)
    set_mock_value(hdf1.file_path_exists, True)
    set_mock_value(hdf2.file_path_exists, True)
    # Trigger a single frame then describe and read
    await det.trigger()
    description = await det.describe()
    path_info = path_provider()
    uri1 = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/det-roi1.h5"
    uri2 = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/det-roi2.h5"
    assert description == {
        "det-roi1": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [1, 300, 400],
            "source": uri1,
        },
        "det-roi2": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [1, 100, 200],
            "source": uri2,
        },
    }
    assert det.hints == {"fields": ["det-roi1", "det-roi2"]}
    docs = [doc async for doc in det.collect_asset_docs()]
    sr = docs[0:4:2]
    sd = docs[1:5:2]
    assert sr == [
        (
            "stream_resource",
            {
                "data_key": "det-roi1",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (1, 300, 400),
                    "dataset": "/entry/data/data",
                },
                "uid": ANY,
                "uri": uri1,
            },
        ),
        (
            "stream_resource",
            {
                "data_key": "det-roi2",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (1, 100, 200),
                    "dataset": "/entry/data/data",
                },
                "uid": ANY,
                "uri": uri2,
            },
        ),
    ]
    assert sd == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 1},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": sr[0][1]["uid"],
                "uid": ANY,
            },
        ),
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 1},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": sr[1][1]["uid"],
                "uid": ANY,
            },
        ),
    ]


async def test_simdetector_with_stats_signal():
    stat = adcore.NDStatsIO("PREFIX:STAT:")
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector("PREFIX:", plugins={"stats": stat})
    # Plugins are not registered automatically; opt this one in
    det.set_readable_format(stat, Format.CHILD)
    set_mock_value(stat.total, 1.8)
    await det.stage()
    assert await det.driver.wait_for_plugins.get_value() is True
    await det.trigger()
    description = await det.describe()
    assert set(description) == STATS_SCALARS
    assert description["det-stats-total"] == {
        "dtype": "number",
        "dtype_numpy": "<f8",
        "shape": [],
        "source": "mock+ca://PREFIX:STAT:Total_RBV",
    }
    reading = await det.read()
    assert reading["det-stats-total"]["value"] == 1.8
    assert det.hints == {
        "fields": [
            "det-stats-min_value",
            "det-stats-max_value",
            "det-stats-mean_value",
            "det-stats-total",
        ]
    }


@pytest.mark.parametrize("wait_for_plugins", [True, False])
async def test_acquire_logic_writes_wait_for_plugins_on_stage(wait_for_plugins: bool):
    # Always written, never left at whatever the IOC booted with, so a scan
    # cannot depend on who touched the PV last
    driver = adcore.ADBaseIO("PREFIX:DET:")
    async with init_devices(mock=True):
        det = adcore.AreaDetector(
            driver,
            acquire_logic=adcore.ADAcquireLogic(
                driver, wait_for_plugins=wait_for_plugins
            ),
            name="det",
        )
    set_mock_value(det.driver.wait_for_plugins, not wait_for_plugins)
    set_mock_value(det.driver.array_counter, 5)
    await det.stage()
    assert await det.driver.wait_for_plugins.get_value() is wait_for_plugins
    assert await det.driver.array_counter.get_value() == 0


async def test_step_scan_keep_numimages(
    static_path_provider: StaticPathProvider,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPHYD_ASYNC_PRESERVE_DETECTOR_STATE", "YES")
    stat = adcore.NDStatsIO("PREFIX:STATS:")
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            plugins={"stats": stat},
        )
    # Plugins are not registered automatically, and the stats readables give one
    # value per event so cannot be used with 42 collections per event

    set_mock_value(det.driver.acquire_period, 0.1)
    set_mock_value(det.driver.acquire_time, 0.05)
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)
    await det.driver.num_images.set(42)
    assert await det.driver.num_images.get_value() == 42
    writer = det.get_plugin("hdf", adcore.NDFileHDF5IO)
    config = await det.read_configuration()
    assert set(config) == DRIVER_CONFIG
    assert config["det-driver-acquire_period"]["value"] == 0.1
    assert config["det-driver-acquire_time"]["value"] == 0.05
    await det.stage()
    with pytest.raises(TransitionError, match="describe needs a successful prepare"):
        await det.describe()
    # Need to tell it the path is valid
    set_mock_value(writer.file_path_exists, True)
    # When arm is pressed, then make a single frame
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 42)
    )
    # Trigger a single frame then describe, get hints and read
    await det.trigger()
    assert await det.driver.num_images.get_value() == 42
    path_info = static_path_provider()
    description = await det.describe()
    assert set(description) == {"det"}
    uri = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/{path_info.filename}.h5"
    assert description["det"] == {
        "dtype": "array",
        "dtype_numpy": "|i1",
        "external": "STREAM:",
        "shape": [42, 768, 1024],  # 42 came from num_images
        "source": uri,
    }
    assert det.hints == {"fields": ["det"]}
    assert await det.read() == {}
    sr, sd = [doc async for doc in det.collect_asset_docs()]
    assert sr == (
        "stream_resource",
        {
            "data_key": "det",
            "mimetype": "application/x-hdf5",
            "parameters": {
                "chunk_shape": (1, 768, 1024),
                "dataset": "/entry/data/data",
            },
            "uid": ANY,
            "uri": uri,
        },
    )

    assert sd == (
        "stream_datum",
        {
            "descriptor": "",
            "indices": {"start": 0, "stop": 1},
            "seq_nums": {"start": 0, "stop": 0},
            "stream_resource": sr[1]["uid"],
            "uid": ANY,
        },
    )

    # Check we can prepare and change the exposure. Changing the exposure changes
    # the frame period, which (per ADR 0025) determines the HDF chunk shape, so a
    # new StreamResource is opened rather than the old file being reused. Here the
    # chunk shape is unchanged because this writer leaves flush_period unset and so
    # reads the chunk size back from the IOC, but the period change still starts a
    # fresh file.
    # Starting a capture resets the IOC's NumCaptured, which start() waits for
    callback_on_mock_put(
        writer.capture, lambda v: set_mock_value(writer.num_captured, 0) if v else None
    )
    await det.prepare(
        TriggerInfo(collections_per_event=42, livetime=0.01, collection_timeout=0.1)
    )
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 42)
    )
    assert await det.driver.acquire_time.get_value() == 0.01
    await det.trigger()
    readings = await det.read()
    assert "det-stats-total" not in readings
    new_sr, new_sd = [doc async for doc in det.collect_asset_docs()]
    assert new_sr[0] == "stream_resource"
    assert new_sr[1]["uid"] != sr[1]["uid"]
    assert new_sr[1]["parameters"]["chunk_shape"] == (1, 768, 1024)
    assert new_sd == (
        "stream_datum",
        {
            "descriptor": "",
            "indices": {"start": 0, "stop": 1},
            "seq_nums": {"start": 0, "stop": 0},
            "stream_resource": new_sr[1]["uid"],
            "uid": ANY,
        },
    )

    # And if we trigger again without updating num_captured then we timeout
    with pytest.raises(
        TimeoutError, match="Timeout Error while waiting 0.1s to update"
    ):
        await det.trigger()


async def test_kinetix_step_scan_with_averaging_filter(
    static_path_provider: StaticPathProvider,
):
    async with init_devices(mock=True):
        from ophyd_async.epics import adkinetix

        det = adkinetix.KinetixDetector(
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            plugins={"proc": adcore.NDProcessIO("PREFIX:PROC:")},
        )

    proc = det.get_plugin("proc", adcore.NDProcessIO)
    writer = det.get_plugin("hdf", adcore.NDFileHDF5IO)
    set_mock_value(det.driver.acquire_period, 0.1)
    set_mock_value(det.driver.acquire_time, 0.05)
    set_mock_value(det.driver.array_size_x, 512)
    set_mock_value(det.driver.array_size_y, 512)
    set_mock_value(writer.file_path_exists, True)
    set_mock_value(proc.filter_type, adcore.NDProcessFilterType.AVERAGE)

    await det.stage()

    # When arm is pressed, produce frames
    callback_on_mock_put(
        det.driver.acquire, lambda v: set_mock_value(writer.num_captured, 2)
    )

    # Prepare with exposures_per_collection=5 and 2 collections to enable
    # the averaging filter
    await det.prepare(
        TriggerInfo(
            exposures_per_collection=5,
            collections_per_event=2,
            livetime=0.05,
        )
    )

    # Verify process plugin was configured for averaging
    assert await proc.num_filter.get_value() == 5
    assert await proc.enable_filter.get_value() is True
    assert await proc.filter_type.get_value() == adcore.NDProcessFilterType.AVERAGE
    assert await proc.auto_reset_filter.get_value() is True
    assert await proc.data_type_out.get_value() == adcore.ADBaseDataType.AUTOMATIC
    assert (
        await proc.filter_callbacks.get_value()
        == adcore.NDProcessFilterCallbacks.ARRAY_N_ONLY
    )

    # Verify num_images is set to collections * exposures_per_collection = 2 * 5 = 10
    assert await det.driver.num_images.get_value() == 10

    # Trigger and collect
    await det.trigger()
    path_info = static_path_provider()
    description = await det.describe()
    uri = f"file://localhost/{path_info.directory_path.as_posix().lstrip('/')}/{path_info.filename}.h5"
    assert description == {
        "det": {
            "dtype": "array",
            "dtype_numpy": "|i1",
            "external": "STREAM:",
            "shape": [2, 512, 512],
            "source": uri,
        },
    }
    assert det.hints == {"fields": ["det"]}
    await assert_reading(det, {})
    docs = [doc async for doc in det.collect_asset_docs()]
    sr = docs[:1]
    sd = docs[1:]
    assert sr == [
        (
            "stream_resource",
            {
                "data_key": "det",
                "mimetype": "application/x-hdf5",
                "parameters": {
                    "chunk_shape": (1, 512, 512),
                    "dataset": "/entry/data/data",
                },
                "uid": ANY,
                "uri": uri,
            },
        ),
    ]
    assert sd == [
        (
            "stream_datum",
            {
                "descriptor": "",
                "indices": {"start": 0, "stop": 1},
                "seq_nums": {"start": 0, "stop": 0},
                "stream_resource": sr[0][1]["uid"],
                "uid": ANY,
            },
        ),
    ]


# Ruling 1: a once-per-event readable is shadowed by a same-named higher tier at
# any collections_per_event, and read once per event when nothing shadows it


@pytest.mark.parametrize("cpe", [1, 2])
async def test_readable_with_no_data_logic_is_read_once_per_event(cpe: int):
    stat = adcore.NDStatsIO("PREFIX:STATS:")
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector("PREFIX:", plugins={"stats": stat}, name="det")
    det.set_readable_format(stat.total, Format.UNCACHED_SIGNAL)
    await det.stage()
    await det.prepare(TriggerInfo(number_of_events=1, collections_per_event=cpe))

    assert (await det.describe())["det-stats-total"]["shape"] == []


@pytest.mark.parametrize("on_at_stage", [True, False])
async def test_hdf_by_settings_follows_its_plugin_at_stage_for_the_whole_stage(
    tmp_path, on_at_stage: bool
):
    """Switching a writer's plugin mid-stage changes nothing until restaged."""
    path_provider = StaticPathProvider(
        lambda datakey_name=None: str(datakey_name), tmp_path
    )
    async with init_devices(mock=True):
        det = adsimdetector.SimDetector(
            "PREFIX:",
            *(
                adcore.ADWriterFactory.hdf(
                    path_provider,
                    writer_suffix=f"HDF{i}:",
                    writer_name=f"hdf{i}",
                    datakey_suffix=f"-roi{i}",
                    always_enable=False,
                )
                for i in (1, 2)
            ),
        )
    set_mock_value(det.driver.array_size_x, 1024)
    set_mock_value(det.driver.array_size_y, 768)
    hdf1, hdf2 = (det.get_plugin(f"hdf{i}", adcore.NDFileHDF5IO) for i in (1, 2))
    for hdf in (hdf1, hdf2):
        set_mock_value(hdf.file_path_exists, True)
    set_mock_value(hdf1.enable_callbacks, EnableDisable.ENABLE)
    frames = 0

    def acquire(value: bool) -> None:
        nonlocal frames
        if value:
            frames += 3
            for hdf in (hdf1, hdf2):
                set_mock_value(hdf.num_captured, frames)

    callback_on_mock_put(det.driver.acquire, acquire)
    served = {"det-roi1", "det-roi2"} if on_at_stage else {"det-roi1"}
    info = TriggerInfo(number_of_events=3)

    def enable_hdf2(enabled: bool) -> None:
        value = EnableDisable.ENABLE if enabled else EnableDisable.DISABLE
        set_mock_value(hdf2.enable_callbacks, value)

    enable_hdf2(on_at_stage)
    await det.stage()
    for flip in (False, True):
        if flip:
            enable_hdf2(not on_at_stage)
        await det.prepare(info)
        await det.kickoff()
        await det.complete()
        assert set(await det.describe_collect()) == served
        # Events since prepare()
        assert await det.get_index() == info.number_of_events
    await det.unstage()
