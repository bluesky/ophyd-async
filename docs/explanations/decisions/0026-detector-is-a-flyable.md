# 26. StandardDetector is a StandardFlyable

Date: 2026-08-28

## Status

Accepted

## Context

`StandardDetector` implemented `prepare`, `kickoff` and `complete` itself, and passed its
own state between them. `StandardFlyable` already does this for every other flyer, with a
state machine that sets the order of the verbs
([ADR 0022](0022-fly-generator-and-ensure-stopped.md)). The detector instead checked in
each verb that an earlier verb had left a context, and changes to the flyer did not reach
it.

`StandardFlyable` needs one `FlyableLogic` in its `logic` property
([ADR 0021](0021-single-logic-property.md)). A detector had three logic objects, added by
`add_detector_logics()`.

## Decision

### One `DetectorLogic` holds the trigger, acquire and data logics

`logic` returns a `DetectorLogic`, and the work of a scan moves into it: preparing the
trigger logic, starting the data providers, arming and waiting. It is a plain class
with no reference back to its Device, as [ADR 0017](0017-standard-movable.md) requires.
`DetectorLogic(trigger=..., acquire=..., data=...)` takes each logic by keyword, and an
object fills only the role it is passed as, even if its class could fill another.

- `add_detector_logics()` is removed, not kept as a forwarder. A detector's logics are
  fixed for its lifetime, and one way to wire them is enough.
- `StandardDetector.__init__` takes no logic arguments, as they would get in the way of
  multiple inheritance. Assigning `self.logic` in `__init__` does not work either:
  `logic` is an `abstract_cached_property`, and `ABCMeta` refuses the class before
  `__init__` runs. `DetectorLogic.with_device()` makes an ad-hoc detector.
- Datakeys start with the Device's name, which exists only once `init_devices` calls
  `set_name`. So `StandardFlyable` passes the name to `prepare_to_fly`.

### A provider's datakey replaces a registered signal of the same name

A value can be both a registered signal and written by a data logic. For example, the HDF
writer can write an areaDetector plugin's scalar as an NDAttribute. The two cannot both
be kept under one name: a stream's datakeys are unique, and each is either in the events
or in a stream resource. So while the detector is prepared, the registered signal is left
out of `read()` and `describe()`, even if it is registered on a child `StandardReadable`.
It keeps its hint, because the replacement has the same name.

The datakey must have the signal's dtype and shape, or that shape with a leading
`collections_per_event` dimension. Otherwise `describe()` raises `ValueError`: two
different things share a name, and one must be renamed.

### The detector flies with one `fly()` generator

`FlyableLogic.fly` is one async generator
([ADR 0022](0022-fly-generator-and-ensure-stopped.md)). It reports the events written
since `prepare()`, out of those requested. `unstage()` cancels it, so the detector needs
no stop logic beyond `ensure_stopped()`.

A fly scan publishes only what the data logics make. Registered signals appear only in
`read()`, which a step scan calls after `trigger()`.

### An acquisition is a generator too

`start_acquiring()` and `wait_for_idle()` had to keep on the logic object what the first
one started, and a cancel between them left it running. One async generator,
`acquire()`, replaces them. It owns what it starts, and closing it at its `yield` ends the
acquisition.

- An externally triggered detector arms in `prepare()`, so it is waiting for its trigger
  before `kickoff()`. The context holds the armed `acquire()` until `fly` or `trigger()`
  takes it. The detector cannot be prepared again before then, so nothing replaces it.
- If it is still armed at `unstage()`, it is closed then, not at garbage collection.
  Stopping the detector stays the job of `ensure_stopped()`.
- `ADAcquireLogic` writes `WaitForPlugins` at every `stage()`. Without it a step scan can
  silently read the plugin scalars of the previous frame.

### One kickoff per prepare

The detector used to be prepared for N events and kicked off a few at a time, through
`events_to_kickoff`. Nothing in ophyd-async set it, so it is removed. `kickoff()` starts
the whole scan, as for every other flyer. A detector with no data logic is still a valid
flyer for its triggering.

### One context per prepare, kept until the next `stage()`

`prepare_to_fly` makes one `DetectorCtx` and `fly` uses it. What exists only once the
detector is flying lives inside `fly`, so no field waits for kickoff as `| None`. The
logic holds no state: the next `prepare()` gets the last context as `previous_ctx`, which
is how providers carry over ([ADR 0025](0025-data-logics-start-providers.md)). The trigger
logic is not prepared again at each step point.

- `stage()` forgets the context. A failed `prepare()` needs `unstage()` and `stage()`, so
  the retry is a first prepare and starts every data logic again.
- The context outlives `complete()`, so `collect_while_completing` can still collect, and
  `describe()` and the collect verbs still work after a failed fly.
- In a step scan, a collect publishes up to the point that `trigger()` waited for. It
  does not read the counter again, so it publishes exactly what `trigger()` saw.

`trigger()` runs in a `TRIGGERING` state, so `unstage()` cancels it and `kickoff()`
cannot overlap it. If nothing is prepared, it prepares first.

## Consequences

- A verb called out of order raises `TransitionError`, naming the states it may start
  from, rather than `Prepare not run`. `read()` before a `trigger()` raises rather than
  return nothing.
- `StandardDetector` overrides none of the flyer's verbs, so changes to the flyer reach
  detectors too. It adds hooks to the tuples of
  [ADR 0024](0024-standard-detector-is-a-standard-readable.md). There are new ones for
  the replaced datakeys and for `unstage()`. When mix-ins share a Device, an overridden
  verb can shadow another through the MRO, but hooks in a list cannot.
