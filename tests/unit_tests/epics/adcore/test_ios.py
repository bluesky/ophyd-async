import pytest

from ophyd_async.core import init_devices
from ophyd_async.epics.adcore import (
    NDFileTIFFIO,
    NDPluginBaseIO,
    NDProcessIO,
    NDPvaIO,
    NDROIStatIO,
    NDROIStatNIO,
    NDStatsIO,
    NDTimeSeriesIO,
)


def test_roi_stats_channels_initialisation():
    num_channels = 5
    nd_roi_stats_io = NDROIStatIO("PREFIX:", num_channels)
    assert len(nd_roi_stats_io.channels) == num_channels
    for i in range(1, num_channels):
        assert isinstance(nd_roi_stats_io.channels[i], NDROIStatNIO)


@pytest.mark.parametrize(
    "prefix, image_pv, expected_source",
    [
        ("PREFIX:PVA:", None, "pva://PREFIX:PVA:Image"),
        # NTNDArrays are only served over pvAccess, so the protocol is replaced
        ("ca://PREFIX:PVA:", None, "pva://PREFIX:PVA:Image"),
        ("PREFIX:PVA:", "PREFIX:ARRAY", "pva://PREFIX:ARRAY"),
        ("PREFIX:PVA:", "ca://PREFIX:ARRAY", "pva://PREFIX:ARRAY"),
    ],
)
def test_pva_image_pv(prefix: str, image_pv: str | None, expected_source: str):
    plugin = NDPvaIO(prefix, image_pv=image_pv)
    assert plugin.image.source == expected_source


async def test_plugin_with_attached_plugin():
    async with init_devices(mock=True):
        stats = NDStatsIO(
            "PREFIX:Stats1:", plugins={"ts": NDTimeSeriesIO("PREFIX:Stats1:TS:")}
        )
    ts = stats.get_plugin("ts", NDTimeSeriesIO)
    assert ts.name == "stats-ts"
    assert ts.ts_acquire.source == "mock+ca://PREFIX:Stats1:TS:TSAcquire"
    assert stats.get_plugin("ts") is ts
    with pytest.raises(TypeError, match="Expected stats.ts to be a NDStatsIO"):
        stats.get_plugin("ts", NDStatsIO)
    with pytest.raises(AttributeError, match="stats has no plugin named 'roi'"):
        stats.get_plugin("roi")


@pytest.mark.parametrize("plugin_name", ["channels", "reset_all", "enable_callbacks"])
def test_attached_plugin_cannot_replace_a_child(plugin_name: str):
    with pytest.raises(ValueError, match=f"Cannot attach plugin '{plugin_name}'"):
        NDROIStatIO("PREFIX:", plugins={plugin_name: NDPluginBaseIO("PREFIX:P:")})


def test_process_tiff_suffix_is_deprecated():
    with pytest.deprecated_call(match="tiff_suffix is deprecated"):
        proc = NDProcessIO("PREFIX:Proc1:", tiff_suffix="TIFF:")
    assert proc.get_plugin("tiff", NDFileTIFFIO).file_path.source.startswith(
        "ca://PREFIX:Proc1:TIFF:FilePath"
    )
    assert NDProcessIO("PREFIX:Proc1:").tiff is None
    with pytest.raises(ValueError, match="either tiff_suffix or plugins"):
        with pytest.deprecated_call():
            NDProcessIO(
                "PREFIX:Proc1:",
                tiff_suffix="TIFF:",
                plugins={"tiff": NDFileTIFFIO("PREFIX:Proc1:TIFF:")},
            )
