from __future__ import annotations

import asyncio
import warnings
from collections.abc import Callable, Mapping
from typing import Any

import bluesky.plan_stubs as bps
import numpy as np
from bluesky.utils import MsgGenerator, plan

from ophyd_async.core import (
    Device,
    DeviceSnapshot,
    ReadableFormats,
    Settings,
    SettingsProvider,
    SignalRW,
    StandardReadable,
    StandardReadableFormat,
    Table,
    walk_devices,
    walk_readable_formats,
)

from ._utils import T
from ._wait_for_awaitable import wait_for_awaitable

#: The version of the snapshot layout written by `store_snapshot`. A snapshot
#: with no version is an older file of signal values only.
_SNAPSHOT_VERSION = 1

#: Separates the path of the owning `StandardReadable` from the path of the
#: child in a stored readable format key.
_OWNER_SEPARATOR = ":"


def _format_key(owner_path: str, child_path: str) -> str:
    return f"{owner_path}{_OWNER_SEPARATOR}{child_path}" if owner_path else child_path


def _parse_format_key(key: str) -> tuple[str, str]:
    owner_path, _, child_path = key.rpartition(_OWNER_SEPARATOR)
    return owner_path, child_path


def _stored_formats(device: Device) -> dict[str, str | None]:
    """The readable formats of every `StandardReadable` in a Device tree.

    A default child that has been removed is stored as `None`. A child that is not
    within its owner has no path to store it against, so it is skipped.
    """
    tree = walk_devices(device, include_root=True)
    paths: dict[Device, str] = {dev: path for path, dev in tree.items()}
    readables = [dev for dev in paths if isinstance(dev, StandardReadable)]
    stored: dict[str, str | None] = {}
    for owner in readables:
        # A child is within its owner if its path starts with the owner's
        owner_prefix = f"{paths[owner]}." if paths[owner] else ""
        for child, format in owner.get_readable_formats(include_removed=True):
            path = paths.get(child)
            # The root is not a child, and a child outside the tree has no path
            if path and path.startswith(owner_prefix):
                child_path = path.removeprefix(owner_prefix)
                stored[_format_key(paths[owner], child_path)] = (
                    None if format is None else format.value
                )
    return stored


@plan
def _get_values_of_signals(
    signals: Mapping[T, SignalRW],
) -> MsgGenerator[dict[T, Any]]:
    coros = [sig.get_value() for sig in signals.values()]
    values = yield from wait_for_awaitable(asyncio.gather(*coros))
    named_values = dict(zip(signals, values, strict=True))
    return named_values


def _config_signal_paths(device: Device) -> dict[str, SignalRW]:
    """The SignalRWs registered as config signals in the readable tree of a Device."""
    config_signals = walk_readable_formats(
        device, [StandardReadableFormat.CONFIG_SIGNAL]
    )
    signals = walk_devices(device, match=SignalRW)
    return {path: sig for path, sig in signals.items() if sig in config_signals}


def _config_settings(settings: Settings) -> Settings:
    """The settings whose signals are configuration signals of their Device."""
    config_signals = _config_signal_paths(settings.device)
    config, _ = settings.partition(lambda sig: sig in config_signals.values())
    return config


@plan
def get_current_settings(
    device: Device, only_config: bool = False
) -> MsgGenerator[Settings]:
    """Get current settings on `Device`.

    If `only_config` is True, get only the SignalRWs registered as
    `StandardReadableFormat.CONFIG_SIGNAL` in the readable tree of `device`.
    """
    if only_config:
        signals = _config_signal_paths(device)
    else:
        signals = walk_devices(device, match=SignalRW)
    named_values = yield from _get_values_of_signals(signals)
    signal_values = {signals[name]: value for name, value in named_values.items()}
    return Settings(device, signal_values)


