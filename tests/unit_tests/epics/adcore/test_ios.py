import pytest

from ophyd_async.core import init_devices
from ophyd_async.epics.adcore import (
    NDFileTIFFIO,
    NDProcessIO,
    NDProcessWithTIFFIO,
    NDPvaIO,
    NDROIStatIO,
    NDROIStatNIO,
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


async def test_process_with_tiff():
    async with init_devices(mock=True):
        proc = NDProcessWithTIFFIO("PREFIX:Proc1:")
    assert isinstance(proc.tiff, NDFileTIFFIO)
    assert proc.tiff.name == "proc-tiff"
    assert proc.tiff.file_path.source == "mock+ca://PREFIX:Proc1:TIFF:FilePath_RBV"
    assert (
        proc.read_background_tiff_seq.source
        == "mock+ca://PREFIX:Proc1:ReadBackgroundTIFFSeq.PROC"
    )
    assert not hasattr(NDProcessIO("PREFIX:Proc1:"), "tiff")


def test_process_tiff_suffix_is_deprecated():
    with pytest.deprecated_call(match="use NDProcessWithTIFFIO instead"):
        proc = NDProcessIO("PREFIX:Proc1:", tiff_suffix="TIFF:")
    assert isinstance(proc.tiff, NDFileTIFFIO)
    assert proc.tiff.file_path.source == "ca://PREFIX:Proc1:TIFF:FilePath_RBV"
