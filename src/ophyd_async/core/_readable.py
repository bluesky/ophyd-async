import itertools
import warnings
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Generator,
    Iterator,
    Mapping,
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
from ._signal import SignalR, walk_devices
from ._standard_base import _StandardBase
from ._utils import (
    _gather_or_cancel_all,
    get_origin_class,
    merge_dicts,
    merge_gathered_dicts,
)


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

#: The formats that put a signal in `read()`, rather than in configuration
ReadFormat = Literal[
    Format.HINTED_SIGNAL,
    Format.UNCACHED_SIGNAL,
    Format.HINTED_UNCACHED_SIGNAL,
]

#: The formats that register a signal, rather than a `CHILD` Device
SignalFormat = Literal[Format.CONFIG_SIGNAL, ReadFormat]

SignalChild = SignalR | DeviceVector[SignalR] | DeviceMap[SignalR]

#: A registered child and its format. Only a `SignalR`, or a `DeviceVector` or
#: `DeviceMap` of them, has a signal format.
ReadableEntry = tuple[Device, Literal[Format.CHILD]] | tuple[SignalChild, SignalFormat]

#: A child and its format as the verbs read them. Only a `SignalR` has a signal
#: format.
_ReadableContribution = (
    tuple[Device, Literal[Format.CHILD]] | tuple[SignalR, SignalFormat]
)


def _get_readable_contributions(device: Device) -> Iterator[_ReadableContribution]:
    """Yield each child that contributes to the verbs of a Device, and its format.

    For a `StandardReadable` this is each registered child, with a `DeviceVector` or
    `DeviceMap` replaced by its entries, each with the container's format, unless it
    is registered as `CHILD` and is readable or configurable itself. If the Device
    is also a `DeviceVector` or `DeviceMap`, its own entries follow as `CHILD`. Any
    other Device yields nothing.
    """
    entries: list[ReadableEntry] = []
    if isinstance(device, StandardReadable):
        entries.extend(device.get_readable_formats())
        if isinstance(device, DeviceVector | DeviceMap):
            # Looked up now, so entries a connector adds at connect count
            entries.extend((entry, Format.CHILD) for entry in device.values())
    for entry in entries:
        match entry:
            # pyright needs these two branches spelled out to infer the yielded type
            case (child, Format.CHILD):
                if isinstance(child, DeviceVector | DeviceMap) and not isinstance(
                    child, AsyncReadable | AsyncConfigurable
                ):
                    for grandchild in child.values():
                        yield grandchild, Format.CHILD
                else:
                    yield child, Format.CHILD
            case (child, format):
                if isinstance(child, DeviceVector | DeviceMap):
                    for signal in child.values():
                        yield signal, format
                else:
                    yield child, format