@plan
def store_snapshot(
    provider: SettingsProvider, name: str, device: Device, only_config: bool = False
) -> MsgGenerator[None]:
    """Store the values of a Device's SignalRWs and its readable formats.

    The stored data has a `version`, the signal values by path under `settings`,
    and the format of every child registered with each `StandardReadable` in the
    tree under `formats`, keyed by `owner:child` path. A child registered at
    construction and since removed is stored as `null`.

    :param provider: The provider to store the snapshot with.
    :param name: The name to store the snapshot under.
    :param device: The Device to walk for SignalRWs.
    :param only_config:
        If True, store only the values of configuration signals. Readable formats
        are always stored.
    """
    if only_config:
        signals = _config_signal_paths(device)
    else:
        signals = walk_devices(device, match=SignalRW)
    values = yield from _get_values_of_signals(signals)
    data = {
        "version": _SNAPSHOT_VERSION,
        "settings": dict(sorted(values.items())),
        "formats": _stored_formats(device),
    }
    yield from wait_for_awaitable(provider.store(name, data))


@plan
def retrieve_snapshot(
    provider: SettingsProvider, name: str, device: Device
) -> MsgGenerator[DeviceSnapshot]:
    """Retrieve the named snapshot from a provider, bound to a Device.

    A snapshot with no `version`, stored before readable formats were, is read as
    signal values only, and its `formats` are `None`.

    :param provider: The provider to retrieve the snapshot from.
    :param name: The name of the snapshot to retrieve.
    :param device: The Device the snapshot is for.
    :raises ValueError:
        If the snapshot has an unknown version, or a stored readable format is
        neither `null` nor a `StandardReadableFormat`.
    :raises NameError: If a stored path does not name anything in the Device.
    """
    data = yield from wait_for_awaitable(provider.retrieve(name))
    match data.get("version"):
        case None:
            settings = data
            formats = None
        case 1:
            settings = data["settings"]
            formats = {
                _parse_format_key(key): (
                    None if value is None else StandardReadableFormat(value)
                )
                for key, value in data["formats"].items()
            }
        case version:
            raise ValueError(f"Snapshot {name!r} has unknown version {version!r}")
    return DeviceSnapshot(device, settings, formats)


@plan
def apply_readable_formats(
    device: Device, formats: ReadableFormats | None
) -> MsgGenerator[None]:
    """Apply a full set of readable formats to a Device tree.

    Every `StandardReadable` in the tree is first reset to the formats it was
    constructed with, then each given format is set, where `None` removes the
    child. This is not a merge: anything the formats do not mention is left at its
    construction default, so a snapshot stored before a child existed still loads.

    :param device: The root of the tree.
    :param formats:
        The formats as `{StandardReadable: {child: format}}`, such as
        [](#DeviceSnapshot.formats). `None` leaves the formats alone.
    :raises TypeError:
        If a signal format is given for a child that is not a `SignalR`, or a
        `DeviceVector` or `DeviceMap` of them. The tree has been reset and the
        formats before it applied.
    """
    if formats is not None:
        # Reset the whole tree first, so anything the formats do not mention is
        # at its construction default, then set what they do mention
        # Each reset covers the StandardReadables below it, so only the nearest
        # ones need calling
        if isinstance(device, StandardReadable):
            device.reset_readable_formats()
        else:
            nearest = walk_devices(
                device, match=StandardReadable, recurse_on_match=False
            )
            for readable in nearest.values():
                readable.reset_readable_formats()
        for owner, owner_formats in formats.items():
            for child, format in owner_formats.items():
                owner.set_readable_format(child, format)
    # Nothing to send to the RunEngine, but a plan must still be a generator
    yield from bps.null()


def store_settings(
    provider: SettingsProvider, name: str, device: Device, only_config: bool = False
) -> MsgGenerator[None]:
    """Walk a Device for SignalRWs and store their values.

    Deprecated: use [](#store_snapshot). This delegates to it, so it also stores
    readable formats.

    :param provider: The provider to store the settings with.
    :param name: The name to store the settings under.
    :param device: The Device to walk for SignalRWs.
    :param only_config: If True, store only the values of configuration signals.
    """
    # Not a generator, so the warning is raised at the call and points at the caller
    warnings.warn(
        DeprecationWarning("store_settings is deprecated, use store_snapshot instead"),
        stacklevel=2,
    )
    return store_snapshot(provider, name, device, only_config)


