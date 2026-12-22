from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Generic

from ._device import DeviceT
from ._readable import ReadableFormats, StandardReadable, StandardReadableFormat
from ._settings import Settings
from ._signal import SignalRW, walk_devices


class DeviceSnapshot(Generic[DeviceT]):
    """Stored values and readable formats of a Device tree, by path.

    The paths are resolved against the Device when the snapshot is made.

    :param device: The Device the paths are relative to.
    :param settings: `SignalRW` values by dotted path from `device`.
    :param formats:
        The readable formats of the `StandardReadable`s in the tree by (owner
        path, child path), where an owner path of `""` is `device` itself. A
        format of `None` is a child that does not contribute. `None` for all of
        `formats` leaves formats alone.
    :raises NameError:
        If a value path does not name a `SignalRW` in the Device, a format path
        does not name a Device in the tree, or a format owner is not a
        `StandardReadable`. Every bad path is listed in one error.

    :example:
    ```python
    snapshot = DeviceSnapshot(
        det,
        {"acquire_time": 0.1},
        {("", "temperature"): StandardReadableFormat.HINTED_SIGNAL},
    )
    ```
    """

    def __init__(
        self,
        device: DeviceT,
        settings: Mapping[str, Any],
        formats: Mapping[tuple[str, str], StandardReadableFormat | None] | None = None,
    ):
        self.device = device
        signals = walk_devices(device, match=SignalRW)
        # Every Device in the tree by its path, with "" for the root
        tree = walk_devices(device, include_root=True)
        problems = []
        unknown_names = set(settings) - set(signals)
        if unknown_names:
            problems.append(f"Unknown signal names {sorted(unknown_names)}")
        self._formats: ReadableFormats | None = None
        if formats is not None:
            self._formats = {}
            unknown_paths: list[tuple[str, str]] = []
            not_readable: list[str] = []
            for (owner_path, child_path), format in formats.items():
                owner = tree.get(owner_path)
                child = tree.get(".".join(p for p in (owner_path, child_path) if p))
                if owner is not None and not isinstance(owner, StandardReadable):
                    not_readable.append(owner_path)
                elif owner is None or child is None:
                    unknown_paths.append((owner_path, child_path))
                else:
                    self._formats.setdefault(owner, {})[child] = format
            if unknown_paths:
                problems.append(
                    f"Unknown readable format paths {sorted(unknown_paths)}"
                )
            if not_readable:
                problems.append(
                    "Readable format owners that are not a StandardReadable "
                    f"{sorted(set(not_readable))}"
                )
        if problems:
            raise NameError("; ".join(problems))
        self._settings = Settings(device, {signals[k]: v for k, v in settings.items()})

    @property
    def settings(self) -> Settings[DeviceT]:
        """The signal values, as a new `Settings` of the Device."""
        return Settings(self.device, self._settings)

    @property
    def formats(self) -> ReadableFormats | None:
        """The readable formats, as a new `ReadableFormats` of the Device.

        `None` if the snapshot was given no formats.
        """
        if self._formats is None:
            return None
        return {owner: dict(formats) for owner, formats in self._formats.items()}
