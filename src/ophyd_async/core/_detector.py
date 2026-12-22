"""Module which defines abstract classes to work with detectors."""

import asyncio
import os
import time
import warnings
from abc import ABC, abstractmethod
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property
from typing import Any, Generic, TypeVar, cast

from bluesky.protocols import (
    Collectable,
    HasHints,
    Hints,
    Reading,
    Stageable,
    StreamAsset,
    Triggerable,
    WritesStreamAssets,
)
from event_model import DataKey
from pydantic import Field, PositiveInt, model_validator

from ._data_providers import DataProvider, StreamableDataProvider
from ._flyable import KICKED_OFF, NOT_PREPARED, FlyableLogic, StandardFlyable
from ._readable import (
    StandardReadable,
    StandardReadableFormat,
    walk_readable_formats,
)
from ._settings import Settings
from ._signal import SignalDict, SignalR, SignalRW, observe_signals_value
from ._standard_base import TransitionError, _State
from ._status import WatchableAsyncStatus
from ._utils import (
    DEFAULT_TIMEOUT,
    ConfinedModel,
    WatcherUpdate,
    _gather_or_cancel_all,
    abstract_cached_property,
    error_if_none,
    gather_dict,
    get_unique,
    merge_dicts,
)


class DetectorTrigger(Enum):
    """Type of mechanism for triggering a detector to take exposures."""

    INTERNAL = "INTERNAL"
    """On arm generate internally timed exposures"""

    EXTERNAL_EDGE = "EXTERNAL_EDGE"
    """On every (normally rising) edge of an external input generate an internally
    timed exposure"""

    EXTERNAL_LEVEL = "EXTERNAL_LEVEL"
    """On a rising edge of an external input start an exposure, ending on the falling
    edge"""


class TriggerInfo(ConfinedModel):
    """Information required to setup `trigger` or `kickoff` on a `StandardDetector`."""

    trigger: DetectorTrigger = Field(default=DetectorTrigger.INTERNAL)
    """What sort of triggering should the detector be set for."""

    livetime: float = Field(default=0.0, ge=0.0)
    """For INTERNAL or EXTERNAL_EDGE triggering, how long should each exposure be.
    0 means whatever is currently set. For EXTERNAL_LEVEL the plan may set it to the
    shortest gate period it expects, used to size chunks and the default
    `collection_timeout`."""

    deadtime: float = Field(default=0.0, ge=0.0)
    """For INTERNAL triggering, how long should be left between each exposure.
    0 means use the minimum the detector supports. For EXTERNAL_LEVEL the plan may set
    it to the shortest gap between gates it expects, used to size chunks and the
    default `collection_timeout`."""

    exposures_per_collection: PositiveInt = Field(default=1)
    """An exposure corresponds to a single trigger sent to the detector.
    If many exposures are averaged together on the detector or in a processing
    chain to make a single collection that is exposed to bluesky as data then
    this number should be set to the number of exposures to be processed into a
    single collection."""

    collections_per_event: PositiveInt = Field(default=1)
    """A collection is exposed to bluesky as data, but different detectors can
    be set to have a different number of collections per event so that multiple
    collections from a faster detector can be zipped with a single collection
    from a slower detector. E.g. if number_of_events=10 and
    collections_per_event=5 then the detector will take 50 exposures, but
    publish 10 StreamDatum indices, and describe() will show a shape of (5, h,
    w) for each.
    """

    number_of_events: PositiveInt = Field(default=1)
    """Number of bluesky events that will be emitted."""

    exposure_timeout: float = Field(
        default_factory=lambda d: d["livetime"] + d["deadtime"] + DEFAULT_TIMEOUT,
        gt=0,
        # Left out of dumps, so a dumped TriggerInfo loads without the warning
        exclude=True,
    )
    """What is the maximum timeout on waiting for an exposure

    ```{version-deprecated} 0.24
    This has no effect, use `collection_timeout` instead.
    ```
    """

    collection_timeout: float | None = Field(default=None, gt=0)
    """The longest wait for progress before giving up: the most time allowed
    between one collection being written and the next, not a total for the
    scan. `None` means one collection period plus `DEFAULT_TIMEOUT`, worked out
    at `prepare()`, when the period may be read back from the hardware."""

    flush_period: float = Field(default=0.0, ge=0.0)
    """How many seconds the plan is willing to wait for collected data to become
    readable, so a writer sizes its chunks from it.

    This is a target, not a guarantee: a writer flushes more often if a chunk sized
    from it would be too large, and less often if triggers come slower than planned.
    A provider only publishes collections that can already be read. 0 means each
    collection is readable as soon as it is written. See ADR 0027."""

    # Back compat - delete before 1.0
    @model_validator(mode="before")
    @classmethod
    def _warn_exposure_timeout(cls, data: Any) -> Any:
        if isinstance(data, dict) and "exposure_timeout" in data:
            warnings.warn(
                DeprecationWarning(
                    "TriggerInfo.exposure_timeout has no effect, use "
                    "collection_timeout instead"
                ),
                # Out of the validator and `BaseModel.__init__` to the caller
                stacklevel=3,
            )
        return data

    @cached_property
    def number_of_collections(self) -> int:
        return self.number_of_events * self.collections_per_event

    @cached_property
    def number_of_exposures(self) -> int:
        return self.number_of_collections * self.exposures_per_collection


