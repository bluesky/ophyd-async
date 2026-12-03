import itertools
import warnings
from collections.abc import (
    Awaitable,
    Callable,
    Container,
    Generator,
    Iterator,
    Sequence,
)
from contextlib import contextmanager
from enum import Enum
from functools import cached_property
from typing import Literal, overload

from bluesky.protocols import HasHints, Hints, Reading
from event_model import DataKey

from ._device import Device, DeviceMap, DeviceVector
from ._device_filler import _get_device_dict_child_datatype
from ._protocol import AsyncConfigurable, AsyncReadable, AsyncStageable
from ._signal import SignalR, SignalRW, walk_devices
from ._standard_base import _StandardBase
from ._utils import _gather_or_cancel_all, get_origin_class, merge_gathered_dicts


class StandardReadableFormat(Enum):
    """Declare how a `Device` should contribute to the `StandardReadable` verbs."""

    CHILD = "CHILD"
    """Detect which verbs the child supports and contribute to:

    - `read()`, `describe()` if it is [](#bluesky.protocols.Readable)
    - `read_configuration()`, `describe_configuration()` if it is
      [](#bluesky.protocols.Configurable)
    - `stage()`, `unstage()` if it is [](#bluesky.protocols.Stageable)
    - `hints` if it [](#bluesky.protocols.HasHints)

    For a bare `SignalR` this means a cached `read()`, `describe()`, `stage()` and
    `unstage()`, but no `hints`: the non-hinted equivalent of `HINTED_SIGNAL`.
    """

    CONFIG_SIGNAL = "CONFIG_SIGNAL"
    """Contribute the `Signal` value to `read_configuration()` and
    `describe_configuration()`
    """

    HINTED_SIGNAL = "HINTED_SIGNAL"
    """Contribute the monitored `Signal` value to `read()` and `describe()` and
    put the signal name in `hints`
    """

    UNCACHED_SIGNAL = "UNCACHED_SIGNAL"
    """Contribute the uncached `Signal` value to `read()` and `describe()`
    """

    HINTED_UNCACHED_SIGNAL = "HINTED_UNCACHED_SIGNAL"
    """Contribute the uncached `Signal` value to `read()` and `describe()` and
    put the signal name in `hints`
    """

    def __call__(self, parent: Device, child: Device):
        if not isinstance(parent, StandardReadable):
            raise TypeError(f"Expected parent to be StandardReadable, got {parent}")
        parent.set_readable_format(child, self)


# Short alias for the case statements below
Format = StandardReadableFormat

SignalFormat = Literal[
    Format.CONFIG_SIGNAL,
    Format.HINTED_SIGNAL,
    Format.UNCACHED_SIGNAL,
    Format.HINTED_UNCACHED_SIGNAL,
]

SignalChild = SignalR | DeviceVector[SignalR] | DeviceMap[SignalR]

#: A registered child and its format. Only a `SignalR`, or a `DeviceVector` or
#: `DeviceMap` of them, has a signal format.
ReadableEntry = tuple[Device, Literal[Format.CHILD]] | tuple[SignalChild, SignalFormat]

Contribution = tuple[Device, Literal[Format.CHILD]] | tuple[SignalR, SignalFormat]


def _iterate_contributions(
    device: Device, format: Format, own: Container[Device]
) -> Iterator[Contribution]:
    """Yield what a registered child contributes to the verbs, with its format.

    A `DeviceVector` or `DeviceMap` stands for the entries it holds each time this
    runs, so entries a connector adds at connect count. With `CHILD` each entry
    contributes as a child, unless the container is itself readable or
    configurable, when it contributes as itself. With a signal format each entry
    contributes as a signal. An entry in `own` has a format of its own and is
    skipped.

    :raises TypeError:
        If a signal format applies to a device that is not a `SignalR`, directly or
        through a container.
    """
    if isinstance(device, DeviceVector | DeviceMap) and not (
        format is Format.CHILD and isinstance(device, AsyncReadable | AsyncConfigurable)
    ):
        for child in device.values():
            if child not in own:
                yield from _iterate_contributions(child, format, own)
    elif format is Format.CHILD:
        yield (device, format)
    elif isinstance(device, SignalR):
        yield (device, format)
    else:
        raise TypeError(f"{device} is not a SignalR")


