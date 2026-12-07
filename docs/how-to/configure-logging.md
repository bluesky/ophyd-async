(configure-logging)=
# How to configure logging

ophyd-async follows the [Python advice for libraries](https://docs.python.org/3/howto/logging.html#configuring-logging-for-a-library): it does not configure logging itself. It puts a `logging.NullHandler` on the `ophyd_async` logger and attaches nothing else, so its records go to whatever handlers your application puts on the root logger, at the levels you set.

## Logger names

| Logger | What logs to it |
|---|---|
| `ophyd_async.<package>`, e.g. `ophyd_async.epics.core`, `ophyd_async.tango.core` | Code in that public package that isn't about a particular Device, e.g. the CA/PVA and Tango backends |
| `ophyd_async.devices.<device path>`, e.g. `ophyd_async.devices.det.drv.acquire_time` | A particular Device or Signal, via its `log` attribute |

A Device's logger name comes from its place in the Device tree: a Device with no parent uses `ophyd_async.devices.<name>` (`ophyd_async.devices._unnamed` until it is named), and each child adds its attribute name in its parent. Python loggers inherit levels from their parents, so a level set on a Device's logger also applies to all of its children.

Each record logged through a Device also carries the Device's name as the `ophyd_async_device_name` attribute, for use in a formatter.

## Setting levels

Set levels on these loggers in your application's logging configuration, for example:

```python
import logging

logging.basicConfig(level=logging.INFO)
# Debug messages from det and all of its children...
logging.getLogger("ophyd_async.devices.det").setLevel(logging.DEBUG)
# ...apart from one noisy Signal
logging.getLogger("ophyd_async.devices.det.drv.acquire").setLevel(logging.WARNING)
# Debug messages from the CA and PVA backends
logging.getLogger("ophyd_async.epics.core").setLevel(logging.DEBUG)
```

A handler with its own level drops records below it, so leave handler levels at `NOTSET` if you want the logger levels to decide what is shown.
