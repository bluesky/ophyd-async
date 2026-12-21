# How to give a DeviceVector signals of its own

A [](#DeviceVector) holds a number of entries of one type, such as one file writer per process. When the container also has signals of its own, such as a chunk size that all the writers share, make it a [](#StandardReadable) as well. It then reports its own signals with the formats you give them, and each of its entries as [](#StandardReadableFormat.CHILD).

## Write the container

The container can be written in either of the two [styles of Device](../explanations/declarative-vs-procedural.md). In both, `StandardReadable` comes after the container type in the bases, and the container's own signals get a format as on any other `StandardReadable`.

::::{tab-set}
:sync-group: style

:::{tab-item} Declarative
:sync: declarative

Annotate the container's own signals with their format. The connector fills `writers` with a `Writer` for each entry it finds when it connects:

```python
from typing import Annotated as A

from ophyd_async.core import DeviceVector, SignalR, SignalRW, StandardReadable
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.fastcs.core import fastcs_connector


class Writer(StandardReadable):
    frames_written: A[SignalR[int], Format.HINTED_SIGNAL]


class Writers(DeviceVector[Writer], StandardReadable):
    chunk_size: A[SignalRW[int], Format.CONFIG_SIGNAL]


class MyDetector(StandardReadable):
    writers: A[Writers, Format.CHILD]

    def __init__(self, uri: str, name: str = ""):
        super().__init__(name=name, connector=fastcs_connector(uri, self))
```
:::

:::{tab-item} Procedural
:sync: procedural

Register the container's own signals with [](#StandardReadable.add_children_as_readables), before or after `super().__init__()`, and pass the entries to `super().__init__()`. Here the number of writers comes from an argument:

```python
from ophyd_async.core import (
    DeviceVector,
    StandardReadable,
    soft_signal_r_and_setter,
    soft_signal_rw,
)
from ophyd_async.core import StandardReadableFormat as Format


class Writer(StandardReadable):
    def __init__(self, name: str = ""):
        with self.add_children_as_readables(Format.HINTED_SIGNAL):
            self.frames_written, _ = soft_signal_r_and_setter(int)
        super().__init__(name=name)


class Writers(DeviceVector[Writer], StandardReadable):
    def __init__(self, num_writers: int, name: str = ""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.chunk_size = soft_signal_rw(int)
        super().__init__({i: Writer() for i in range(1, num_writers + 1)}, name=name)


class MyDetector(StandardReadable):
    def __init__(self, num_writers: int, name: str = ""):
        with self.add_children_as_readables():
            self.writers = Writers(num_writers)
        super().__init__(name=name)
```

Create the entries outside the `with` block, because inside it they would be registered one at a time, which raises `ValueError`.
:::

::::

## What the container reports

Both styles report the same. For a `MyDetector` named `det` with two writers, `det.read()` gives `det-writers-1-frames_written` and `det-writers-2-frames_written`, and `det.read_configuration()` gives `det-writers-chunk_size`. Reading `det.writers` on its own gives the same keys. The entries come after the container's own signals, in the container's order.

The container sets how its entries contribute, so two calls raise an error:

- [](#StandardReadable.set_readable_format) on one of its entries raises `ValueError`. Change the formats inside the entry instead.
- A parent giving the container a signal format such as `CONFIG_SIGNAL` raises `TypeError`, as the container can only be registered as `CHILD`.

A snapshot stores the formats of the container's own signals, as for any other `StandardReadable`, and no format for its entries.

A [](#DeviceMap) can be a `StandardReadable` in the same way, so its entries contribute as `CHILD`. It cannot have signals of its own, because attribute names next to the string keys of its entries would be confusing.