class DetectorTriggerLogic:
    """Logic for configuring detector triggering modes.

    This class defines the interface for detector trigger configuration, handling
    both internal and external triggering modes. Implementations should provide
    detector-specific logic for preparing the detector to operate in different
    trigger modes and manage exposure parameters.

    The class manages:
    - Deadtime calculations based on detector configuration
    - Preparation for internal (self-triggered) exposures
    - Preparation for external edge-triggered exposures
    - Preparation for external level-triggered exposures
    - Multi-exposure collection batching

    Subclasses must implement the appropriate `prepare_*` method for any trigger
    mode the detector supports, and `get_deadtime` if it supports external
    triggering.
    """

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "config_sigs" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} defines config_sigs, which DetectorTriggerLogic no "
                "longer calls: register those signals as CONFIG_SIGNAL instead"
            )

    def get_deadtime(self, config_values: SignalDict) -> float:
        """Return the deadtime in seconds for the detector.

        :param config_values:
            The value of every `Signal` the detector reports as configuration,
            i.e. everything registered with
            [](#StandardReadableFormat.CONFIG_SIGNAL), including those declared
            on children registered as [](#StandardReadableFormat.CHILD). A
            logic that needs a signal must declare it as configuration.
        """
        raise NotImplementedError(self)

    async def prepare_internal(self, num: int, livetime: float, deadtime: float):
        """Prepare the detector to take internally triggered exposures.

        :param num: the number of exposures to take
        :param livetime: how long the exposure should be, 0 means what is currently set
        :param deadtime: how long between exposures, 0 means the shortest possible
        """
        raise NotImplementedError(self)

    async def prepare_edge(self, num: int, livetime: float):
        """Prepare the detector to take external edge triggered exposures.

        :param num: the number of exposures to take
        :param livetime: how long the exposure should be, 0 means what is currently set
        """
        raise NotImplementedError(self)

    async def prepare_level(self, num: int):
        """Prepare the detector to take external level triggered exposures.

        :param num: the number of exposures to take
        """
        raise NotImplementedError(self)

    async def prepare_exposures_per_collection(self, exposures_per_collection: int):
        """Prepare processing of multiple exposures into a single collection.

        :param exposures_per_collection:
            number of exposures to process into each collection
        """
        raise NotImplementedError(self)

    async def default_trigger_info(self) -> TriggerInfo:
        """Fallback for the default TriggerInfo in plans without prepare."""
        raise NotImplementedError(self)


def _trigger_logic_supported(method) -> bool:
    # If the function that is bound in a subclass is the same as the function
    # attached to DetectorTriggerLogic, then the subclass has not overridden it,
    # so this method is not supported by the subclass.
    return method.__func__ is not getattr(DetectorTriggerLogic, method.__name__)


def _get_supported_triggers(
    trigger_logic: DetectorTriggerLogic | None,
) -> set[DetectorTrigger]:
    supported_triggers = set()
    if trigger_logic is None or _trigger_logic_supported(
        trigger_logic.prepare_internal
    ):
        supported_triggers.add(DetectorTrigger.INTERNAL)
    if trigger_logic is not None:
        if _trigger_logic_supported(trigger_logic.prepare_edge):
            supported_triggers.add(DetectorTrigger.EXTERNAL_EDGE)
        if _trigger_logic_supported(trigger_logic.prepare_level):
            supported_triggers.add(DetectorTrigger.EXTERNAL_LEVEL)
    return supported_triggers


class DetectorAcquireLogic(ABC):
    """Base class for detector acquisition lifecycle hooks.

    Subclasses implement these hooks, called at defined points in the
    [](#StandardDetector) lifecycle:

    - `ensure_ready` — called from `stage()` to put the detector into a known
      idle state before a scan begins. Defaults to `ensure_stopped`.
    - `acquire`: an async generator for one acquisition: start the detector
      acquiring, yield once it is armed, then wait for it to return to idle.
    - `ensure_stopped` — called from `unstage()` to stop the detector and
      perform any end-of-scan cleanup.
    """

    async def ensure_ready(self):
        """Ensure the detector is idle before a scan.

        Called from `stage()`. Defaults to `ensure_stopped`; override it when
        stage needs a different action, such as arming once for many
        kickoff/complete cycles.
        """
        await self.ensure_stopped()

    @abstractmethod
    def acquire(self) -> AsyncGenerator[None, None]:
        """Start acquiring, yield once armed, then wait until idle.

        Write it as an async generator that yields once. It is entered in
        `prepare()` for external triggering, and in `kickoff()` or `trigger()`
        for internal triggering, then run to the end once the data is written.
        Acquisition must stop by itself once the data is written: a free-running
        detector is not supported.
        If the scan is cancelled it is closed at its `yield`, so own whatever it
        starts: hold a status with `async with`, or cancel a task in `finally`.
        For example:

        ```python
        async def acquire(self):
            async with self.driver.acquire.set(True) as status:
                await wait_for_value(self.driver.armed, True, timeout=10)
                yield  # armed
                await status
        ```
        """

    @abstractmethod
    async def ensure_stopped(self):
        """Stop the detector and perform end-of-scan cleanup.

        Called from `unstage()`.
        """


