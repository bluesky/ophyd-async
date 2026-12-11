import pytest

from ophyd_async.epics.adcore import NDPvaIO, NDROIStatIO, NDROIStatNIO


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
