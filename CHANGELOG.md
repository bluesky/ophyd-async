# Changelog

## Unreleased

### Breaking changes

- `ContAcqDetector` no longer takes `cb_suffix`. Pass the circular buffer plugin in `plugins` instead, such as `plugins={"cb": NDCircularBuffIO(prefix + "CB1:")}`. The `NDCircularBuffIO` called `"cb"` gates acquisition, or failing that the first `NDCircularBuffIO`, with a warning.
- `StandardDetector` is now a `StandardReadable`: register the signals it reads or reports as configuration with `set_readable_format()`. `add_config_signals()` is deprecated, and a detector with no hinted fields reports `hints` as `{}`.
- `DetectorTriggerLogic.config_sigs()` is removed, and a subclass defining it raises `TypeError`: `get_deadtime()` is given every configuration signal of the detector, so register a signal it needs as `CONFIG_SIGNAL`.
- The `prepare_single` data logic tier is removed, with `ReadableDataProvider`, `SignalDataProvider` and `adcore.PluginSignalDataLogic`: register a plugin scalar such as `NDStatsIO.total` as `HINTED_SIGNAL` instead.
- The areaDetector driver and plugin classes declare their own read and configuration signals, so a plugin registered as a `CHILD` of an `AreaDetector` adds them to `read()` and `read_configuration()`.
- `ADAcquireLogic` sets `WaitForPlugins` at `stage()`, from its new `wait_for_plugins` argument (default on), rather than `AreaDetector` hiding it.
- areaDetector detectors no longer take `proc_suffix`, and `plugins_with_proc` is replaced by `find_proc_plugin`. Pass the process plugin in `plugins` instead, such as `plugins={"proc": NDProcessIO(prefix + "PROC:")}`, which also lets it be an `NDProcessWithTIFFIO`. The `NDProcessIO` called `"proc"` is used to filter exposures into collections, or failing that the first `NDProcessIO`, with a warning.
- `MotorPrepareCtx`, `PmacPrepareCtx` and `SimMotorPrepareCtx` are renamed `_MotorPrepareCtx`, `_PmacPrepareCtx` and `_SimMotorPrepareCtx`, as they are private to their logic and not public API. A subclass overriding `prepare_to_fly` or `fly` can leave `previous_ctx` and `ctx` unannotated to inherit their types.
- `walk_config_signals()` is removed: use `walk_readable_formats(device, [StandardReadableFormat.CONFIG_SIGNAL])`, whose keys are Devices (for dotted paths, filter `walk_devices()` by them). The `only_config` settings plans now cover only the readable tree, so a `StandardReadable` that is not registered with its parent contributes no configuration signals.
- `StandardDetector` is now a `StandardFlyable` whose `logic` is a `DetectorLogic` holding the trigger, acquire and data logics (see ADR 0026): build it in a `logic` `@cached_property` rather than passing logics to `__init__()`. `add_detector_logics()` is removed; use `DetectorLogic.with_device()` for an ad-hoc detector.
- `DetectorAcquireLogic.start_acquiring()` and `wait_for_idle()` become one `acquire()`, an async generator that starts acquiring, yields once armed, then waits until idle. It must clean up what it started if it is closed at its `yield`.
- A data logic inherits `UnboundedDataLogic` and implements one `start_provider()`, replacing `prepare_unbounded()` (see ADR 0025). `prepare()` raises if two serving data logics make the same datakey.
- `DataProvider`, the new base of `StreamableDataProvider`, has an abstract `start_new_resources(origin)`. `make_stream_docs(collections_written, collections_per_event)` becomes `make_stream_docs(index)` and `make_datakeys(collections_per_event)` becomes `make_datakeys()`. `StreamResourceDataProvider` also takes `collections_per_event`, and loses `last_emitted`.
- A registered signal with the same name as a datakey a serving data provider makes is left out of `read()` and `describe()`, so the provider's data replaces it.
- `StandardDetector.events_to_kickoff` is removed: `kickoff()` requests the whole prepared scan, and a second `kickoff()` needs a new `prepare()` (see ADR 0026).
- `kickoff()` during or after a `StandardDetector.trigger()` raises `TransitionError`. After a failed `trigger()`, `unstage()` and `stage()` the detector before using it again.
- `TriggerInfo.number_of_events` must be positive.
- `TriggerInfo.collection_timeout` defaults to `None`, meaning one collection period plus `DEFAULT_TIMEOUT`, worked out at `prepare()`: code that read the computed default from a `TriggerInfo` gets `None`.
- `adcore.ADWriterFactory` factories take `always_enable`, default `False`: a plugin whose `EnableCallbacks` is off at the first `prepare()` sits out until the next `stage()`. Pass `always_enable=True` to keep the HDF writer always on.
- A flyer cannot be prepared again until its fly (or a detector's `trigger()`) has completed.
- `adcore.ADHDFDataLogic` sets `NumFramesChunks`, `NumFramesFlush` and `NDAttributeChunk`, with 1 frame per chunk by default (see ADR 0027): an IOC with tuned values keeps them only with `calculate_chunking=False`.
- A detector with an NDCodec plugin upstream of its HDF writer must pass `calculate_chunking=False` to `ADHDFDataLogic`, and set the IOC to 1 frame per chunk.
- `PandaHDFDataLogic` writes 0.1 s instead of 0 to `DATA:FLUSH_PERIOD` when `TriggerInfo.flush_period` is 0.

### Migrating detectors

These names are removed with no deprecation period:

- `adcore.PluginSignalDataLogic`: register the plugin signal on the detector. `ADAcquireLogic` already sets `WaitForPlugins`, which the data logic used to do.

  ```python
  # old
  det.add_detector_logics(PluginSignalDataLogic(det.driver, det.stats.total))
  # new
  det.set_readable_format(det.stats.total, StandardReadableFormat.HINTED_UNCACHED_SIGNAL)
  ```

  For the old `hinted=False`, use `UNCACHED_SIGNAL`.
- `SignalDataProvider` and `ReadableDataProvider`, with `DetectorDataLogic.prepare_single()`: a data logic that returned one from `prepare_single()` is deleted, and the signals it read are registered on the detector as above.
- `DetectorTriggerLogic.config_sigs()`: delete the method and register each signal it returned as configuration, on the detector or on the child that declares it. `get_deadtime()` still looks them up by signal.

  ```python
  # old
  class MyTriggerLogic(DetectorTriggerLogic):
      def config_sigs(self) -> set[SignalR]:
          return {self.driver.model}

  # new: declare it on the driver IO class...
  model: A[SignalR[str], PvSuffix("Model_RBV"), StandardReadableFormat.CONFIG_SIGNAL]
  # ...or register it on the detector
  det.set_readable_format(det.driver.model, StandardReadableFormat.CONFIG_SIGNAL)
  ```

### Added

- `walk_devices(device, include_root=True)` also returns the root device under the path `""` if it is an instance of `match`, and with `recurse_on_match=False` stops there.
- `ReadFormat` and `SignalFormat` name the `StandardReadableFormat`s that put a signal in `read()`, and that register a signal rather than a `CHILD` Device, as `Literal`s for type hints.
- `walk_readable_formats(device, match, recurse_on_match)` returns the Devices below a Device in its readable tree whose format is in `match`, with their formats, following `CHILD` entries. With `recurse_on_match=False` it does not look below a matching `CHILD`, so `match=[StandardReadableFormat.CHILD]` finds the nearest readable children.
- A `DeviceVector` or `DeviceMap` subclass that is also a `StandardReadable`, such as `class Writers(DeviceVector[Writer], StandardReadable)`, contributes each of its entries as `CHILD` after its own registered children, including entries a connector adds at connect. `set_readable_format()` on one of its entries raises `ValueError`, and a signal format for the container raises `TypeError`.
- `NDProcessWithTIFFIO`, an `NDProcessIO` with the `NDFileTIFFIO` the IOC loads at `TIFF:` to read background and flat field files, as `tiff`.
- `UnboundedDataLogic`, `DetectorLogic` and `DataProvider` in `ophyd_async.core`.
- `TriggerInfo.flush_period`, the seconds between flushes of the data being written. `ADHDFDataLogic` sizes its HDF chunks from it (#1309).
- A `StandardDetector` with no data logic can be kicked off.

### Changed

- `prepare_filter`, and so an areaDetector's `prepare()`, only disables filtering on the process plugin for 1 exposure per collection, rather than enabling it with a filter of 1, so the plugin passes every frame through without the overhead of filtering. This also turns off a filter an earlier `prepare()` enabled for more exposures.
- `read_background_tiff_seq` and `read_flat_field_tiff_seq` move from `NDProcessIO` to `NDProcessWithTIFFIO`, as they do nothing without a TIFF plugin. `NDProcessIO` has no `tiff` child unless given the deprecated `tiff_suffix`.

### Deprecated

- `NDProcessIO(tiff_suffix=...)`: use `NDProcessWithTIFFIO` instead.
- `TriggerInfo.exposure_timeout`: it has no effect, use `collection_timeout`.

### Fixed

- With `OPHYD_ASYNC_PRESERVE_DETECTOR_STATE=YES` and a `livetime` of 0, the default `collection_timeout` allows for the exposure set on the hardware, instead of giving up after `DEFAULT_TIMEOUT`.
- A `DeviceVector` or `DeviceMap` subclass can add children before calling `super().__init__()`.
- A connector finds the entry type of a `DeviceVector` or `DeviceMap` subclass whose base is a generic subclass, such as `class Lasers(MyVector[Laser])`.
- `unstage()` now cancels a running `StandardDetector.trigger()`, and closes an acquisition that an externally triggered `prepare()` armed and nothing ran.
- A data provider carried over to the next `prepare()` no longer includes collections written before it in its first stream datum.

## [0.23.0] - 2026-12-11

### Breaking changes

- The `subscribe` alias on `SignalR` and `StandardMovable` is removed; call `subscribe_reading` instead.
- `StandardReadable` keeps one format per child, so registering a child again replaces its format. A subclass that added to the private `_describe_config_funcs`, `_read_config_funcs` or `_has_hints` adds a hook to `_describe_configuration_funcs`, `_read_configuration_funcs` or `_hints_funcs` instead.
- The deprecated `ConfigSignal` and `HintedSignal` are removed: use `StandardReadableFormat.CONFIG_SIGNAL` or `HINTED_SIGNAL`.
- `walk_config_signals()` is no longer async: call it without `await`. It finds the signals that any `StandardReadable` in the tree marks as `CONFIG_SIGNAL`, not those in `read_configuration()`, so a `Configurable` that is not a `StandardReadable` contributes nothing and a signal outside the tree is left out.

### Added

- `walk_devices(device, match, recurse_on_match)` returns only the Devices that are instances of `match`, which defaults to `Device`. With `recurse_on_match=False` it does not look below a match, so `walk_devices(device, match=StandardReadable, recurse_on_match=False)` finds the nearest `StandardReadable`s.
- `StandardReadable.set_readable_format()` changes what a child contributes to `read()`, `read_configuration()` and `hints` at runtime, like `Kind` in ophyd v1, and replaces the now deprecated `add_readables()`. `reset_readable_formats()` undoes these changes on a Device and every `StandardReadable` below it. `store_snapshot()` and `retrieve_snapshot()` save and restore every readable format, with the signal values, as a `DeviceSnapshot`, which resolves its paths against the Device when it is made. The `apply_snapshot()` plan applies one: `apply_readable_formats()` resets every `StandardReadable` in the tree to its construction defaults and sets the stored formats, then the settings are applied, or with `only_config=True` only those of configuration signals. A snapshot stores a child that was registered at construction and then removed as `null`, and leaves a child registered outside its owner out, so a snapshot stored before a child existed loads into a newer Device and keeps its default for it. `set_readable_format()` raises `TypeError` for a format that is not a `StandardReadableFormat` or `None`, and warns after construction if the child is not within the Device, as its format will not be stored.
- `EigerDetectorIO.hv_reset` triggers an HV reset and waits up to `hv_reset_duration` plus `DEFAULT_TIMEOUT` for it to finish.
- `set_mock_units()` accepts `None` to give a mock signal no units.
- `AravisDetector` and `VimbaDetector` take a `trigger_source` argument, defaulting to `Line1`, so an external trigger can come from another camera input line. `AravisDetector` accepts any string, as the cameras support different sources.

### Deprecated

- `walk_rw_signals()`: use `walk_devices(device, match=SignalRW)`.
- `StandardReadable.add_readables()`: use `set_readable_format()` on each device.
- `store_settings()` and `retrieve_settings()`: use `store_snapshot()`, and `(yield from retrieve_snapshot(...)).settings`. They now delegate to the snapshot plans, so `store_settings()` writes the new layout, with top level `version`, `settings` and `formats` keys, which older releases' `retrieve_settings()` cannot read. `retrieve_settings()` reads files of either layout and ignores their formats. dodal's `save_panda.py` and `load_panda_yaml.py` still use them.

### Changed

- `walk_devices()` no longer takes `path_prefix`, which was for internal use.
- Requires `bluesky>=1.16` and `aioca>=2.0` (with the `ca` extra), replacing the pre-release lower bounds, and `scanspec<2`, as scanspec 2.0 removes the API ophyd-async uses.
- `DeviceMap` raises `ValueError` for a key containing `.` or `:`, as the path of a child must stay unique and splittable.
- A `DeviceVector` or `DeviceMap` registered with a `StandardReadable` is contributed to `read()`, `read_configuration()` and `hints` each time they are called, so entries added when it connects take its readable format. A container that is itself readable or configurable is kept as one child rather than expanded.
- The `prescale_units` signal of the PandA `SeqBlock` is optional, as newer PandA servers drop it and fix `prescale` in seconds. The seq table fly logic sets the prescale in microseconds for older servers and in seconds for newer ones.

### Fixed

- `init_devices()` no longer keeps the local variables of the function that called it alive after that function returns.

### Fixed

- `Motor` limit errors no longer show `None` as the units of a motor without units, and give the units of the upper dial limit.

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
- Renamed `SimMotorMoveLogic` to `SimMotorLogic`.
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