#: The provider a data logic returns from `start_provider`
DataProviderT = TypeVar("DataProviderT", bound=DataProvider)


class DetectorDataLogic(ABC, Generic[DataProviderT]):
    """Base class for detector data logic: do not inherit from it directly.

    Inherit from [](#UnboundedDataLogic).

    At the first `prepare()` after `stage()` the detector starts every data
    logic. The logics that return a provider serve the stage. At each later
    `prepare()` they are started again only if their provider cannot carry over
    (see [](#UnboundedDataLogic)).
    The provider describes and publishes what is being written.

    A source that produces a single value per event, like a plugin scalar, needs
    no data logic at all: register its signal with
    [](#StandardReadable.set_readable_format) instead.
    """

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "stop" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} defines stop, which DetectorDataLogic no longer "
                "calls: stop -> ensure_stopped"
            )

    async def ensure_ready(self) -> None:
        """Ensure the data logic is idle before a scan.

        Called from `stage()`. Defaults to `ensure_stopped`.
        """
        await self.ensure_stopped()

    def get_hinted_fields(self, name: str) -> Sequence[str]:
        """Return the datakeys to hint, of those this logic may produce.

        The detector hints only those its providers actually make.

        :param name: the detector name, which prefixes every datakey
        """
        return []

    async def ensure_stopped(self) -> None:
        """Stop taking data."""
        return None


class UnboundedDataLogic(DetectorDataLogic[DataProviderT]):
    """A data logic whose source takes data for as long as it is told to.

    For a file writer, or anything else that does not need to know how many
    collections to take. Its provider carries over to the next `prepare()` of
    the same stage if that is for the same collections per event, collection period
    and flush period, and every unbounded provider has written the same whole
    number of events, so it may already have written collections when a scan
    starts.
    """

    @abstractmethod
    async def start_provider(
        self,
        name: str,
        collections_per_event: int,
        collection_period: float,
        flush_period: float,
    ) -> DataProviderT | None:
        """Start writing and return a new provider describing what is written.

        Return a [](#StreamableDataProvider) made for `collections_per_event`
        to publish stream assets. Return `None`, without writing, to sit out the
        scans of this stage, for instance a plugin that is switched off: this is
        not an error and is not warned about.

        :param name: the detector name, which prefixes every datakey
        :param collections_per_event: how many collections make up one event
        :param collection_period: seconds per collection,
            `exposures_per_collection * (livetime + deadtime)`, for sizing
            chunks (0 means unknown, which sizes a chunk at 1 frame)
        :param flush_period: seconds the data may stay unreadable, a target for
            sizing chunks and flushing
        """
        raise NotImplementedError(self)


@dataclass
class DetectorCtx:
    """What `prepare()` set up, held until the next `stage()`."""

    # Given by prepare() when it makes the context

    #: The detector name, which prefixes every datakey
    name: str
    #: How the detector is triggered
    trigger: DetectorTrigger
    #: The events the plan asked for
    number_of_events: int
    #: The collections in each event
    collections_per_event: int
    #: The plan's target for how long data may stay unreadable
    flush_period: float
    #: Seconds per collection: `exposures_per_collection` times the livetime
    #: plus deadtime, or what the hardware has set when the livetime is 0 and
    #: its state is preserved
    collection_period: float
    #: The longest wait for progress before giving up: the plan's
    #: `collection_timeout` if it set one, otherwise `collection_period` plus
    #: `DEFAULT_TIMEOUT`
    collection_timeout: float

    # Filled in by prepare() when it starts the data providers

    #: The unbounded data logics of this stage: those that returned a provider
    #: when last started
    unbounded_logics: tuple[UnboundedDataLogic[Any], ...] = ()
    #: The providers `unbounded_logics` started, one per logic. Carried over from
    #: the previous prepare if made for the same collections per event,
    #: collection period and flush period, and all have written the same whole
    #: number of events
    unbounded_providers: tuple[DataProvider, ...] = ()
    #: The datakeys of every provider, the same at every prepare of the stage
    datakeys: dict[str, DataKey] = field(default_factory=dict)
    #: The collections every unbounded data logic had written at the end of
    #: prepare()
    unbounded_start_collections: int = 0

    # Kept up to date as the detector triggers, starting empty

    #: How many trigger()s this prepare has served
    triggers: int = 0
    #: The acquire logic's `acquire()`, run to its yield by prepare() for
    #: external triggering
    external_acquire_gen: AsyncGenerator[None, None] | None = None


