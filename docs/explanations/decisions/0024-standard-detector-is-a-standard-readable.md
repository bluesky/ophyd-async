# 24. StandardDetector is a StandardReadable

Date: 2026-10-30

## Status

Accepted

## Context

[ADR 0012](0012-detector-rewrite.md) gave `StandardDetector` two mechanisms of its own for
step scans: `add_config_signals` for configuration signals, and the `prepare_single` data
logic tier with `ReadableDataProvider` for signals read once per event. Every other Device
does both by registering signals on a `StandardReadable`.
[ADR 0023](0023-runtime-readable-format.md) made that registry keyed by Device and
changeable at runtime, so a detector can use it too.

## Decision

### `StandardDetector` inherits `StandardReadable`

A detector registers its step-scan signals in the same way as any other Device. It does not
override `read()`, `describe()` or `hints`. Instead each verb calls a tuple of functions,
and the detector adds its own to the end, as `StandardFlyable` does with `_stage_funcs`.
Overriding the verbs would mean repeating the registered children's contributions in each
one, and the copies would drift apart. `add_config_signals` is kept as a deprecated
wrapper.

Trigger logics calculate deadtime from all of the detector's configuration signals instead
of naming the signals they need, because any signal that affects deadtime should be
recorded anyway. The signals come from the registry rather than from
`read_configuration()`, so read-only signals such as `ADBaseIO.model` are included.

`AreaDetector` registers its driver, but none of its plugins. To include a plugin in step
scans, call `set_readable_format(plugin, StandardReadableFormat.CHILD)`; to remove it
again, pass `None`. Each plugin can then be switched on and off separately, which the
reviewers of #1395 asked for.

### The `prepare_single` data logic tier is removed

Registering a signal on any Device now puts one value per event in `read()`, which is all
the `prepare_single` tier of [ADR 0012](0012-detector-rewrite.md) did. The tier and its
providers are deleted rather than kept as a second way to do the same thing. It was also
the weaker of the two: it dropped itself with a warning when a scan asked for more than one
collection.

## Consequences

- A detector's signals can be switched between techniques, stored and restored like any
  other Device's ([ADR 0023](0023-runtime-readable-format.md)).
- Any signal that affects deadtime must be registered as configuration.
- Out-of-tree `prepare_single` data logics must register their signals instead. There is no
  compatibility shim.
