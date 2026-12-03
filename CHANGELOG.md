# Changelog

## Unreleased

### Breaking changes

- `StandardReadable` keeps one format per child, so registering a child again replaces its format. A subclass that added to the private `_describe_config_funcs`, `_read_config_funcs` or `_has_hints` adds a hook to `_describe_configuration_funcs`, `_read_configuration_funcs` or `_hints_funcs` instead.
- The deprecated `ConfigSignal` and `HintedSignal` are removed: use `StandardReadableFormat.CONFIG_SIGNAL` or `HINTED_SIGNAL`.

### Added

- `walk_devices(device, match, recurse_on_match)` returns only the Devices that are instances of `match`, which defaults to `Device`. With `recurse_on_match=False` it does not look below a match, so `walk_devices(device, match=StandardReadable, recurse_on_match=False)` finds the nearest `StandardReadable`s.
- `StandardReadable.set_readable_format()` changes what a child contributes to `read()`, `read_configuration()` and `hints` at runtime, like `Kind` in ophyd v1, and replaces the now deprecated `add_readables()`. `reset_readable_formats()` undoes these changes on a Device and every `StandardReadable` below it. `store_snapshot()` and `retrieve_snapshot()` save and restore every readable format, with the signal values, as a `DeviceSnapshot`, which resolves its paths against the Device when it is made. Apply one with `apply_settings(snapshot.settings)` then `apply_readable_formats(snapshot.device, snapshot.formats)`, which resets every `StandardReadable` in the tree to its construction defaults before setting the stored formats. A snapshot stores a child that was registered at construction and then removed as `null`, and leaves a child registered outside its owner out, so a snapshot stored before a child existed loads into a newer Device and keeps its default for it. `set_readable_format()` raises `TypeError` for a format that is not a `StandardReadableFormat` or `None`, and warns after construction if the child is not within the Device, as its format will not be stored.

### Deprecated

- `walk_rw_signals()`: use `walk_devices(device, match=SignalRW)`.
- `StandardReadable.add_readables()`: use `set_readable_format()` on each device.
- `store_settings()` and `retrieve_settings()`: use `store_snapshot()`, and `(yield from retrieve_snapshot(...)).settings`. They now delegate to the snapshot plans, so `store_settings()` writes the new layout, with top level `version`, `settings` and `formats` keys, which older releases' `retrieve_settings()` cannot read. `retrieve_settings()` reads files of either layout, ignores their formats, and ignores `only_config`. dodal's `save_panda.py` and `load_panda_yaml.py` still use them.

### Changed

- `walk_devices()` no longer takes `path_prefix`, which was for internal use.
- `DeviceMap` raises `ValueError` for a key containing `.` or `:`, as the path of a child must stay unique and splittable.

## [0.22.0] - 2026-12-01

### Breaking changes

- `StandardMovable.movable_logic` and `StandardFlyable.flyable_logic` are replaced by one `logic` property. A Device that moves and flies has one logic inheriting both `MovableLogic` and `FlyableLogic`; for an ephemeral flyer use `FlyableLogic.with_device()`.
- `FlyableLogic` hooks are replaced (defining an old one raises `TypeError` naming its replacement):
  - `on_prepare(value)` becomes `prepare_to_fly(name, value, previous_ctx)`, an async generator yielding its context first.
  - `on_kickoff(ctx)` and `on_complete(ctx)` become one `fly(ctx)`, an async generator yielding `KICKED_OFF` once up to speed.
  - `stop()` becomes `ensure_stopped()`, which must wait until the hardware has stopped, and `on_stage()` becomes `ensure_ready()`.
- `MovableLogic.stop()` becomes `ensure_stopped()`; the old name warns.
- A flyer, including `SimMotor`, must be staged before `prepare()`; a verb called out of order raises `TransitionError`. Wrap `bp.fly` in `bpp.stage_wrapper`.
- Staging an already-staged Standard device raises `TransitionError`.
- A `set()` ended by `stop()` or a new `set()` raises `StoppedError`.
- Renamed `MotorFlyCtx` to `MotorPrepareCtx`, `PmacFlyCtx`/`PmacPrepareContext` to `PmacPrepareCtx`, and `SimMotorMoveLogic` to `SimMotorLogic`.
- `Motor.unstage()` always writes `.STOP` and waits for `.DMOV`.

### Added

- `watch_readback()` reports move progress from a `FlyableLogic` hook; `SimMotor.prepare()` and `complete()` now report progress.

### Fixed

- `unstage()` cancels a running `prepare()` or fly, so nothing it started is left running.
- A failed or cancelled `prepare()` stops the move to the run-up start.

## [0.21.6] - 2026-11-30

### Added

- `cancel_and_wait()` cancels tasks and waits for all of them to end.
- `plugins_with_proc()` adds the process plugin to a detector's `plugins`; `"proc"` is now reserved, pass `proc_suffix` instead.

### Changed

- Breaking: `WatchableAsyncStatus` accepts only async generators.

### Fixed

- `add_children_as_readables()` keeps declaration order, so `hints`, `read()` and `describe()` no longer vary between runs.
