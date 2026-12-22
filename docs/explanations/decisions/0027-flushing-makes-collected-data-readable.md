# 27. Flushing makes collected data readable

Date: 2026-12-18

## Status

Accepted

## Context

A data provider publishes stream datums for the collections its writer has counted
([ADR 0025](0025-data-logics-start-providers.md)). A consumer reads them from the HDF file
with SWMR while the scan runs, so a datum is only useful once its data has been flushed.
Until now a plan had no say in this. The provider pressed the writer's flush signal before
every collect, and each data logic set up its writer in its own way:

- The areaDetector data logic used the `NumFramesChunks` set on the IOC, and `FlushNow`
  as the flush signal.
- The PandA data logic wrote 0 to `DATA:FLUSH_PERIOD`. The PandA's client then flushes on
  every event loop turn, a busy spin, in both PandABlocks-ioc and fastcs-PandABlocks.
- The Odin data logic did nothing. odin-data writes each frame as one chunk and flushes it
  straight away.

odin-data and the PandA only count frames once they are flushed. areaDetector's
NDFileHDF5 counts a frame in `NumCaptured` when it reaches the HDF5 chunk cache, which
holds one chunk. It flushes images every `NumFramesFlush` frames, which cannot be fewer
than `NumFramesChunks`. NDAttribute datasets have their own chunk (`NDAttributeChunk`,
16384 values when `NumCapture` is 0) and are only flushed when it fills, or by `FlushNow`,
which flushes every dataset.

Issue #1309 wants an Xspress at 400 Hz to write 200 frames per chunk, so it flushes at
2 Hz. The requirement is a flush rate, so a writer needs the frame period, which step
scans know too. When HDF5 flushes a partly filled chunk it writes the whole chunk, and
again at every later flush until the chunk is full. An uncompressed chunk is rewritten in
place, which only costs I/O. A compressed chunk changes size, and under SWMR the old space
is never freed, so every partial flush makes the file bigger.

Chunk size also decides how fast a file reads at rest. NDAttribute chunks are interleaved
with the image chunks, so reading an attribute back costs a seek per chunk. An attribute
has one value per frame, so a 1,000,000 frame scan needs 5000 seeks at 200 values per
chunk, and 62 at 16384. The DLS GPFS block is 16 MiB.

Old ADCore, PandA and Odin releases are in use and must keep working.

## Decision

### `TriggerInfo.flush_period` is a target for how long data may stay unreadable

`flush_period` is how long the plan is willing to wait for collected data to become
readable. Writers size their chunks from it. The default, 0, means each collection is
readable as soon as it is written.

It is a target, not a guarantee: a writer flushes more often when a chunk sized from it
would be too large, and less often if it only flushes full chunks and triggers come
slower than planned. The guarantee is that a provider only publishes collections a SWMR
reader can already see. Where the writer's counter runs ahead of the flushed data, the
provider flushes before it publishes, and only when the counter has moved. We did not
flush on a timer, as Malcolm does every second, as that flushes when there is nothing to
publish.

### Data logics get the period of one collection

`start_provider` gets `flush_period` and the period of one collection,
`exposures_per_collection * (livetime + deadtime)`, not of one exposure: a writer after a
plugin that averages exposures sees one frame per collection. This is the shortest
period, so a chunk is sized for the fastest rate.

- For `EXTERNAL_LEVEL` the plan may set `livetime` and `deadtime` to the shortest gate
  period it expects. A trigger pattern with no regular period leaves them at 0, which
  means unknown and gives 1 frame per chunk.
- A `livetime` of 0 means "whatever is set on the detector". If
  `OPHYD_ASYNC_PRESERVE_DETECTOR_STATE=YES`, `prepare()` reads the real values back with
  `default_trigger_info()` after preparing the trigger logic, when the hardware holds
  them. This is opt-in for the same reason as the implicit prepare in `trigger()`: it
  reads hardware state. Otherwise the period is the deadtime alone.

