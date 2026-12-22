from __future__ import annotations

from functools import cached_property

from ophyd_async.core import DetectorLogic, PathProvider, StandardDetector
from ophyd_async.fastcs.core import fastcs_connector

from ._acquire_logic import PandaAcquireLogic
from ._block import CommonPandaBlocks
from ._data_logic import PandaHDFDataLogic
from ._trigger_logic import PandaTriggerLogic

MINIMUM_PANDA_IOC = "0.11.4"


class HDFPanda(CommonPandaBlocks, StandardDetector):
    """PandA with common blocks for standard HDF writing."""

    def __init__(
        self,
        prefix: str,
        path_provider: PathProvider,
        name: str = "",
    ):
        error_hint = f"Is PandABlocks-ioc at least version {MINIMUM_PANDA_IOC}?"
        connector = fastcs_connector(prefix, error_hint=error_hint)
        self._path_provider = path_provider
        super().__init__(name=name, connector=connector)

    @cached_property
    def logic(self) -> DetectorLogic:
        return DetectorLogic(
            trigger=PandaTriggerLogic(self.pcap),
            acquire=PandaAcquireLogic(self.pcap),
            data=[PandaHDFDataLogic(self._path_provider, self.data)],
        )
