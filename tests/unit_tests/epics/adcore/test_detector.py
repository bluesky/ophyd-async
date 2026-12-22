import pytest

from ophyd_async.core import (
    EnableDisable,
    StandardReadableFormat,
    StaticPathProvider,
    TriggerInfo,
    init_devices,
    set_mock_value,
)
from ophyd_async.epics import adcore


@pytest.mark.parametrize(
    "factory",
    [
        adcore.ADWriterFactory.hdf,
        adcore.ADWriterFactory.jpeg,
        adcore.ADWriterFactory.tiff,
    ],
)
@pytest.mark.parametrize("hinted", [True, False])
def test_writer_image_hints(static_path_provider: StaticPathProvider, factory, hinted):
    driver = adcore.ADBaseIO("PREFIX:DRV:")
    stats = adcore.NDStatsIO("PREFIX:STAT:")
    det = adcore.AreaDetector(
        driver,
        "PREFIX:",
        factory(static_path_provider, datakey_suffix="-image", hinted=hinted),
        plugins={"stats": stats},
        name="det",
    )
    # No hinted fields means no hints at all
    assert det.hints == ({"fields": ["det-image"]} if hinted else {})
    det.set_readable_format(stats.total, StandardReadableFormat.HINTED_SIGNAL)
    # Readable-format signals are hinted ahead of the data logics' fields
    assert det.hints == {
        "fields": ["det-stats-total"] + (["det-image"] if hinted else [])
    }


@pytest.mark.parametrize(
    "factory",
    [
        adcore.ADWriterFactory.hdf,
        adcore.ADWriterFactory.jpeg,
        adcore.ADWriterFactory.tiff,
    ],
)
def test_writer_image_hints_enabled_by_default(
    static_path_provider: StaticPathProvider, factory
):
    det = adcore.AreaDetector(
        adcore.ADBaseIO("PREFIX:DRV:"),
        "PREFIX:",
        factory(static_path_provider),
        name="det",
    )
    assert det.hints == {"fields": ["det"]}


# ---------------------------------------------------------------------------
# AreaDetector.__init__ guards
# ---------------------------------------------------------------------------


def test_area_detector_requires_prefix_when_factories_given(
    static_path_provider: StaticPathProvider,
):
    driver = adcore.ADBaseIO("PREFIX:DRV:")
    with pytest.raises(
        ValueError,
        match="^prefix is required when writer_factories are given$",
    ):
        adcore.AreaDetector(
            driver,
            None,
            adcore.ADWriterFactory.hdf(static_path_provider),
            name="det",
        )


def test_area_detector_rejects_duplicate_writer_names(
    static_path_provider: StaticPathProvider,
):
    driver = adcore.ADBaseIO("PREFIX:DRV:")

    with pytest.raises(
        ValueError,
        match=r"^Duplicate writer_name\(s\) in writer_factories: \['hdf'\]$",
    ):
        adcore.AreaDetector(
            driver,
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider, writer_name="hdf"),
            adcore.ADWriterFactory.hdf(static_path_provider, writer_name="hdf"),
            name="det",
        )


def test_plugin_named_like_a_factory_attribute_raises(
    static_path_provider: StaticPathProvider,
):
    driver = adcore.ADBaseIO("PREFIX:DRV:")

    with pytest.raises(ValueError, match=r"attribute 'stats'"):
        adcore.AreaDetector(
            driver,
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider, writer_name="stats"),
            plugins={"stats": adcore.NDStatsIO("PREFIX:STATS:")},
            name="det",
        )


def test_plugin_named_like_the_driver_raises():
    driver = adcore.ADBaseIO("PREFIX:DRV:")

    with pytest.raises(ValueError, match=r"attribute 'driver'"):
        adcore.AreaDetector(
            driver, plugins={"driver": adcore.NDStatsIO("PREFIX:S:")}, name="det"
        )


# ---------------------------------------------------------------------------
# AreaDetector.get_plugin guards
# ---------------------------------------------------------------------------


def test_get_plugin_missing_raises_attribute_error():
    driver = adcore.ADBaseIO("PREFIX:DRV:")
    det = adcore.AreaDetector(driver=driver, name="det")
    with pytest.raises(AttributeError, match="^det has no plugin named 'hdf'$"):
        det.get_plugin("hdf")


def test_get_plugin_wrong_type_raises_type_error():
    driver = adcore.ADBaseIO("PREFIX:DRV:")
    plugins = {"stats": adcore.NDStatsIO("PREFIX:STAT:")}
    det = adcore.AreaDetector(driver=driver, plugins=plugins, name="det")

    assert isinstance(det.get_plugin("stats", adcore.NDStatsIO), adcore.NDStatsIO)

    with pytest.raises(
        TypeError,
        match=r"^Expected det\.stats to be a NDPluginFileIO, got NDStatsIO$",
    ):
        det.get_plugin("stats", adcore.NDPluginFileIO)