### Chunks are sized from the flush period and a byte cap

```python
frames_per_flush = max(1, round(flush_period / collection_period))  # 1 if period is 0
frames_in_cap = max(1, max_chunk_bytes // frame_bytes)
frames_per_chunk = min(frames_per_flush, frames_in_cap)
```

`max_chunk_bytes` is an argument of the data logic, 16 MiB by default to match the GPFS
block. The flush follows the chunk: `NumFramesChunks` = `NumFramesFlush` =
`frames_per_chunk`. As the chunk cache holds one chunk, each full chunk is written once
however often it is flushed, so flushing later would only delay readers.

Chunking is chosen when the file opens, as ADCore refuses to change it while a file is
open. Later scans into the same file keep it.

### Compressed areaDetector images are one frame per chunk

A compressed chunk must never be flushed while partly filled, and `FlushNow` is pressed
for the NDAttributes whenever `NumCaptured` has moved, so compressed images use one frame
per chunk.

| Writer | Images | Small per-frame datasets | Flush |
|---|---|---|---|
| areaDetector, uncompressed | `frames_per_chunk` | `NDAttributeChunk` 16384 | at each chunk, and `FlushNow` when `NumCaptured` has moved |
| areaDetector, compressed | 1 frame per chunk | as above | as above |
| Odin | 1 frame per chunk | n/a | every frame, by odin-data |
| PandA | n/a | chunked by h5py | `flush_period`, 0.1 s when it is 0 |

We did not tie the attribute chunk to the flush. That would avoid `FlushNow`, but leave
thousands of small chunks in every file for good. Rewriting a part-full 128 KiB
uncompressed chunk at each collect costs less than reading those chunks back for the
rest of the file's life.

`FlushNow` also rewrites the part-full uncompressed image chunk, up to `max_chunk_bytes`.
A plan that collects about once per `flush_period` rewrites each chunk about once; one
that collects far more often pays for each extra collect. We did not ask ADCore to flush
the NDAttributes with the images instead. Without `FlushNow`, `NumCaptured` would run
ahead of the flushed data. The provider would then have to publish only whole chunks, and
still press `FlushNow` at the end of each scan. Only new IOCs would benefit.

### `calculate_chunking=False` leaves chunking to the IOC

An NDCodec plugin upstream of the HDF writer also compresses, but the writer only learns
about it from the first frame, and then refuses any chunk of more than one frame. Finding
the codec at prepare would mean following the plugin chain, which
[ADR 0023](0023-runtime-readable-format.md) rejected as too large.

So `ADHDFDataLogic` takes `calculate_chunking`, default `True`. With `False` the IOC's
chunking is kept and only `NumFramesFlush` is set. This is for frames compressed
upstream, and for any filesystem that needs a particular chunk layout, as chunking is
fixed in the file but the flush period can change for each scan. If `Compression` is not
`None` and the IOC's chunk holds more than one frame, prepare raises.

### Upstream fixes are needed before some of this

- PandABlocks-client should treat a flush period of 0 as "flush every batch". Until every
  deployed release does, ophyd-async writes 0.1 s in its place.
- fastcs-xspress sets the frames per chunk in the dataset definition but not in the
  Xspress plugin, and the two must match. Once it sets both, an Xspress data logic can
  size chunks as above, at most 4096 frames. Odin has no `FlushNow`, so a chunk is only
  readable once full.

## Consequences

- Plans that set nothing get 1 frame per chunk on areaDetector, as main did on a fresh
  IOC. An IOC with a tuned `NumFramesChunks` keeps it only with
  `calculate_chunking=False`. A plan that wants larger chunks sets `flush_period` and a
  period.
- A detector with an NDCodec plugin upstream of its HDF writer must pass
  `calculate_chunking=False`, or a `flush_period` above one frame makes the writer refuse
  every frame.
- The PandA no longer spins while it captures.
