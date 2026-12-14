# 23. Make readable format a runtime setting keyed by Device

Date: 2026-08-18

## Status

Accepted

## Context

In ophyd v1 a `Component`'s `kind` could be changed at runtime, so one Device could serve
several techniques: a monochromator's energy is configuration for one and a hinted read for
another. `StandardReadable` could not do this, as `add_readables` appended bound methods to
tuples that did not record which device each came from. The same is needed to opt an
areaDetector plugin in after construction, rather than registering every plugin a detector
carries.

## Decision

### The registry is a dict keyed by device, with defaults sealed after construction

`StandardReadable` maps each registered child to its format, and the verbs read it on every
call. `Device` has no `__eq__`, so this is identity keying. A tuple of pairs made
construction O(n²). The `ConfigSignal` and `HintedSignal` markers are removed: they compared
equal to their target, which only worked while matching happened at registration.

Formats stay mutable, as ophyd v1 users rely on that, but `reset_readable_formats` returns a
Device and every `StandardReadable` below it to the formats it was constructed with. Formats
come from annotations and from registration before and after `super().__init__()`, so a
metaclass `__call__`, the only point after all three, seals them.

A change applies between runs: within one, `describe()` would disagree with the descriptor
emitted at its start. A Device cannot see run boundaries, so this is documented, not
enforced.

### Every format is stored next to the values

```yaml
version: 1
settings:
  energy: 7.0
formats:
  energy: HINTED_SIGNAL
  mirror:pitch: CONFIG_SIGNAL
  temperature: null
```

- **Every format, not the changes from the defaults**, so the file shows what the Device
  reports, and gives the same result on every release and beamline.
- **Applying resets to the construction defaults, then sets what is stored.** A merge with
  no reset would leave a plugin opted in by an earlier technique registered. Removing
  everything the file does not list would make a file stored before a child existed remove
  that child. So a removed child is stored as `null`, and a missing key keeps its default.
- **Keyed `owner:child`**, where `owner` is the path of the `StandardReadable` holding the
  registration and `child` the path from it. One child can be registered on two owners, and
  an owner can register a nested child such as `driver.acquire_time`. A mapping nested per
  owner was rejected: a `StandardReadable` child is both an entry in its parent's registry
  and the owner of its own, and one key cannot hold both. A root owner has no prefix, which
  avoids PyYAML's `? ''` form for an empty key. `DeviceMap` keys may not contain `.` or `:`,
  so a path never does.
- **A readable outside its owner's tree is allowed, but not stored**: dodal borrows signals
  from sibling devices through a `Reference`. It has no path from its owner, but a format set
  in `__init__` is a default and returns with the reset. A later change warns in
  `set_readable_format`, as it will not be stored.
- **`version`** tells the layouts apart. A file without it predates stored formats: it is
  read as values only and leaves formats alone.
- The device type is not stored: nothing would act on a mismatch, and it would expose
  private module paths.

### Formats live in a DeviceSnapshot, not in Settings

Putting formats in `Settings` made `|`, `partition` and `apply_settings_if_different` need
rules for them. A `DeviceSnapshot` is instead a Device plus its values and formats by path,
resolved when it is built, so a stale path raises one `NameError` before anything is
written. Values are applied before formats, so a failed write leaves formats untouched.
`store_settings` and `retrieve_settings` are deprecated and delegate to the snapshot plans.

## Consequences

- A Device can switch, save and restore techniques at runtime.
- `add_readables` is deprecated in favour of `set_readable_format`.
- A stored file no longer follows a later change to a class default: it has to be stored
  again.
- The format of a readable outside its owner's tree is not stored, and changing it after
  construction warns.