@pytest.fixture
async def ad_with_stats_and_roi():
    async with init_devices(mock=True):
        stats = adcore.NDStatsIO("PREFIX:STAT:")
        roi = adcore.NDROIIO("PREFIX:ROI:")
        det = adcore.AreaDetector(
            adcore.ADBaseIO("PREFIX:DRV:"),
            plugins={
                "stats": stats,
                "roi": roi,
            },
            name="det",
        )
    return det, stats, roi


# ---------------------------------------------------------------------------
# get_ndarray_shape_and_dtype error paths
# ---------------------------------------------------------------------------


async def test_get_ndarray_shape_and_dtype_undefined_datatype(
    static_path_provider: StaticPathProvider,
):
    async with init_devices(mock=True):
        det = adcore.AreaDetector(
            adcore.ADBaseIO("PREFIX:DRV:"),
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            name="det",
        )
    set_mock_value(det.driver.data_type, adcore.ADBaseDataType.UNDEFINED)
    set_mock_value(det.get_plugin("hdf", adcore.NDFileHDF5IO).file_path_exists, True)
    await det.stage()
    with pytest.raises(
        ValueError,
        match=r"^mock\+ca://PREFIX:DRV:DataType_RBV is blank, this is not supported",
    ):
        await det.prepare(TriggerInfo())


async def test_get_ndarray_shape_and_dtype_unsupported_color_mode(
    static_path_provider: StaticPathProvider,
):
    async with init_devices(mock=True):
        det = adcore.AreaDetector(
            adcore.ADBaseIO("PREFIX:DRV:"),
            "PREFIX:",
            adcore.ADWriterFactory.hdf(static_path_provider),
            name="det",
        )
    set_mock_value(det.driver.color_mode, adcore.ADBaseColorMode.BAYER)
    set_mock_value(det.get_plugin("hdf", adcore.NDFileHDF5IO).file_path_exists, True)
    await det.stage()
    with pytest.raises(
        RuntimeError,
        match=r"^Unsupported ColorMode Bayer! Only Mono and RGB1 are supported\.",
    ):
        await det.prepare(TriggerInfo())


@pytest.mark.parametrize(
    "plugin_classes, expected_name, warning",
    [
        ({}, None, None),
        ({"stats": adcore.NDStatsIO}, None, None),
        ({"proc2": adcore.NDProcessIO, "proc": adcore.NDProcessIO}, "proc", None),
        (
            {
                "stats": adcore.NDStatsIO,
                "proc2": adcore.NDProcessWithTIFFIO,
                "proc3": adcore.NDProcessIO,
            },
            "proc2",
            "using plugins['proc2'] to filter exposures into collections. "
            "Call it 'proc' to silence this warning",
        ),
    ],
)
def test_find_proc_plugin(
    plugin_classes: dict[str, type[adcore.NDPluginBaseIO]],
    expected_name: str | None,
    warning: str | None,
    caplog: pytest.LogCaptureFixture,
):
    plugins = {name: cls(f"PREFIX:{name}:") for name, cls in plugin_classes.items()}
    proc = adcore.find_proc_plugin(plugins)
    assert proc is (plugins[expected_name] if expected_name else None)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == ([f"No plugin called 'proc', so {warning}"] if warning else [])


def test_find_proc_plugin_rejects_proc_that_is_not_a_process_plugin():
    with pytest.raises(TypeError, match="plugins\\['proc'\\] must be an NDProcessIO"):
        adcore.find_proc_plugin({"proc": adcore.NDStatsIO("PREFIX:STATS:")})


@pytest.mark.parametrize("cb_name", ["cb", "buffer"])
async def test_cont_acq_detector_gates_with_the_cb_plugin_from_plugins(
    cb_name: str, caplog: pytest.LogCaptureFixture
):
    cb = adcore.NDCircularBuffIO("PREFIX:BUF:")
    async with init_devices(mock=True):
        det = adcore.ContAcqDetector("PREFIX:", plugins={cb_name: cb})
    set_mock_value(cb.enable_callbacks, EnableDisable.DISABLE)
    await det.stage()
    assert await cb.enable_callbacks.get_value() == EnableDisable.ENABLE
    assert ("Call it 'cb'" in caplog.text) == (cb_name != "cb")


@pytest.mark.parametrize(
    "plugins, error, match",
    [
        (
            {"cb": adcore.NDStatsIO("PREFIX:STAT:")},
            TypeError,
            r"plugins\['cb'\] must be an NDCircularBuffIO, got NDStatsIO",
        ),
        (
            {"stats": adcore.NDStatsIO("PREFIX:STAT:")},
            ValueError,
            r"No NDCircularBuffIO in plugins",
        ),
        (None, ValueError, r"No NDCircularBuffIO in plugins"),
    ],
)
def test_cont_acq_detector_needs_a_cb_plugin(plugins, error, match):
    with pytest.raises(error, match=match):
        adcore.ContAcqDetector("PREFIX:", plugins=plugins)
