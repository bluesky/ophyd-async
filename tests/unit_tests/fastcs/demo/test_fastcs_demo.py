from collections import defaultdict
from unittest.mock import call

from bluesky import plans as bp
from bluesky.run_engine import RunEngine

from ophyd_async.core import get_mock, init_devices, set_mock_value
from ophyd_async.fastcs import demo
from ophyd_async.testing import assert_emitted


async def test_point_detector_counts_channels_filled_from_pvi(RE: RunEngine):
    async with init_devices(mock=True):
        pdet = demo.DemoPointDetector("MOCK:DET:")
    for i, channel in pdet.channel.items():
        set_mock_value(channel.value, 100 + i)
    docs = defaultdict(list)
    RE(bp.count([pdet]), lambda name, doc: docs[name].append(doc))
    assert_emitted(docs, start=1, descriptor=1, event=1, stop=1)
    assert docs["event"][0]["data"] == {
        "pdet-channel-1-value": 101,
        "pdet-channel-2-value": 102,
    }
    assert get_mock(pdet).mock_calls == [call.reset.execute(), call.start.execute()]