async def _datakeys(
    logics: Sequence[DetectorDataLogic[Any]], providers: Sequence[DataProvider]
) -> dict[str, DataKey]:
    """The datakeys `providers` make, raising on one made by more than one.

    :param logics: the data logic that started each of `providers`, to name them
    """
    made = await asyncio.gather(*(p.make_datakeys() for p in providers))
    makers: dict[str, list[str]] = {}
    for logic, datakeys in zip(logics, made, strict=True):
        for key in datakeys:
            makers.setdefault(key, []).append(type(logic).__name__)
    if clashes := {key: names for key, names in makers.items() if len(names) > 1}:
        raise RuntimeError(
            f"More than one data logic makes the same datakey: {clashes}. "
            "Each datakey must come from one data logic, so enable only one of "
            "them, or give them different datakeys"
        )
    return merge_dicts(made)


async def _stop_logics(logics: Sequence[DetectorDataLogic[Any]]) -> None:
    """Stop every logic in `logics`."""
    await _gather_or_cancel_all([dl.ensure_stopped() for dl in logics])


async def _start_unbounded(
    ctx: DetectorCtx, logics: Sequence[UnboundedDataLogic[Any]]
) -> None:
    """Start `logics`, keeping those that return a provider in `ctx`."""
    providers = await _gather_or_cancel_all(
        [
            dl.start_provider(
                ctx.name,
                ctx.collections_per_event,
                ctx.collection_period,
                ctx.flush_period,
            )
            for dl in logics
        ]
    )
    ctx.unbounded_logics, ctx.unbounded_providers = _only_started(logics, providers)


DataLogicT = TypeVar("DataLogicT", bound=DetectorDataLogic[Any])


def _only_started(
    logics: Sequence[DataLogicT], providers: Sequence[DataProvider | None]
) -> tuple[tuple[DataLogicT, ...], tuple[DataProvider, ...]]:
    """The logics that returned a provider, and those providers."""
    started_logics: list[DataLogicT] = []
    started_providers: list[DataProvider] = []
    for logic, provider in zip(logics, providers, strict=True):
        if provider:
            started_logics.append(logic)
            started_providers.append(provider)
    return tuple(started_logics), tuple(started_providers)


async def _unbounded_written(ctx: DetectorCtx) -> list[int]:
    """The collections each unbounded provider has written."""
    return await asyncio.gather(
        *(p.collections_written_signal.get_value() for p in ctx.unbounded_providers)
    )


async def _can_reuse_unbounded(previous_ctx: DetectorCtx, ctx: DetectorCtx) -> bool:
    """Whether the unbounded providers of `previous_ctx` can serve `ctx`.

    They can if made for the same name, collections per event, collection period
    and flush period, and they have all written the same whole number of events.
    """
    cpe = ctx.collections_per_event
    same_settings = (
        previous_ctx.name == ctx.name
        and previous_ctx.collections_per_event == cpe
        and previous_ctx.collection_period == ctx.collection_period
        and previous_ctx.flush_period == ctx.flush_period
    )
    if not same_settings:
        return False
    written = await _unbounded_written(previous_ctx)
    return len(set(written)) <= 1 and all(n % cpe == 0 for n in written)


def _collections_offset(ctx: DetectorCtx) -> dict[SignalR[int], int]:
    """The offset from each provider's `collections_written_signal` to the scan count.

    Added to `collections_written_signal` it gives the collections since `prepare()`,
    as a provider counts from before `prepare()`.
    """
    return {
        p.collections_written_signal: -ctx.unbounded_start_collections
        for p in ctx.unbounded_providers
    }


async def _no_acquisition() -> AsyncGenerator[None, None]:
    """The acquisition of a detector with no acquire logic."""
    yield


def _preserve_detector_state() -> bool:
    # Opt-in: set OPHYD_ASYNC_PRESERVE_DETECTOR_STATE=YES to have the detector
    # read back current hardware state via default_trigger_info(). See ADR 0013.
    # TODO: flip default to YES and remove this guard in a future PR once
    # downstream code has had time to implement default_trigger_info().
    return os.environ.get("OPHYD_ASYNC_PRESERVE_DETECTOR_STATE", "NO").upper() == "YES"