def retrieve_settings(
    provider: SettingsProvider, name: str, device: Device, only_config: bool = False
) -> MsgGenerator[Settings]:
    """Retrieve named Settings for a Device from a provider.

    Deprecated: use `(yield from retrieve_snapshot(...)).settings`
    ([](#retrieve_snapshot)). Reads a snapshot of either layout and returns only its
    settings.

    :param provider: The provider to retrieve the settings from.
    :param name: The name of the settings to retrieve.
    :param device: The Device to retrieve the settings for.
    :param only_config: If True, return only the configuration settings.
    """
    # Not a generator, so the warning is raised at the call and points at the caller
    warnings.warn(
        DeprecationWarning(
            "retrieve_settings is deprecated, use "
            "(yield from retrieve_snapshot(...)).settings instead"
        ),
        stacklevel=2,
    )

    @plan
    def retrieve_snapshot_settings() -> MsgGenerator[Settings]:
        snapshot = yield from retrieve_snapshot(provider, name, device)
        if only_config:
            return _config_settings(snapshot.settings)
        return snapshot.settings

    return retrieve_snapshot_settings()


@plan
def apply_settings(settings: Settings) -> MsgGenerator[None]:
    """Set every SignalRW to the given value in Settings. If value is None ignore it."""
    signal_values = {
        signal: value for signal, value in settings.items() if value is not None
    }
    if signal_values:
        for signal, value in signal_values.items():
            yield from bps.abs_set(signal, value, group="apply_settings")
        yield from bps.wait("apply_settings")


@plan
def apply_snapshot(
    snapshot: DeviceSnapshot,
    apply_settings_plan: Callable[[Settings], MsgGenerator[None]] = apply_settings,
    only_config: bool = False,
) -> MsgGenerator[None]:
    """Apply a snapshot's readable formats, then its settings, to its Device.

    :param snapshot: The snapshot, from [](#retrieve_snapshot).
    :param apply_settings_plan:
        The plan to apply the settings with, such as [](#apply_panda_settings) for
        a PandA.
    :param only_config:
        If True, apply only the settings of the configuration signals of the Device
        once its formats are applied.
    """
    yield from apply_readable_formats(snapshot.device, snapshot.formats)
    settings = snapshot.settings
    if only_config:
        settings = _config_settings(settings)
    yield from apply_settings_plan(settings)


@plan
def apply_settings_if_different(
    settings: Settings,
    apply_plan: Callable[[Settings], MsgGenerator[None]],
    current_settings: Settings | None = None,
) -> MsgGenerator[None]:
    """Set every SignalRW in settings, only if it is different to the current value.

    :param apply_plan:
        A device specific plan which takes the Settings to apply and applies them to
        the Device. Used to add device specific ordering to setting the signals.
    :param current_settings:
        If given, should be a superset of settings containing the current value of
        the Settings in the Device. If not given it will be created by reading just
        the signals given in settings.
    """
    if current_settings is None:
        # If we aren't give the current settings, then get the
        # values of just the signals we were asked to change.
        # This allows us to use this plan with Settings for a subset
        # of signals in the Device without retrieving them all
        signal_values = yield from _get_values_of_signals(
            {sig: sig for sig in settings}
        )
        current_settings = Settings(settings.device, signal_values)

    def _is_different(current, required) -> bool:
        if isinstance(current, Table):
            current = current.model_dump()
            if isinstance(required, Table):
                required = required.model_dump()
            return current.keys() != required.keys() or any(
                _is_different(current[k], required[k]) for k in current
            )
        elif isinstance(current, np.ndarray):
            return not np.array_equal(current, required)
        else:
            return current != required

    settings_to_change, _ = settings.partition(
        lambda sig: _is_different(current_settings[sig], settings[sig])
    )
    yield from apply_plan(settings_to_change)