def _contributor_types(device: Device) -> set[type]:
    """The types that contribute to the verbs for a registered child.

    For a `DeviceVector` or `DeviceMap` this is the class of its declared entry
    type, or else the types of the entries it holds.

    :raises TypeError:
        If a container is empty and declares no entry type, or holds containers.
    """
    if not isinstance(device, DeviceVector | DeviceMap):
        return {type(device)}
    declared = _get_device_dict_child_datatype(device)
    if declared_class := declared and get_origin_class(declared):
        types = {declared_class}
    else:
        types = {type(entry) for entry in device.values()}
    if not types:
        raise TypeError(f"{device} is empty: declare its entry type")
    if any(issubclass(t, DeviceVector | DeviceMap) for t in types):
        raise TypeError(f"{device} holds containers: register those instead")
    return types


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

    A `DeviceVector` or `DeviceMap` subclass that is also a `StandardReadable`
    contributes each of its entries as `CHILD` after its registered children,
    including entries a connector adds at connect.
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
    # to these rather than overriding the verbs, as `StandardDetector` does for
    # its data logics. Each registry is named after the method that gathers it,
    # and each hook added to it is `__on_<method>`, name-mangled so mix-ins in
    # one MRO never collide.
    _read_funcs: tuple[Callable[[], Awaitable[dict[str, Reading]]], ...] = ()
    _describe_funcs: tuple[Callable[[], Awaitable[dict[str, DataKey]]], ...] = ()
    _read_configuration_funcs: tuple[
        Callable[[], Awaitable[dict[str, Reading]]], ...
    ] = ()
    _describe_configuration_funcs: tuple[
        Callable[[], Awaitable[dict[str, DataKey]]], ...
    ] = ()
    _hints_funcs: tuple[Callable[[], Iterator[Hints]], ...] = ()
    # DataKeys, by name, that something else provides in place of a registered signal,
    # such as a detector's data. Each is checked against the signal's own DataKey, then
    # left out of read() and describe(). It stays in hints.
    _suppressed_datakeys_funcs: tuple[Callable[[], Mapping[str, DataKey]], ...] = ()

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

    def _stageables(self) -> Iterator[AsyncStageable]:
        # HINTED_SIGNAL stages so that caching is set up and read() is fast; a
        # CHILD stages because it may have staging of its own. The uncached and
        # config formats deliberately do not.
        for entry in _get_readable_contributions(self):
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
        for entry in _get_readable_contributions(self):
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
        for entry in _get_readable_contributions(self):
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

    def _suppressed_datakeys(self) -> dict[str, DataKey]:
        return merge_dicts(func() for func in self._suppressed_datakeys_funcs)

    async def __on_describe(self) -> dict[str, DataKey]:
        """What the registered children contribute to `describe()`.

        Every signal with a replacement is described too, to check the
        replacement can stand in for it.
        """
        coros = []
        replacements = self._suppressed_datakeys()
        for entry in _get_readable_contributions(self):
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
        datakeys = await merge_gathered_dicts(coros)
        # A replacement needs the signal's dtype, and its shape or that shape with
        # one extra leading dimension, e.g. one per collection of an event
        mismatched = []
        for key in sorted(datakeys.keys() & replacements.keys()):
            signal, data = datakeys[key], replacements[key]
            same_dtype = signal.get("dtype_numpy") == data.get("dtype_numpy")
            same_shape = signal["shape"] in (data["shape"], data["shape"][1:])
            if not (same_dtype and same_shape):
                mismatched.append(key)
        if mismatched:
            raise ValueError(
                f"{self.name}: duplicate datakeys {mismatched}: registered signals "
                "with a different shape or dtype from the data that would replace "
                "them, so rename one of them"
            )
        return {k: v for k, v in datakeys.items() if k not in replacements}

    async def __on_read(self) -> dict[str, Reading]:
        """What the registered children contribute to `read()`."""
        coros = []
        suppressed = self._suppressed_datakeys()
        for entry in _get_readable_contributions(self):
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
        readings = await merge_gathered_dicts(coros)
        return {k: v for k, v in readings.items() if k not in suppressed}

    def __on_hints(self) -> Iterator[Hints]:
        """What the registered children contribute to `hints`."""
        for entry in _get_readable_contributions(self):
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
            `StandardReadableFormat` or `None`, a signal-only format is given
            a device that is not or does not hold `SignalR` or that is a
            `StandardReadable`, or `device` is a `DeviceVector` or `DeviceMap`
            that holds containers, or is empty and declares no entry type.
        :raises ValueError:
            If `device` is an entry of a registered `DeviceVector` or `DeviceMap`,
            or of this Device, or is one of them holding an entry that is
            registered.

        A `DeviceVector` or `DeviceMap` stands for the entries it holds each time
        a verb runs, so entries added after this call contribute too. Given
        `CHILD`, each entry contributes as a child, unless the container is itself
        readable or configurable. Given a signal format, each entry contributes
        with that format. Its entries cannot be given formats of their own. A
        container that is also a `StandardReadable` contributes its own entries,
        so it can only be given `CHILD`.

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
        parent = device.parent
        # A member declared on a container subclass is not an entry, so it may
        # have a format of its own. A container that is a StandardReadable
        # contributes its own entries, so it cannot format them either
        if (
            isinstance(parent, DeviceVector | DeviceMap)
            and (parent is self or parent in self._readables)
            and any(entry is device for entry in parent.values())
        ):
            raise ValueError(
                f"{device.name or device} is an entry of {parent.name or parent}, "
                "so it takes the format of its container"
            )
        if (
            format is not None
            and isinstance(device, DeviceVector | DeviceMap)
            and (registered := [e for e in device.values() if e in self._readables])
        ):
            raise ValueError(
                f"{device.name or device} holds registered entries "
                f"{[e.name or e for e in registered]}: remove their formats first"
            )
        # Re-formatting an already registered child keeps its position, and so
        # does re-adding one registered during construction, so changing a
        # format does not reorder `hints`
        match format:
            case None:
                self._readables.pop(device, None)
            case Format.CHILD:
                _contributor_types(device)
                self.__register((device, format))
            case (
                Format.CONFIG_SIGNAL
                | Format.HINTED_SIGNAL
                | Format.UNCACHED_SIGNAL
                | Format.HINTED_UNCACHED_SIGNAL
            ):
                if isinstance(device, DeviceVector | DeviceMap) and isinstance(
                    device, StandardReadable
                ):
                    raise TypeError(
                        f"{device.name or device} is a StandardReadable that formats "
                        "its own entries and members, so it can only be a CHILD"
                    )
                # The isinstance only narrows device for pyright, as a non-container
                # contributes its own type
                if not (
                    isinstance(device, SignalR | DeviceVector | DeviceMap)
                    and all(issubclass(t, SignalR) for t in _contributor_types(device))
                ):
                    raise TypeError(f"{device} is not a SignalR or a container of them")
                self.__register((device, format))
            case _:
                raise TypeError(f"{format!r} is not a StandardReadableFormat or None")

    def __register(self, entry: ReadableEntry) -> None:
        readables = {**self._readables, entry[0]: entry}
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


