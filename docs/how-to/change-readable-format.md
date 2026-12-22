# How to change what a Device reports at runtime

A [](#StandardReadable) decides what each child contributes to `read()`,
`read_configuration()` and `hints` from its [](#StandardReadableFormat).
[](#StandardReadable.set_readable_format) changes that on a live Device, like changing a
`Component`'s `kind` in ophyd v1.

## Changing one signal

A monochromator's energy might be scanned in one technique and held fixed in another:

```python
from ophyd_async.core import StandardReadableFormat as Format

# Scanning: energy is a hinted read
mono.set_readable_format(mono.energy, Format.HINTED_SIGNAL)

# Fixed: energy is configuration, recorded once per run
mono.set_readable_format(mono.energy, Format.CONFIG_SIGNAL)

# Not reported at all
mono.set_readable_format(mono.energy, None)
```

[](#StandardReadable.get_readable_formats) yields each registered child with its format:

```python
for child, format in mono.get_readable_formats():
    print(child.name, format)
```

Pass `include_removed=True` to also get `(child, None)` for each child registered at
construction that has since been removed.

```{note}
Change formats **between runs**, not inside one, or `describe()` and `read()` will disagree
with the descriptor emitted at the start of the run. Change them while the Device is unstaged: a
change while it is staged leaves the signal monitored after `unstage()`.
```

## Putting it back

[](#StandardReadable.reset_readable_formats) undoes every runtime change, back to the
formats the class declared. It resets the Device it is called on and every
[](#StandardReadable) below it, including those inside a [](#DeviceVector), a [](#DeviceMap)
or a plain [](#Device), and also discards formats loaded from a snapshot:

```python
mono.reset_readable_formats()  # mono and every StandardReadable below it
```

## Opting a detector plugin in

A [](#StandardDetector) is a [](#StandardReadable), so the same call works on one. An
areaDetector carries more plugins than are wired into its chain, so none is registered
automatically: opt in the ones producing meaningful values.

```python
det.set_readable_format(det.stats.total, Format.HINTED_UNCACHED_SIGNAL)
```

Data from a [](#DetectorDataLogic) is added on top, so a detector can write a file and
report a plugin scalar in a step scan.

```{seealso}
[](./store-and-retrieve.md) to save formats with signal values and load them back, and
[](../explanations/decisions/0023-runtime-readable-format.md) for the design.
```