class DetectorLogic(FlyableLogic[TriggerInfo, DetectorCtx]):
    """Drive a detector through its trigger, acquire and data logics.

    The logics are configuration and never change; what a scan sets up is held
    in the context.

    :param trigger: sets up exposures; without one only internal triggering
        with the hardware's current timing is supported
    :param acquire: starts and stops acquisition
    :param data: the data logics, each publishing one part of the data
    """

    def __init__(
        self,
        *,
        trigger: DetectorTriggerLogic | None = None,
        acquire: DetectorAcquireLogic | None = None,
        data: Sequence[UnboundedDataLogic[Any]] = (),
    ) -> None:
        self._trigger = trigger
        self._acquire = acquire
        self._unbounded = tuple(data)
        #: The trigger types the trigger logic implements.
        self.supported_triggers = _get_supported_triggers(trigger)
        #: Whether the trigger logic can calculate a deadtime.
        self.supports_deadtime = trigger is not None and _trigger_logic_supported(
            trigger.get_deadtime
        )

    def with_device(self, name: str = "") -> "StandardDetector":
        """Wrap this logic in an ephemeral `StandardDetector` for use in a plan."""
        return _LogicDetector(self, name=name)

    def get_deadtime(self, config_values: SignalDict) -> float:
        """Return the deadtime the trigger logic calculates from `config_values`."""
        trigger = error_if_none(self._trigger, "No trigger logic")
        return trigger.get_deadtime(config_values)

    async def default_trigger_info(self) -> TriggerInfo:
        """The TriggerInfo to prepare with when a plan calls trigger() directly.

        The trigger logic's `default_trigger_info()` if
        [](#OPHYD_ASYNC_PRESERVE_DETECTOR_STATE) is `YES`, otherwise a bare
        [`TriggerInfo()`](#TriggerInfo).
        """
        info = TriggerInfo()
        if _preserve_detector_state() and self._trigger is not None:
            if not _trigger_logic_supported(self._trigger.default_trigger_info):
                raise RuntimeError(
                    "OPHYD_ASYNC_PRESERVE_DETECTOR_STATE=YES is set but the "
                    "trigger logic has no default_trigger_info(): implement it on "
                    f"{type(self._trigger).__name__} or unset the environment "
                    "variable"
                )
            info = await self._trigger.default_trigger_info()
        return info

    async def ensure_ready(self) -> None:
        """Make every data logic and the detector ready, in parallel."""
        await _gather_or_cancel_all(
            [
                *(dl.ensure_ready() for dl in self._unbounded),
                *([self._acquire.ensure_ready()] if self._acquire else []),
            ]
        )

    async def prepare_to_fly(
        self, name: str, value: TriggerInfo, previous_ctx: DetectorCtx | None
    ) -> AsyncGenerator[DetectorCtx | WatcherUpdate, None]:
        """Set the trigger logic up, yield the context, then start the data.

        The context holds the parts of `value` the detector uses, the collection
        period, which is read back from the trigger logic when `value` leaves the
        livetime at 0, and the collection timeout worked out from it. An
        externally triggered detector is armed last, after the data logics are
        started so their writers are ready.
        """
        await self._prepare_trigger_logic(value)
        # After preparing the trigger logic, as the hardware then holds the
        # values read back
        collection_period = await self._resolve_collection_period(value)
        collection_timeout = (
            value.collection_timeout or collection_period + DEFAULT_TIMEOUT
        )
        ctx = DetectorCtx(
            name=name,
            trigger=value.trigger,
            number_of_events=value.number_of_events,
            collections_per_event=value.collections_per_event,
            flush_period=value.flush_period,
            collection_period=collection_period,
            collection_timeout=collection_timeout,
        )
        yield ctx
        await self._start_providers(ctx, previous_ctx)
        if value.trigger is not DetectorTrigger.INTERNAL:
            ctx.external_acquire_gen = await self._arm()

    async def _prepare_trigger_logic(self, value: TriggerInfo) -> None:
        """Set the trigger logic up for `value`, raising if it cannot do it."""
        if value.trigger not in self.supported_triggers:
            supported = ", ".join(sorted(t.name for t in self.supported_triggers))
            raise ValueError(
                f"Trigger type {value.trigger} not supported, supported types are: "
                f"[{supported}]"
            )
        if not self._trigger:
            if value.livetime or value.deadtime or value.exposures_per_collection != 1:
                raise ValueError(
                    "No trigger logic, so cannot set livetime or deadtime "
                    "or exposures_per_collection"
                )
            return
        if _trigger_logic_supported(self._trigger.prepare_exposures_per_collection):
            # Set up even for 1, to clear a previous setting
            await self._trigger.prepare_exposures_per_collection(
                value.exposures_per_collection
            )
        elif value.exposures_per_collection != 1:
            raise ValueError(
                "Multiple exposures per collection not supported: the trigger "
                "logic must implement prepare_exposures_per_collection()"
            )
        match value.trigger:
            case DetectorTrigger.INTERNAL:
                await self._trigger.prepare_internal(
                    num=value.number_of_exposures,
                    livetime=value.livetime,
                    deadtime=value.deadtime,
                )
            case DetectorTrigger.EXTERNAL_EDGE:
                await self._trigger.prepare_edge(
                    num=value.number_of_exposures, livetime=value.livetime
                )
            case DetectorTrigger.EXTERNAL_LEVEL:
                await self._trigger.prepare_level(num=value.number_of_exposures)

    async def _resolve_collection_period(self, value: TriggerInfo) -> float:
        # A livetime of 0 means "use whatever the detector currently has set",
        # which a data logic sizing chunks or a buffer by the period needs to
        # know. Reading it back is reading hardware state, so is opt-in.
        period = value.livetime + value.deadtime
        if (
            value.livetime == 0.0
            and _preserve_detector_state()
            and self._trigger is not None
            and _trigger_logic_supported(self._trigger.default_trigger_info)
        ):
            current = await self._trigger.default_trigger_info()
            if current.livetime or current.deadtime:
                period = current.livetime + current.deadtime
        return value.exposures_per_collection * period

    async def _start_providers(
        self, ctx: DetectorCtx, previous_ctx: DetectorCtx | None
    ) -> None:
        """Start the data providers for this scan.

        At the first `prepare()` of a stage every data logic is started, and the
        logics that return a provider serve the rest of the stage. At a later
        `prepare()` the providers of `previous_ctx` carry over if they were made
        for the same name, collections per event, collection period and flush
        period, and have all written the same whole number of events, and are
        restarted otherwise. Every provider then starts new stream resources at
        `ctx.unbounded_start_collections`, so each run has its own.

        :raises RuntimeError: at a later `prepare()`, if the logics now make
            different datakeys from `previous_ctx`.
        """
        if previous_ctx is None:
            # Fresh stage: start every logic
            await _start_unbounded(ctx, self._unbounded)
        elif await _can_reuse_unbounded(previous_ctx, ctx):
            # Reuse the providers
            ctx.unbounded_logics = previous_ctx.unbounded_logics
            ctx.unbounded_providers = previous_ctx.unbounded_providers
        else:
            # Restart every logic that served the first prepare
            await _stop_logics(previous_ctx.unbounded_logics)
            await _start_unbounded(ctx, previous_ctx.unbounded_logics)
        ctx.datakeys = await _datakeys(ctx.unbounded_logics, ctx.unbounded_providers)
        if previous_ctx is not None:
            before = previous_ctx.datakeys
            if missing_or_extra := sorted(set(before) ^ ctx.datakeys.keys()):
                raise RuntimeError(
                    f"The data logics made {sorted(ctx.datakeys)} at this prepare(), "
                    f"but {sorted(before)} before it, which differ in "
                    f"{missing_or_extra}: a data logic that serves a stage must make "
                    "the same datakeys for all of it, so unstage() and stage() to "
                    "change what it makes"
                )
        # Every unbounded data logic has written the same: they all started
        # together, after stage() stopped them all, or carried over having done so
        written = await _unbounded_written(ctx)
        counts = {
            f"{type(dl).__name__}[{i}]": n
            for i, (dl, n) in enumerate(zip(ctx.unbounded_logics, written, strict=True))
        }
        ctx.unbounded_start_collections = (
            get_unique(counts, "numbers of collections written") if counts else 0
        )
        for provider in ctx.unbounded_providers:
            provider.start_new_resources(ctx.unbounded_start_collections)

    async def fly(
        self, ctx: DetectorCtx
    ) -> AsyncGenerator[KICKED_OFF | WatcherUpdate, None]:
        """Start the fly scan, then report events written until it finishes."""
        async with self._acquiring(ctx):
            yield KICKED_OFF
            async for update in self._wait_for(
                ctx, 0, ctx.number_of_events, divisor=ctx.collections_per_event
            ):
                yield update

    async def step(self, ctx: DetectorCtx) -> AsyncGenerator[WatcherUpdate, None]:
        """Take one step point's exposures and wait for them to be written."""
        if ctx.number_of_events != 1:
            raise ValueError(
                "trigger() is not supported for multiple events, the detector was "
                f"prepared with number_of_events={ctx.number_of_events}: prepare "
                "with number_of_events=1 for a step scan"
            )
        if ctx.triggers and ctx.trigger is not DetectorTrigger.INTERNAL:
            raise RuntimeError(
                "An externally triggered detector must be prepared again before "
                "each trigger()"
            )
        ctx.triggers += 1
        async with self._acquiring(ctx):
            async for update in self._wait_for(
                ctx, ctx.triggers - 1, ctx.triggers, divisor=1
            ):
                yield update

    @asynccontextmanager
    async def _acquiring(self, ctx: DetectorCtx) -> AsyncGenerator[None, None]:
        """Take the acquisition while the data is waited for.

        Takes the one armed by `prepare()` for external triggering, else arms
        one now. Runs it to the end after a clean exit, and closes it otherwise.
        """
        acquisition = ctx.external_acquire_gen or await self._arm()
        # Taken once: a later step point arms afresh
        ctx.external_acquire_gen = None
        async with aclosing(acquisition):
            yield
            async for _ in acquisition:
                raise RuntimeError(
                    f"{type(self._acquire).__name__}.acquire() must yield only once"
                )

    async def _arm(self) -> AsyncGenerator[None, None]:
        """Run the acquire logic's `acquire()` to its yield, when it is armed."""
        acquisition = self._acquire.acquire() if self._acquire else _no_acquisition()
        try:
            await anext(acquisition)
        except StopAsyncIteration:
            raise RuntimeError(
                f"{type(self._acquire).__name__}.acquire() finished without yielding "
                "once armed"
            ) from None
        return acquisition

    async def _wait_for(
        self, ctx: DetectorCtx, start: int, end: int, divisor: int
    ) -> AsyncIterator[WatcherUpdate[int]]:
        """Wait until every serving data logic has written up to event `end`.

        Yields the collections written since event `start`, divided by
        `divisor`. Events are counted since `prepare()`.
        """
        offsets = _collections_offset(ctx)
        # A detector with no data logic has nothing to wait for
        if not offsets:
            return
        cpe = ctx.collections_per_event
        target = (end - start) * cpe
        # Until each signal reports, count it as at `start`
        collections = dict.fromkeys(offsets, start * cpe)
        start_time = time.monotonic()
        async for signal, value in observe_signals_value(
            *offsets, timeout=ctx.collection_timeout
        ):
            collections[signal] = value + offsets[signal]
            done = min(collections.values()) - start * cpe
            yield WatcherUpdate(
                name=ctx.name,
                current=done // divisor,
                initial=0,
                target=target // divisor,
                unit="",
                precision=0,
                time_elapsed=time.monotonic() - start_time,
            )
            if done >= target:
                break

    async def ensure_stopped(self) -> None:
        """Stop every data logic and the detector."""
        await _gather_or_cancel_all(
            [
                *(dl.ensure_stopped() for dl in self._unbounded),
                *([self._acquire.ensure_stopped()] if self._acquire else []),
            ]
        )

    def get_hinted_fields(self, name: str, ctx: DetectorCtx | None = None) -> list[str]:
        """The hinted fields of the data logics, each once.

        :param name: the detector name, which prefixes every datakey, used if
            `ctx` is `None`
        :param ctx: the prepared context, whose serving logics are asked for
            `ctx.name` and whose datakeys filter their fields; every data logic
            is asked if `None`
        """
        if ctx is None:
            return [
                field for dl in self._unbounded for field in dl.get_hinted_fields(name)
            ]
        return [
            field
            for dl in ctx.unbounded_logics
            for field in dl.get_hinted_fields(ctx.name)
            if field in ctx.datakeys
        ]

    async def get_written_index(self, ctx: DetectorCtx) -> int:
        """The events every serving data logic has written since `prepare()`."""
        offsets = _collections_offset(ctx)
        written = await gather_dict({s: s.get_value() for s in offsets})
        collections = min((written[s] + o for s, o in offsets.items()), default=0)
        return collections // ctx.collections_per_event

    async def asset_docs(
        self, ctx: DetectorCtx, index: int | None
    ) -> AsyncIterator[StreamAsset]:
        """The stream assets of each streamable provider up to event `index`.

        `None` collects a step scan to the end of its point, and a fly scan up to
        `get_written_index`.
        """
        if index is None:
            index = ctx.triggers or await self.get_written_index(ctx)
        for p in ctx.unbounded_providers:
            if isinstance(p, StreamableDataProvider):
                async for doc in p.make_stream_docs(index):
                    yield doc


