(implementing-devices)=
# Implementing Devices

In [](./using-devices.md) we learned how to instantiate some existing ophyd-async Devices. These Devices were ophyd level simulations, so did not talk to any underlying control system. In this tutorial we will instantiate some demo Devices that talk to underlying control system implementations, then explore how the Devices themselves are implemented.

## Pick your control system

Most bluesky users will be interfacing to an underlying control system like EPICS or Tango. The underlying control system will provide functionality like Engineering display screens and historical archiving of control system data. It is possibly to use ophyd-async with multiple control systems, so this tutorial is written with tabbed sections to allow us to only show the information relevant to one particular control system.

To summarize what each control system does:

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

[EPICS](https://epics-controls.org) is a set of software tools and applications which provide a software infrastructure for use in building distributed control systems to operate devices such as Particle Accelerators, Large Experiments and major Telescopes. Such distributed control systems typically comprise tens or even hundreds of computers, networked together to allow communication between them and to provide control and feedback of the various parts of the device from a central control room.

EPICS uses Client/Server and Publish/Subscribe techniques to communicate between the various computers. Most servers (called Input/Output Controllers or IOCs) perform real-world I/O and local control tasks, and publish this information to clients using robust, EPICS specific network protocols Channel Access and pvAccess. Clients use a process variable (PV) as an identifier to get, put or monitor the value and metadata of a particular control system variable without knowing which server hosts that variable.

EPICS has a flat architecture where any client can request the PV of any server. Sites typically introduce hierarchy by imposing a naming convention on these PVs.
:::

:::{tab-item} Tango
:sync: tango

[Tango](https://www.tango-controls.org/) is an Open Source solution for SCADA and DCS. Open Source means you get all the source code under an Open Source free licence (LGPL and GPL). Supervisory Control and Data Acquisition (SCADA) systems are typically industrial type systems using standard hardware. Distributed Control Systems (DCS) are more flexible control systems used in more complex environments. Sardana is a good example of a Tango based Beamline SCADA.

Tango is typically deployed with a central database, which provides a nameserver to lookup which distributed server provides access to the Device. Once located, the Device server can be introspected to see what Attributes of the Device exist.

:::

:::{tab-item} FastCS
:sync: fastcs

[FastCS](https://diamondlightsource.github.io/fastcs/) is a control system agnostic framework for building Device support in Python that will work for both EPICS and Tango without depending on either. It allows Device support to be written once in a declarative way, then at runtime the control system can be selected. It also adds support for multi-device introspection to both EPICS and Tango, which allows the same ophyd-async Device and the same FastCS Device to use either EPICS or Tango as a transport layer.

FastCS is currently in an early phase of development, being used for [PandA](https://github.com/PandABlocks/fastcs-PandABlocks) and [Odin](https://github.com/DiamondLightSource/fastcs-odin) Devices within ophyd-async.
:::

::::

## Run the demo

Ophyd-async ships with some demo devices that do the same thing for each control system, and a script that will create them along with a RunEngine. Let's run it in an interactive [ipython](https://ipython.org) shell:

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```
$ ipython --matplotlib=qt6 -i -m ophyd_async.epics.demo
Python 3.11.11 (main, Dec  4 2024, 20:38:25) [GCC 12.2.0]
Type 'copyright', 'credits' or 'license' for more information
IPython 8.30.0 -- An enhanced Interactive Python. Type '?' for help.

In [1]: 
```
:::

:::{tab-item} Tango
:sync: tango

```
$ ipython --matplotlib=qt6 -i -m ophyd_async.tango.demo
Python 3.12.3 (main, Mar  3 2026, 12:15:18) [GCC 13.3.0]
Type 'copyright', 'credits' or 'license' for more information
IPython 9.9.0 -- An enhanced Interactive Python. Type '?' for help.

In [1]: 
```

:::

:::{tab-item} FastCS
:sync: fastcs

```
$ ipython --matplotlib=qt6 -i -m ophyd_async.fastcs.demo
Python 3.11.15 (main, Jun 11 2026, 04:03:40) [Clang 22.1.3 ]
Type 'copyright', 'credits' or 'license' for more information
IPython 9.17.1 -- An enhanced Interactive Python. Type '?' for help.

In [1]: 
```

:::

::::

We can now go ahead and run the same grid scan [we did in the previous tutorial](#demo-grid-scan):

```python
In [1]: RE(bp.grid_scan([pdet], stage.x, 1, 2, 3, stage.y, 2, 3, 3))

Transient Scan ID: 1     Time: 2025-01-14 11:29:05
Persistent Unique Scan ID: '2e0e75d8-33dd-430f-8cd8-6d6ae053c429'
New stream: 'primary'
+-----------+------------+------------+------------+----------------------+----------------------+----------------------+
|   seq_num |       time |    stage-x |    stage-y | pdet-channel-1-value | pdet-channel-2-value | pdet-channel-3-value |
+-----------+------------+------------+------------+----------------------+----------------------+----------------------+
|         1 | 11:29:05.7 |      1.000 |      2.000 |                  921 |                  887 |                  859 |
|         2 | 11:29:06.6 |      1.000 |      2.500 |                  959 |                  926 |                  898 |
|         3 | 11:29:07.5 |      1.000 |      3.000 |                  937 |                  903 |                  875 |
|         4 | 11:29:08.3 |      1.500 |      2.000 |                  976 |                  975 |                  974 |
|         5 | 11:29:09.1 |      1.500 |      2.500 |                  843 |                  843 |                  842 |
|         6 | 11:29:09.8 |      1.500 |      3.000 |                  660 |                  660 |                  659 |
|         7 | 11:29:10.6 |      2.000 |      2.000 |                  761 |                  740 |                  722 |
|         8 | 11:29:11.4 |      2.000 |      2.500 |                  537 |                  516 |                  498 |
|         9 | 11:29:12.2 |      2.000 |      3.000 |                  487 |                  467 |                  448 |
+-----------+------------+------------+------------+----------------------+----------------------+----------------------+
generator grid_scan ['2e0e75d8'] (scan num: 1)

Out[1]: RunEngineResult(run_start_uids=('2e0e75d8-33dd-430f-8cd8-6d6ae053c429',), plan_result='2e0e75d8-33dd-430f-8cd8-6d6ae053c429', exit_status='success', interrupted=False, reason='', exception=None)
```

## See how Devices are instantiated

Now we will take a look at the demo script and see how it is instantiated. The beginning section with imports is the same as in the first tutorial, but then the control system specific differences appear.

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```{literalinclude} ../../src/ophyd_async/epics/demo/__main__.py
:language: python
:emphasize-lines: 18-
```

EPICS PVs are normally broadcast to your entire network subnet. To avoid PV name clashes, we pick a random prefix, then start the demo IOC using this PV  prefix. Starting an IOC here is done just for the demo, in production the IOC would already be running before you started bluesky.

We then pass the PV prefix for each Device down using prior knowledge about the PVs that this particular IOC creates. For example, we know that there will be a `DemoStage`, and all its PVs will start with `prefix + "STAGE:"`.

```{note}
There is no introspection of PVs in a device in EPICS, if we tell the IOC to make 3 channels on the point detector, we must also tell the ophyd-async device that the point detector has 3 channels.
```

:::

:::{tab-item} Tango
:sync: tango

```{literalinclude} ../../src/ophyd_async/tango/demo/__main__.py
:language: python
:emphasize-lines: 20-
```

Here we start the TANGO device server application with a device name prefix and add all of the devices into a `MultiDeviceTestContext` which allows us to run without an external TANGO database.  Starting this device server here is done just for the demo, in production the application would already be running before you started bluesky.

We then pass the same device Tango Resource Locator (TRL) for each Device down using prior knowledge about the attributes that these particular devices will create. For example, we know that there will be a `DemoStage`, and the device names will start with `prefix + "/X"` and `prefix + "/Y"`.

```{note}
There is no introspection of child devices of a device in TANGO, if we tell the device server to make 3 channels on the point detector, we must also tell the ophyd-async device that the point detector has 3 channels.
```

:::

:::{tab-item} FastCS
:sync: fastcs

```{literalinclude} ../../src/ophyd_async/fastcs/demo/__main__.py
:language: python
:emphasize-lines: 19-
```

The FastCS server serves its PVs over EPICS PV Access, so like the EPICS demo we pick a random PV prefix to avoid PV name clashes, then start the demo FastCS server using this prefix. Starting the server here is done just for the demo, in production the FastCS server would already be running before you started bluesky.

We then pass the PV prefix for each Device down using prior knowledge about the Devices that this particular server creates. For example, we know that there will be a `DemoStage`, and all its PVs will start with `prefix + "STAGE:"`.

```{note}
FastCS serves a [PVI](https://github.com/epics-containers/pvi) structure for each Device, which lists its Signals and child Devices. If we tell the server to make 3 channels on the point detector, the ophyd-async device will discover them from PVI when it connects, so we don't need to tell it how many channels there are.
```

:::

::::

## Look at the Device implementations

The demo creates the following structure of Devices:
```{mermaid}
:config: { "theme": "neutral" }
:align: center
flowchart LR
    DemoPointDetector-- channel ---DeviceVector
    DeviceVector-- 1 ---pdet.1(DemoPointDetectorChannel)
    DeviceVector-- 2 ---pdet.2(DemoPointDetectorChannel)
    DeviceVector-- 3 ---pdet.3(DemoPointDetectorChannel)
    DemoStage-- x ---stage.x(DemoMotor)
    DemoStage-- y ---stage.y(DemoMotor)
```
The `DemoStage` contains two `DemoMotor`s, called `x` and `y`. The `DemoPointDetector` contains a `DeviceVector` called `channel` that contains 3 `DemoPointDetectorChannel`s, called `1`, `2` and `3`.

We will now inspect the `Demo` classes in the diagram to see how they talk to the underlying control system.

### `DemoPointDetectorChannel`

Let's start with the lowest level sort of Device, a single channel of our point detector. It contains Signals, which are the smallest sort of Device in ophyd-async, with a current value of a given datatype. In this case, there are two:
- `value`: the current value of the channel in integer counts
- `mode`: a configuration enum which varies the output of the channel

We specify to the Device baseclass that we would like a Signal of a given type (e.g. `SignalR[int]`) via a type hint, and it will create that signal for us in a control system specific way. The type of `value` is the python builtin `int`, and the type of `mode` is an [enum](#StrictEnum) we have declared ourselves, where the string values must exactly match what the control system produces.

```{seealso}
[](#SignalDatatypeT) defines the list of all possible datatypes you can use for Signals
```

We can optionally [annotate](#typing.Annotated) this type hint with some additional information, like [`Format`](#StandardReadableFormat). This will tell the [](#StandardReadable) baseclass which Signals are important in a plan like `bp.grid_scan`. In this case we specify that `mode` should be reported as a [configuration parameter](#StandardReadableFormat.CONFIG_SIGNAL) once at the start of the scan, and `value` should be [fetched without caching and plotted](#StandardReadableFormat.HINTED_UNCACHED_SIGNAL) at each point of the scan.

```{note}
A Signal contributing to `read()` can be hinted (plotted) or not, and cached or not. Cached Signals are monitored while the Device is staged, so `read()` returns the latest monitored value. Uncached Signals do an explicit get on every `read()`. There is no separate cached non-hinted format, because [](#StandardReadableFormat.CHILD) (the default) already does this for a Signal:

|            | Cached                                          | Uncached                                                  |
|------------|-------------------------------------------------|-----------------------------------------------------------|
| Not hinted | [](#StandardReadableFormat.CHILD)               | [](#StandardReadableFormat.UNCACHED_SIGNAL)               |
| Hinted     | [](#StandardReadableFormat.HINTED_SIGNAL)       | [](#StandardReadableFormat.HINTED_UNCACHED_SIGNAL)        |
```

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```{literalinclude} ../../src/ophyd_async/epics/demo/_point_detector_channel.py
:language: python
```

When the Device is instantiated, the [](#EpicsDevice) baseclass will look at all the type hints for annotations with a [](#PvSuffix). It will append that to the PV prefix that is passed into the device. In this case if we made a `DemoPointDetectorChannel(prefix="PREFIX:")`, then `value` would have PV `PREFIX:Value`. [](#PvSuffix) also allows you to specify different suffixes for the read and write PVs if they are different.

:::

:::{tab-item} Tango
:sync: tango

```{literalinclude} ../../src/ophyd_async/tango/demo/_point_detector_channel.py
:language: python
```

When the Device is instantiated, the [](#TangoDevice) baseclass will look at all the signals and construct a full TRL for each signal from the supplied device TRL and the signal name.  In this case if we made a `DemoPointDetectorChannel(trl="test/device/C1")`, then the signal `value` would have TRL `test/device/C1/value`. If the server doesn't support events, then using the TangoPolling annotation gives the parameters for ophyd to poll instead.
:::

:::{tab-item} FastCS
:sync: fastcs

```{literalinclude} ../../src/ophyd_async/fastcs/demo/_point_detector_channel.py
:language: python
```

There are no PV suffixes here: when the Device is connected, the PVI structure that FastCS serves for it is used to find the PV for each Signal from its name. In this case if the demo's prefix was `PREFIX:`, then the first channel's `value` would have PV `PREFIX:DET:Channel:1:Value`, but we don't need to know this, as PVI tells us.

:::

::::

### `DemoPointDetector`

Moving up a level, we have the point detector itself. This also has some Signals to control acquisition which are created in the same way as above:
- `acquire_time`: a configuration float saying how long each point should be acquired for
- `start`: a [](#TriggerableCommand) to start a single acquisition
- `acquiring`: a boolean that is True when acquiring
- `reset`: a [](#TriggerableCommand) to reset the counts on all channels

We also have a [](#DeviceVector) called `channel` with `DemoPointDetectorChannel` instances within it. These will all contribute their configuration values at the start of scan, and their values at every point in the scan.

Finally, we need to communicate to bluesky that it has to `trigger()` an acquisition before it can `read()` from the underlying channels. We do this by implementing the [`Triggerable`](#bluesky.protocols.Triggerable) protocol. This involves writing a `trigger()` method with the logic that must be run, calling [](#TriggerableCommand.trigger), [](#SignalW.set) and [](#SignalR.get_value) to manipulate the values of the underlying Signals and Commands, returning when complete. This is wrapped in an [](#AsyncStatus), which is used by bluesky to run this operation in the background and know when it is complete.

```{seealso}
[](../how-to/interact-with-signals)
```

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```{literalinclude} ../../src/ophyd_async/epics/demo/_point_detector.py
:language: python
```

[](#TriggerableCommand) is used for `start` and `reset` rather than Signals because these are actions to fire on the hardware, not values to read or write. Calling `.trigger()` executes the action and waits for the hardware to acknowledge it.

Although the Signals are declared via type hints, the DeviceVector requires explicit instantiation in an `__init__` method. This is because it requires the `num_channels` to be passed in to the constructor to know how many channels require creation. This means that we also need to do the PV concatenation ourselves, so if the PV prefix for the device as `PREFIX:` then the first channel would have prefix `PREFIX:CHAN1:`. We also register them with `StandardReadable` in a different way, adding them within a [](#StandardReadable.add_children_as_readables) context manager which adds all the children created within its body.

Whilst it is not required for the call to `super().__init__` to be after all signals have been created it is more efficient to do so. However, there may be some edge cases where signals need to be created after this e.g. for [derived signals](../how-to/derive-one-signal-from-others.md) that depend on their parent.
:::

:::{tab-item} Tango
:sync: tango

```{literalinclude} ../../src/ophyd_async/tango/demo/_point_detector.py
:language: python
```

Although the Signals are declared via type hints, the DeviceVector requires explicit instantiation in an `__init__` method. This is because it requires a list of TRLs to be passed in to the constructor to know how many channels require creation, and how to connect to each channel through the channel's TRL. We also register them with `StandardReadable` in a different way, adding them within a [](#StandardReadable.add_children_as_readables) context manager which adds all the children created within its body.

Whilst it is not required for the call to `super().__init__` to be made after all signals have been created it is more efficient to do so. However, there may be some edge cases where signals need to be created after this e.g. for [derived signals](../how-to/derive-one-signal-from-others.md) that depend on their parent.

:::

:::{tab-item} FastCS
:sync: fastcs

```{literalinclude} ../../src/ophyd_async/fastcs/demo/_point_detector.py
:language: python
```

Unlike the EPICS and Tango Devices, the [](#DeviceVector) is declared via a type hint like the Signals, as we don't need to tell it how many channels there are. It is created empty, then a `DemoPointDetectorChannel` is added for each channel listed in the PVI structure when the Device connects. The [](#StandardReadableFormat.CHILD) annotation is applied to each of these channels as they are added, so they all contribute to `read()` and `read_configuration()`.

The `__init__` method just makes a [](#fastcs_connector) for the PV prefix, which will read the PVI structure for the Device when it connects, and passes it to `super().__init__`.

:::

::::

```{seealso}
For more information on when to construct Devices declaratively using type hints, and when to construct them procedurally with an `__init__` method, see [](../explanations/declarative-vs-procedural)
```

### `DemoMotor`

Moving onto the motion side, we have `DemoMotor`. This has a few signals:
- `readback`: the current position of the motor as a float
- `velocity`: a configuration parameter for the velocity in units/s
- `setpoint`: the position the motor has been requested to move to as a float, it returns as soon as it's been set
- `stop_`: a [](#TriggerableCommand) to stop the move immediately

`DemoMotor` inherits from [](#StandardMovable), which provides the full
[`Movable`](#bluesky.protocols.Movable), [`Locatable`](#bluesky.protocols.Locatable),
[`Stoppable`](#bluesky.protocols.Stoppable), and
[`Subscribable`](#bluesky.protocols.Subscribable) protocol surface, as well as
`WatcherUpdate` progress-bar machinery. The device-specific parts — how to compute a
timeout from velocity, how to execute a stop, and how to detect move completion — live
in a separate `DemoMotorMoveLogic` dataclass that subclasses [](#MovableLogic).

At each point in the scan the device reports `readback` named the same as the device
itself (e.g. `stage.x`), because [](#StandardMovable.set_name) automatically renames
the readback signal to match the device.

```{seealso}
[](../explanations/when-to-extend-movable.md) for how to decide when to use
`StandardMovable` and how to implement `MovableLogic`.
```

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```{literalinclude} ../../src/ophyd_async/epics/demo/_motor.py
:language: python
```


:::

:::{tab-item} Tango
:sync: tango

```{literalinclude} ../../src/ophyd_async/tango/demo/_motor.py
:language: python
```


:::

:::{tab-item} FastCS
:sync: fastcs

```{literalinclude} ../../src/ophyd_async/fastcs/demo/_motor.py
:language: python
```


:::

::::


### `DemoStage`

Finally we get to the `DemoStage`, which groups two `DemoMotor`s called `x` and `y`. It also inherits from [](#StandardReadable), which allows it to be used in plans that `read()` devices. It ensures that the output of `read()` is the same as if you were to `read()` both the `DemoMotor`s, and merge the result:

::::{tab-set}
:sync-group: cs

:::{tab-item} EPICS
:sync: epics

```{literalinclude} ../../src/ophyd_async/epics/demo/_stage.py
:language: python
```
Unlike `DemoPointDetector`, the stage has a *fixed* set of child Devices — always an `x` and a `y` — rather than a runtime-sized `DeviceVector`. So instead of instantiating them in an `__init__`, we can declare them the same way as Signals: via a type hint annotated with a [](#PvSuffix) and [](#StandardReadableFormat.CHILD). The [](#EpicsDevice) baseclass prepends the [](#PvSuffix) to the stage's prefix to address each motor, so a `DemoStage(prefix="PREFIX:")` gives `x` the prefix `PREFIX:X:`. [](#StandardReadableFormat.CHILD) adds each motor's `read()` and `read_configuration()` into the stage's, just as if we had used [](#StandardReadable.add_children_as_readables). Declared sub-devices may themselves declare sub-devices, so this nests to any depth.

```{note}
A sub-device of a static [](#EpicsDevice) like this one **must** be given a [](#PvSuffix); a bare annotation such as `x: DemoMotor` raises a `TypeError`, because there would be no way to address its Signals. Under PVI the suffix is optional, as the PVI structure addresses the children at connection time.
```

```{seealso}
For when to declare children with type hints versus instantiating them procedurally in an `__init__`, see [](../explanations/declarative-vs-procedural).
```

:::

:::{tab-item} Tango
:sync: tango

```{literalinclude} ../../src/ophyd_async/tango/demo/_stage.py
:language: python
```
Like `DemoPointDetector`, the TRLs are specified explicitly in code and passed into the constructor, and the children are added within a [](#StandardReadable.add_children_as_readables) context manager.

:::

:::{tab-item} FastCS
:sync: fastcs

```{literalinclude} ../../src/ophyd_async/fastcs/demo/_stage.py
:language: python
```
Like the Signals, the motors are created from their type hints when the stage is instantiated, then the PVI structure tells each of them where its PVs are when the stage connects. [](#StandardReadableFormat.CHILD) adds each motor's `read()` and `read_configuration()` into the stage's.

:::

::::

## Conclusion

In this tutorial we have seen how to create some Devices that are backed by a Control system implementation. Read on to see how we would write some tests to ensure that they behave correctly.