def _holds_only_signals(container: DeviceVector | DeviceMap) -> bool:
    """Whether a container's declared entry type, if it has one, is a `SignalR`."""
    entry_type = _get_device_dict_child_datatype(container)
    entry_class = get_origin_class(entry_type) if entry_type else SignalR
    return entry_class is not None and issubclass(entry_class, SignalR)


class _SealDefaultFormatsMeta(type(_StandardBase)):
    """Record the formats a `StandardReadable` was constructed with.

    The snapshot is taken after the whole `__init__` chain has returned, so it
    holds the formats from annotations and from registration before or after
    `super().__init__()`.
    """

    def __call__(cls, *args, **kwargs):
        self = super().__call__(*args, **kwargs)
        self._default_readables = dict(self._readables)
        self._constructed = True
        return self


class StandardReadable(
    _StandardBase,
    AsyncReadable,
    AsyncConfigurable,
    HasHints,
    metaclass=_SealDefaultFormatsMeta,
):
    """Device that provides selected child Device values in `read()`.

    Provides the ability for children to be registered to:
    - Participate in `stage()` and `unstage()`
    - Provide their value in `read()` and `describe()`
    - Provide their value in `read_configuration()` and `describe_configuration()`
    - Select a value to appear in `hints`

    The behavior is customized with a [](#StandardReadableFormat), which can be
    changed at runtime with [](#StandardReadable.set_readable_format).
    """

    @cached_property
    def _readables(self) -> dict[Device, ReadableEntry]:
        """The registered children and their formats, in registration order.

        A `cached_property`, so `add_children_as_readables` and
        `set_readable_format` can be called before `super().__init__()`.
        """
        return {}

    # The formats declared during construction, sealed by the metaclass once
    # __init__ has fully returned. Only ever replaced, never mutated in place,
    # so the shared class level default is safe.
    _default_readables: dict[Device, ReadableEntry] = {}
    _constructed: bool = False

    # What contributes to each verb, gathered in parallel by the verb methods.
    # Immutable defaults to avoid accidental sharing between instances. A
    # subclass producing data from somewhere other than a registered child adds
    # to these rather than overriding the verbs. Each registry is named after
    # the method that gathers it, and each hook added to it is `__on_<method>`,
    # name-mangled so mix-ins in one MRO never collide.
    _read_funcs: tuple[Callable[[], Awaitable[dict[str, Reading]]], ...] = ()
    _describe_funcs: tuple[Callable[[], Awaitable[dict[str, DataKey]]], ...] = ()
    _read_configuration_funcs: tuple[
        Callable[[], Awaitable[dict[str, Reading]]], ...
    ] = ()
    _describe_configuration_funcs: tuple[
        Callable[[], Awaitable[dict[str, DataKey]]], ...
    ] = ()
    _hints_funcs: tuple[Callable[[], Iterator[Hints]], ...] = ()

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Each of these derives from _readables on every call rather than being
        # registered up-front, so a format changed between runs is picked up on
        # the next stage() or the next descriptor.
        self._stage_funcs += (self.__on_stage,)
        self._unstage_funcs += (self.__on_unstage,)
        self._read_funcs += (self.__on_read,)
        self._describe_funcs += (self.__on_describe,)
        self._read_configuration_funcs += (self.__on_read_configuration,)
        self._describe_configuration_funcs += (self.__on_describe_configuration,)
        self._hints_funcs += (self.__on_hints,)

    def __iterate_contributions(self) -> Iterator[Contribution]:
        own = self._readables.keys()
        for device, format in list(self._readables.values()):
            yield from _iterate_contributions(device, format, own)

    def _stageables(self) -> Iterator[AsyncStageable]:
        # HINTED_SIGNAL stages so that caching is set up and read() is fast; a
        # CHILD stages because it may have staging of its own. The uncached and
        # config formats deliberately do not.
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, AsyncStageable):
                        yield device
                case (signal, Format.HINTED_SIGNAL):
                    yield signal
                case (
                    _,
                    Format.CONFIG_SIGNAL
                    | Format.UNCACHED_SIGNAL
                    | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    pass

    async def __on_stage(self) -> None:
        await _gather_or_cancel_all([dev.stage().task for dev in self._stageables()])

    async def __on_unstage(self) -> None:
        await _gather_or_cancel_all([dev.unstage().task for dev in self._stageables()])

    async def __on_describe_configuration(self) -> dict[str, DataKey]:
        """What the registered children contribute to `describe_configuration()`."""
        coros = []
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, AsyncConfigurable):
                        coros.append(device.describe_configuration())
                case (signal, Format.CONFIG_SIGNAL):
                    coros.append(signal.describe())
                case (
                    _,
                    Format.HINTED_SIGNAL
                    | Format.UNCACHED_SIGNAL
                    | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    pass
        return await merge_gathered_dicts(coros)

    async def __on_read_configuration(self) -> dict[str, Reading]:
        """What the registered children contribute to `read_configuration()`."""
        coros = []
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, AsyncConfigurable):
                        coros.append(device.read_configuration())
                case (signal, Format.CONFIG_SIGNAL):
                    coros.append(signal.read())
                case (
                    _,
                    Format.HINTED_SIGNAL
                    | Format.UNCACHED_SIGNAL
                    | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    pass
        return await merge_gathered_dicts(coros)

    async def __on_describe(self) -> dict[str, DataKey]:
        """What the registered children contribute to `describe()`."""
        coros = []
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, AsyncReadable):
                        coros.append(device.describe())
                case (
                    signal,
                    Format.HINTED_SIGNAL
                    | Format.UNCACHED_SIGNAL
                    | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    coros.append(signal.describe())
                case (_, Format.CONFIG_SIGNAL):
                    pass
        return await merge_gathered_dicts(coros)

    async def __on_read(self) -> dict[str, Reading]:
        """What the registered children contribute to `read()`."""
        coros = []
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, AsyncReadable):
                        coros.append(device.read())
                case (signal, Format.HINTED_SIGNAL):
                    coros.append(signal.read())
                case (
                    signal,
                    Format.UNCACHED_SIGNAL | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    coros.append(signal.read(cached=False))
                case (_, Format.CONFIG_SIGNAL):
                    pass
        return await merge_gathered_dicts(coros)

    def __on_hints(self) -> Iterator[Hints]:
        """What the registered children contribute to `hints`."""
        for entry in self.__iterate_contributions():
            match entry:
                case (device, Format.CHILD):
                    if isinstance(device, HasHints):
                        yield device.hints
                case (
                    signal,
                    Format.HINTED_SIGNAL | Format.HINTED_UNCACHED_SIGNAL,
                ):
                    # An unnamed signal has nothing to put in `fields`, but is
                    # still hinted, so it contributes the key and no name
                    yield {"fields": [signal.name] if signal.name else []}
                case (
                    _,
                    Format.CONFIG_SIGNAL | Format.UNCACHED_SIGNAL,
                ):
                    pass

    async def describe_configuration(self) -> dict[str, DataKey]:
        return await merge_gathered_dicts(
            [func() for func in self._describe_configuration_funcs]
        )

    async def read_configuration(self) -> dict[str, Reading]:
        return await merge_gathered_dicts(
            [func() for func in self._read_configuration_funcs]
        )

    async def describe(self) -> dict[str, DataKey]:
        return await merge_gathered_dicts([func() for func in self._describe_funcs])

    async def read(self) -> dict[str, Reading]:
        return await merge_gathered_dicts([func() for func in self._read_funcs])

    @property
    def hints(self) -> Hints:
        # fields and dimensions keys from sub devices are flattened
        # into the hints.
        flattened_fields = []
        flattened_dimensions = []

        hints: Hints = {}
        for new_hint in itertools.chain.from_iterable(
            func() for func in self._hints_funcs
        ):
            # If a hints key in a subdevice isn't given in bluesky protocols, then it
            # doesn't carry over to the device holding it.
            for key, value in new_hint.items():
                if key in ("fields", "dimensions"):
                    if isinstance(value, str) or not isinstance(value, Sequence):
                        raise RuntimeError(
                            f"{self.name}: '{key}' key must be a Sequence, "
                            f"received {type(value)}"
                        )
                    already_parsed = (
                        flattened_fields if key == "fields" else flattened_dimensions
                    )
                    if common := [v for v in value if v in already_parsed]:
                        raise RuntimeError(
                            f"{self.name}: Hint '{key}' {list(common)} "
                            "override existing hint."
                        )

                    already_parsed += list(value)
                elif key == "gridding":
                    if (already_set := hints.get(key, None)) and already_set != value:
                        raise RuntimeError(
                            f"{self.name}: Hint key 'gridding' may not be overridden."
                        )
                    hints["gridding"] = value  # type: ignore

        if flattened_fields:
            hints["fields"] = flattened_fields
        if flattened_dimensions:
            hints["dimensions"] = flattened_dimensions

        return hints

    @contextmanager
    def add_children_as_readables(
        self,
        format: StandardReadableFormat = StandardReadableFormat.CHILD,
    ) -> Generator[None, None, None]:
        """Register child Devices added within with the given format.

        Scans `self.children()` on entry and exit to context manager, and calls
        [](#StandardReadable.set_readable_format) on any that are added with the
        provided `StandardReadableFormat`.
        """
        dict_copy = dict(self.children())

        yield

        new_dict = dict(self.children())
        for key, value in new_dict.items():
            # Check if key already exists in dict_copy and if the value has changed.
            if key in dict_copy and value != dict_copy[key]:
                error_msg = (
                    f"Duplicate readable device found: '{key}' in {value.parent}. "
                    "Derived class must not redefine a readable. "
                    "See: https://github.com/bluesky/ophyd-async/issues/848. "
                    "If this functionality is required, please raise an issue: "
                    "https://github.com/bluesky/ophyd-async"
                )
                raise KeyError(error_msg)

        # Newly added children, in the order they were declared. A DeviceVector or
        # DeviceMap is registered as itself and stands for its entries when a verb
        # runs, so entries a connector adds at connect count
        for key, value in new_dict.items():
            if key not in dict_copy:
                self.set_readable_format(value, format)

    def set_readable_format(
        self, device: Device, format: StandardReadableFormat | None
    ) -> None:
        """Set how a child Device contributes to this Device's bluesky verbs.

        Call it between runs, as a run's descriptor is emitted at its start.

        :param device: The Device to set the format of, normally a child of this one
        :param format:
            The format to give it, replacing any it already has, or `None` to
            stop it contributing.
        :raises TypeError:
            If `device` is not a `Device`, `format` is not a
            `StandardReadableFormat` or `None`, or a signal-only format is given
            a non-`SignalR`, or a `DeviceVector` or `DeviceMap` declared to hold
            something other than `SignalR`.

        A `DeviceVector` or `DeviceMap` stands for the entries it holds each time
        a verb runs, so entries added after this call contribute too. Given
        `CHILD`, each entry contributes as a child, unless the container is itself
        readable or configurable. Given a signal format, each entry must be a
        `SignalR` and contributes with that format. An entry given a format of its
        own keeps it.

        After construction, a warning is given if `device` is not within this
        Device, as its format will not be stored in snapshots.

        A child registered during construction keeps its position in `hints`,
        even if removed and re-added.
        """
        if not isinstance(device, Device):
            raise TypeError(f"{device!r} is not a Device")
        if self._constructed and device not in walk_devices(self).values():
            warnings.warn(
                f"{self.name or self}: {device.name or device} is not within "
                f"{self.name or self}, so its format will not be stored in snapshots",
                stacklevel=2,
            )
        # Re-formatting an already registered child keeps its position, and so
        # does re-adding one registered during construction, so changing a
        # format does not reorder `hints`
        match format:
            case None:
                self._readables.pop(device, None)
            case Format.CHILD:
                self.__register(device, format)
            case (
                Format.CONFIG_SIGNAL
                | Format.HINTED_SIGNAL
                | Format.UNCACHED_SIGNAL
                | Format.HINTED_UNCACHED_SIGNAL
            ):
                if isinstance(device, DeviceVector | DeviceMap):
                    if not _holds_only_signals(device):
                        raise TypeError(f"{device} is not declared to hold SignalR")
                elif not isinstance(device, SignalR):
                    raise TypeError(f"{device} is not a SignalR")
                self.__register(device, format)
            case _:
                raise TypeError(f"{format!r} is not a StandardReadableFormat or None")

    def __register(self, device: Device, format: StandardReadableFormat) -> None:
        readables = {**self._readables, device: (device, format)}
        # Children registered during construction keep their construction
        # order, even if removed and re-added; later children follow in
        # the order they were added, as kind toggles do in ophyd
        ordered = {d: readables[d] for d in self._default_readables if d in readables}
        self._readables = ordered | readables

    def reset_readable_formats(self) -> None:
        """Put the formats back to those from the end of each Device's own construction.

        Undoes every later [](#StandardReadable.set_readable_format), including
        formats loaded by [](#apply_readable_formats), on this Device and on every
        `StandardReadable` below it, including those inside a `DeviceVector`,
        `DeviceMap` or other `Device`.
        """
        self._readables = dict(self._default_readables)
        for readable in walk_devices(
            self, match=StandardReadable, recurse_on_match=False
        ).values():
            readable.reset_readable_formats()

    @overload
    def get_readable_formats(
        self, *, include_removed: Literal[False] = False
    ) -> Iterator[ReadableEntry]: ...

    @overload
    def get_readable_formats(
        self, *, include_removed: bool
    ) -> Iterator[tuple[Device, StandardReadableFormat | None]]: ...

    def get_readable_formats(
        self, *, include_removed: bool = False
    ) -> Iterator[tuple[Device, StandardReadableFormat | None]]:
        """Yield each registered child and its format.

        Children registered during construction come first, in construction
        order, even if removed and re-added, then later children in the order
        they were added.

        A Device that does not contribute is not yielded. It is safe to call
        [](#StandardReadable.set_readable_format) while iterating.

        :param include_removed:
            Also yield `(child, None)` for each child registered by the end of
            construction that has since been removed.
        """
        # Iterate over a copy, as the dict would raise if changed while iterating
        entries: list[tuple[Device, StandardReadableFormat | None]] = list(
            self._readables.values()
        )
        if include_removed:
            entries += [
                (child, None)
                for child in self._default_readables
                if child not in self._readables
            ]
        return iter(entries)

    # Back compat - delete before 1.0
    def add_readables(
        self,
        devices: Sequence[Device],
        format: StandardReadableFormat = StandardReadableFormat.CHILD,
    ) -> None:
        """Deprecated: use [](#StandardReadable.set_readable_format) instead.

        :param devices: The devices to be added
        :param format:
            Determines which of the devices functions are added to which verb as
            per the [](#StandardReadableFormat) documentation
        """
        warnings.warn(
            DeprecationWarning(
                "Use `set_readable_format(device, format)` on each device "
                "instead of `add_readables(devices, format)`"
            ),
            stacklevel=2,
        )
        for device in devices:
            self.set_readable_format(device, format)


def walk_config_signals(device: Device) -> dict[str, SignalRW]:
    """Find the SignalRWs that a `StandardReadable` in a Device tree marks as config.

    Every `StandardReadable` in the tree, including `device`, is searched, whether
    or not it is registered as a readable of its parent. A signal outside the tree
    is left out, so the result is a subset of what `walk_devices(device,
    match=SignalRW)` finds.

    :param device: The Device to search.
    :return: The SignalRWs by their dotted attribute path from the Device.
    """
    readables = list(walk_devices(device, match=StandardReadable).values())
    if isinstance(device, StandardReadable):
        readables.append(device)
    config_signals = {
        child
        for readable in readables
        for child, format in readable.get_readable_formats()
        if format is StandardReadableFormat.CONFIG_SIGNAL
    }
    signals = walk_devices(device, match=SignalRW)
    return {path: sig for path, sig in signals.items() if sig in config_signals}


#: The readable formats of the `StandardReadable`s in a Device tree:
#: `{StandardReadable: {child Device: format}}`, where a format of `None` is a
#: child that does not contribute.
ReadableFormats = dict[StandardReadable, dict[Device, StandardReadableFormat | None]]