@overload
def walk_readable_formats(  # pyright: ignore[reportOverlappingOverload]
    device: Device,
    match: Collection[SignalFormat],
    recurse_on_match: bool = True,
) -> dict[SignalR, StandardReadableFormat]: ...
@overload
def walk_readable_formats(
    device: Device,
    match: Collection[StandardReadableFormat] = ...,
    recurse_on_match: bool = True,
) -> dict[Device, StandardReadableFormat]: ...
def walk_readable_formats(
    device: Device,
    match: Collection[StandardReadableFormat] = tuple(StandardReadableFormat),
    recurse_on_match: bool = True,
) -> dict[Device, StandardReadableFormat] | dict[SignalR, StandardReadableFormat]:
    """Retrieve the readable children below a device whose format is in `match`.

    Walks the readable tree of what the verbs of each `StandardReadable` read,
    following `CHILD` entries, rather than the Device tree. It reads the registry
    rather than calling the verbs, so it does no I/O.

    If `device` is not a `StandardReadable`, the nearest `StandardReadable`s below
    it in the Device tree are walked instead, and likewise for a `CHILD` entry that
    is not one. Below a `StandardReadable` only registered children are walked.

    :param device: Root device to start from, which is not included.
    :param match: Only children with one of these formats are returned.
    :param recurse_on_match:
        If False, do not look below a `CHILD` entry whose format is in `match`, so
        only the nearest matches are returned.
    :return: A dictionary mapping each matching Device to its format, in walk order.
    """
    readables = walk_devices(
        device, match=StandardReadable, recurse_on_match=False, include_root=True
    ).values()
    formats: dict[Device, StandardReadableFormat] = {}
    for readable in readables:
        for child, format in _get_readable_contributions(readable):
            matches = format in match
            if matches:
                formats[child] = format
            is_child = format is StandardReadableFormat.CHILD
            if is_child and (recurse_on_match or not matches):
                formats.update(walk_readable_formats(child, match, recurse_on_match))
    return formats


#: The readable formats of the `StandardReadable`s in a Device tree:
#: `{StandardReadable: {child Device: format}}`, where a format of `None` is a
#: child that does not contribute.
ReadableFormats = dict[StandardReadable, dict[Device, StandardReadableFormat | None]]
