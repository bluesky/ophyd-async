# How to store and retrieve device settings

Ophyd-async has the functionality to easily store the current values of all of a [](#Device)'s [](#SignalRW)s in a fully customisable format, and to load that state to the Device during a [Bluesky plan](inv:bluesky#plans). For a plan which requires a Device to be in, or close to a known state, we can, before running an experiment plan:
1. Manually configure the Device to get it to the state which you want it be loaded to. This is done before running any experiment plans.
2. Use ophyd-async's [](#store_snapshot) plan to save this state.

Then, within the experiment plan:

3. Use [](#retrieve_snapshot) and [](#apply_snapshot) to set the Device back to its saved state.
4. Use [standard Bluesky plan stubs](inv:bluesky#stub_plans) to change any SignalRW which vary from the loaded state and which may change each run.

## Saving a device (steps 1-2)

Step 1 in the above can be done in whatever way is most convenient for that [](#Device), for example through a synoptic screen or a web GUI.

For step two, we first need to decide the desired format of the stored data and use an appropriate [](#SettingsProvider), which specifies how to store and retrieve [](#Settings). A common way to store Settings is in the form of a yaml file which maps every [](#SignalRW) of a device to its value at the time of saving. For this, a [](#YamlSettingsProvider) is provided already. For storing Settings in other ways, you will need to implement your own SettingsProvider. Finally, we can manually trigger the [](#store_snapshot) plan stub on our device.

For example, running
```
provider = YamlSettingsProvider("directory_to_save_yaml_to")
RE(store_snapshot(provider, "yaml_file_name", panda1))
```
using the [RunEngine](#bluesky.run_engine.RunEngine) with a connected PandA will output a yaml file mapping all of that PandA's SignalRWs to its values at the time of saving.

## Loading a device to its stored state (step 3)
To set a device to the state we saved it to in step 2, we need to use the [](#retrieve_snapshot) plan stub, using the same [](#SettingsProvider) and [](#Device) which were used in step 2. When using this with the YamlSettingsProvider, this will convert the saved yaml file into a [](#DeviceSnapshot) which is tied to the relevant device. Then use the [](#apply_snapshot) plan stub to restore the readable formats and set the SignalRWs on the connected device.

[](#DeviceSnapshot.settings) gives a [](#Settings) of the signal values, resolved against the Device, and [](#DeviceSnapshot.formats) gives the readable formats (see below). Each access gives a new copy. The paths are resolved when the snapshot is made, so a path in the file that no longer names anything in the Device raises a `NameError` from [](#retrieve_snapshot), before anything is written, and a format that is not a `StandardReadableFormat` raises a `ValueError`.

Some devices require extra logic when applying settings. For example, the PandA needs to set all its PVs with suffix "_units" before all its other PVs. A plan stub which includes this extra bit of logic is included for the PandA: [](#apply_panda_settings).

Continuing from the previous example, we can load the PandA by running
```
def load_panda(panda1: HDFPanda):
    provider = YamlSettingsProvider("directory_to_save_yaml_to")
    snapshot = yield from retrieve_snapshot(provider, "yaml_file_name", panda1)
    yield from apply_snapshot(snapshot, apply_settings_plan=apply_panda_settings)
```

In the situation where the time taken to read a set of SignalRWs of a Device is less than the time taken to set those signals, the [](#apply_settings_if_different) stub should be used instead. This will take the SignalRWs included in the Settings, read them from the connected Device, and set those that differ from the stored value:

```
def load_panda(panda1: HDFPanda):
    provider = YamlSettingsProvider("directory_to_save_yaml_to")
    snapshot = yield from retrieve_snapshot(provider, "yaml_file_name", panda1)
    yield from apply_settings_if_different(snapshot.settings, apply_panda_settings)
```

## Storing readable formats too

[](#store_snapshot) also records the readable format of every child registered with each [](#StandardReadable) in the Device (see [](./change-readable-format.md)), and [](#apply_readable_formats) restores them. The signal values go under `settings`, and the formats under `formats` as `owner:child`, where `owner` is the path of the [](#StandardReadable) that owns the child, and `child` is the child's path from that owner. The `owner:` is left out when the Device you stored is the owner:

```yaml
version: 1
settings:
  energy: 7.0
  mirror.pitch: 1.0
  temperature: 20.0
formats:
  energy: HINTED_SIGNAL
  mirror: CHILD
  temperature: null
  mirror:pitch: CONFIG_SIGNAL
```

Every format is stored, not only those changed since construction, so applying a snapshot gives the same formats even if the class defaults have changed since it was stored. A child that was registered at construction and has since been removed is stored as `null`, such as `temperature` above.

[](#apply_readable_formats) first puts every [](#StandardReadable) in the tree back to the formats it was constructed with, then sets each stored format, so `null` removes the child. It applies a full set of formats, not a merge: a child or a whole [](#StandardReadable) that the file does not mention keeps its construction default. This is what lets a snapshot stored before a child existed load into a newer Device.

A child registered from outside its owner has no path to store it against, so it is not stored. If it is registered in the owner's `__init__` its format is restored by the reset. Changing its format later gives a warning when you set it, and the change is not stored. With `only_config=True`, [](#store_snapshot) stores only the configuration values but still stores every format, and [](#apply_snapshot) applies only the stored values of the configuration signals of the Device once its formats are applied. The configuration signals are those that any [](#StandardReadable) in the Device tree marks as `CONFIG_SIGNAL`, whether or not that `StandardReadable` is itself a readable of its parent, so they are always a subset of the signals stored without `only_config`. A signal outside the tree is left to the tree that owns it.

A file with no `version`, stored before readable formats were, holds only signal values. It still loads, and its `snapshot.formats` is `None`, which [](#apply_readable_formats) takes as "leave the formats alone".