class StandardDetector(
    StandardReadable,
    StandardFlyable[TriggerInfo, DetectorCtx],
    Stageable,
    Triggerable,
    Collectable,
    WritesStreamAssets,
    HasHints,
):
    """Detector base class for step and fly scanning detectors.

    Aggregates trigger, acquire and data logic together in a
    [](#DetectorLogic), which a subclass builds in `logic`:

    ```python
    class MyDetector(StandardDetector):
        def __init__(self, prefix: str, name: str = "") -> None:
            self.driver = MyDriverIO(prefix)
            super().__init__(name=name)

        @cached_property
        def logic(self) -> DetectorLogic:
            return DetectorLogic(
                trigger=MyTriggerLogic(self.driver),
                acquire=MyAcquireLogic(self.driver),
            )
    ```

    For an ad-hoc detector, [](#DetectorLogic.with_device) does the same thing
    without a subclass.

    Signals read during a step scan are registered with
    [](#StandardReadable.set_readable_format), exactly as on any other
    `StandardReadable`; data produced by a `DetectorDataLogic` is added on top
    of those in `read()` and `describe()`, replacing a registered signal of the
    same name, shape and dtype.

    Every verb but `stage()`, `read_configuration()` and
    `describe_configuration()` is for after `stage()`. A step scan triggers and
    reads, and `trigger()` prepares implicitly if needed; a fly scan prepares,
    kicks off, completes and collects. `read()`, `describe()`, the collect verbs
    and `get_index()` raise until a `prepare()` has succeeded. An
    externally triggered detector is prepared again before each `trigger()`.
    After any verb raises, `unstage()` and `stage()` it before using it again.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # What the data logics produce, gathered alongside the registered
        # children, so the verb methods themselves need no overriding
        self._read_funcs += (self.__on_read,)
        self._describe_funcs += (self.__on_describe,)
        self._hints_funcs += (self.__on_hints,)
        self._suppressed_datakeys_funcs += (self.__on_suppressed_datakeys,)
        self._unstage_funcs += (self.__on_unstage,)

    def _state_starts(self) -> Mapping[_State, set[_State]]:
        starts = super()._state_starts()
        return {
            **starts,
            _State.TRIGGERING: {_State.PREPARED, _State.TRIGGERED},
            _State.PREPARING: starts[_State.PREPARING] | {_State.TRIGGERED},
        }

    @abstract_cached_property
    @abstractmethod
    def logic(self) -> DetectorLogic:
        """The logic that drives this detector."""
        raise NotImplementedError

    async def __on_unstage(self) -> None:
        # Close an acquisition prepare() armed and nothing took. This does not
        # stop the detector, the acquire logic's ensure_stopped() does that: it
        # only ends the generator's tasks now, rather than when it is garbage
        # collected, which asyncio warns about
        if self._ctx is not NOT_PREPARED and self._ctx.external_acquire_gen:
            await self._ctx.external_acquire_gen.aclose()

    def __on_suppressed_datakeys(self) -> Mapping[str, DataKey]:
        """The datakeys of the serving providers, which replace registered signals."""
        if self._ctx is NOT_PREPARED:
            return {}
        return self._ctx.datakeys

    async def __on_describe(self) -> dict[str, DataKey]:
        """What the data logics contribute to `describe()`.

        Every serving provider describes its shape for a step scan, whichever
        way it goes on to produce the data.
        """
        return self._prepared_ctx("describe").datakeys

    async def __on_read(self) -> dict[str, Reading]:
        """Check `read()` follows a `trigger()`; the data logics add nothing.

        Streamable providers produce their data through `collect_asset_docs`.
        """
        if self._state.state is not _State.TRIGGERED:
            raise TransitionError(
                f"{self.name}: read not allowed from {self._state.state.name}, "
                "allowed from: TRIGGERED"
            )
        return {}

    def __on_hints(self) -> Iterator[Hints]:
        """The data logics' hinted fields, alongside the children's."""
        ctx = None if self._ctx is NOT_PREPARED else self._ctx
        if fields := self.logic.get_hinted_fields(self.name, ctx):
            yield {"fields": fields}

    @WatchableAsyncStatus.wrap
    async def trigger(self) -> AsyncGenerator[WatcherUpdate[int], None]:
        """Trigger a single exposure.

        If [`prepare()`](#StandardFlyable.prepare) has not been called since the
        last `stage()`, an implicit prepare is performed. When
        [](#OPHYD_ASYNC_PRESERVE_DETECTOR_STATE) is `YES`
        [](#DetectorTriggerLogic.default_trigger_info) is called to read current
        hardware state; otherwise a bare [`TriggerInfo()`](#TriggerInfo) is used.
        `unstage()` cancels a running trigger, and a failed one needs `unstage()`.
        """
        if self._state.state is _State.STAGED:
            info = await self.logic.default_trigger_info()
            await self.prepare(info)
        async with self._state.transition(_State.TRIGGERING, end=_State.TRIGGERED):
            async for update in self.logic.step(self._prepared_ctx("trigger")):
                yield update

    async def describe_collect(self) -> dict[str, DataKey]:
        return self._prepared_ctx("describe_collect").datakeys

    async def collect_asset_docs(
        self, index: int | None = None
    ) -> AsyncIterator[StreamAsset]:
        async for doc in self.logic.asset_docs(
            self._prepared_ctx("collect_asset_docs"), index
        ):
            yield doc

    async def get_index(self) -> int:
        return await self.logic.get_written_index(self._prepared_ctx("get_index"))

    # Back compat - delete before 1.0
    def add_config_signals(self, *signals: SignalR) -> None:
        """Add a signal to read_configuration().

        :param sig: The signal to add
        """
        warnings.warn(
            DeprecationWarning(
                "Use `set_readable_format(signal, StandardReadableFormat"
                ".CONFIG_SIGNAL)` instead of `add_config_signals(signal)`"
            ),
            stacklevel=2,
        )
        for signal in signals:
            self.set_readable_format(signal, StandardReadableFormat.CONFIG_SIGNAL)

    async def get_trigger_deadtime(
        self, settings: Settings | None = None
    ) -> tuple[set[DetectorTrigger], float | None]:
        """Get supported trigger types and deadtime for the detector.

        The trigger logic is given the value of every signal the detector reports as
        configuration, so a signal that affects deadtime must be registered as
        `CONFIG_SIGNAL`.

        :param settings: Optional settings to use when getting configuration values
        :return: Tuple of supported trigger types and deadtime in seconds
        """
        deadtime = None
        if self.logic.supports_deadtime:
            config_values = SignalDict()
            to_read: list[SignalR] = []
            config_signals = walk_readable_formats(
                self, [StandardReadableFormat.CONFIG_SIGNAL]
            )
            for sig in config_signals:
                if settings and sig in settings:
                    # Use value from settings if it is in there
                    # cast to a SignalRW because settings can only contain those
                    config_values[sig] = settings[cast(SignalRW, sig)]
                else:
                    to_read.append(sig)
            # Read live values concurrently
            for sig, value in zip(
                to_read,
                await asyncio.gather(*(sig.get_value() for sig in to_read)),
                strict=True,
            ):
                config_values[sig] = value
            deadtime = self.logic.get_deadtime(config_values)
        return self.logic.supported_triggers, deadtime


class _LogicDetector(StandardDetector):
    """A concrete `StandardDetector` that wraps a logic object."""

    def __init__(self, logic: DetectorLogic, name: str = "") -> None:
        self._logic = logic
        super().__init__(name=name)

    @cached_property
    def logic(self) -> DetectorLogic:
        return self._logic
