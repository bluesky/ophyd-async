# 25. Data logics start a provider for each scan

Date: 2026-07-17

## Status

Accepted

## Context

[ADR 0012](0012-detector-rewrite.md) moved data production into `DetectorDataLogic`.
After [ADR 0024](0024-standard-detector-is-a-standard-readable.md) removed the
single-event tier, one tier was left: `prepare_unbounded`, which started writing and
returned a provider that published stream assets. It got only the datakey name, so a
writer could not size itself from the scan
([ADR 0027](0027-flushing-makes-collected-data-readable.md)).

## Decision

### One method starts the writer and describes it

A data logic inherits `UnboundedDataLogic`. Its one abstract method, `start_provider`,
starts the writer and returns a provider that describes what is written.

`start_provider` is given the scan's timing rather than the whole `TriggerInfo`, because
ADR 0012 hands each logic only what it needs. We rejected two ways of giving it a chunk
size: on a `TriggerInfo` subclass (as Malcolm did) and from the trigger logic. Both put a
data concern in the trigger path.

We did not split this into a describe step and a start step. The detector could then
choose providers before anything was written, but some sources cannot describe their
data until they write. Odin knows the frame shape only once its file processor runs, and
the PandA's `DATASETS` is empty until capture starts. So no two providers may make the
same datakey, rather than the detector choosing between them.

### `None` means "not this stage"

`start_provider` returns `None` when the logic has nothing to do in this stage, such as a
writer whose plugin is switched off. The detector does not warn about it (#1364), because
a detector may carry more logics than one scan uses. The areaDetector file writers gain
`always_enable` for this: `False`, the default, sits out a stage whose first `prepare()`
finds the plugin off; `True` switches it on, as the HDF writer always did before.

### A provider carries over to the next `prepare()`

The next `prepare()` of the same stage reuses a provider, so a step scan does not open a
new file for each point and a counting source is not restarted. The provider starts a new
`StreamResource` in the same file, because a run cannot refer to an earlier run's.

A provider carries over only if all of these hold:

- The name, `collections_per_event`, period and flush period are unchanged. They are
  baked into the `StreamResource`, and the file's chunking can only be set before
  capture starts.
- Every provider has written the same whole number of events. A `StreamDatum` indexes
  events in the file. If one file had a part event, or a frame another file lacks, the
  next run's events would point at the wrong frames.

Otherwise its logic is stopped and started again, so every provider counts afresh.

The first `prepare()` of a stage decides which logics serve it. A logic asked later would
count from 0 while a carried-over provider counts on.

### Progress counts from the end of `prepare()`

`prepare()` reads how many collections each provider has written once they are all
started, and progress counts from there. A logic that resets its counter does it in
`start_provider`, and waits until the counter reads 0, so `prepare()` never reads a stale
count.

## Consequences

- Out-of-tree data logics must be rewritten onto `start_provider`. There is no shim.
- A detector that relied on the HDF writer switching its plugin on must pass
  `always_enable=True`.
