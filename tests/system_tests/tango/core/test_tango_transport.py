import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar, cast, get_origin

import numpy as np
import numpy.typing as npt
import pytest
from tango import AttrDataFormat, CmdArgType, DevState
from tango.asyncio import DeviceProxy as _AsyncioDeviceProxy
from tango.asyncio_executor import (
    AsyncioExecutor,
    get_global_executor,
)

from ophyd_async.core import (
    Array1D,
    NotConnectedError,
    SignalRW,
    StrictEnum,
)
from ophyd_async.tango.core import (
    AttributeConfig,
    AttributeProxy,
    CommandProxy,
    DevStateEnum,
    TangoDevice,
    TangoDeviceConnector,
    TangoDoubleStringTable,
    TangoLongStringTable,
    TangoSignalBackend,
    ensure_proper_executor,
    get_dtype_extended,
    get_full_attr_trl,
    get_python_type,
    get_tango_trl,
    infer_python_type,
    parse_precision,
    try_to_cast_as_float,
)
from ophyd_async.testing import MonitorQueue

T = TypeVar("T")

# tango_test_device fixture comes from conftest.py, shared with every other
# test module in this directory.

# tango's stubs say the asyncio DeviceProxy constructor returns a DeviceProxy,
# but in asyncio green mode it returns an awaitable of one
DeviceProxy = cast(Callable[..., Awaitable[Any]], _AsyncioDeviceProxy)


# --------------------------------------------------------------------
async def prepare_device(trl: str, pv: str, put_value: Any) -> None:
    proxy = await DeviceProxy(trl)
    setattr(proxy, pv, put_value)


# --------------------------------------------------------------------
# Folded forward from the now-deleted test_tango_signals.py (issue #1321
# item 5) - genuine TangoSignalBackend-mechanism coverage with no generic
# Signal-level equivalent (unlike the get/put/monitor-per-field tests that
# file also had, which test_tango_signal_lifecycle.py's exhaustive tier now
# covers generically, so weren't brought across).
# --------------------------------------------------------------------
async def make_backend(
    typ: type | None,
    pv: str,
    connect: bool = True,
    allow_events: bool = True,
) -> TangoSignalBackend:
    """Wrapper for making the tango signal backend."""

    backend = TangoSignalBackend(typ, pv, pv)
    backend.allow_events(allow_events)
    if connect:
        await backend.connect(1)
    return backend


# --------------------------------------------------------------------
class HelperClass:
    @ensure_proper_executor
    async def mock_func(self):
        return "executed"


# Test function
@pytest.mark.asyncio
async def test_ensure_proper_executor():
    # Instantiate the helper class and call the decorated method
    helper_instance = HelperClass()
    result = await helper_instance.mock_func()

    # Assertions
    assert result == "executed"
    assert isinstance(get_global_executor(), AsyncioExecutor)


# --------------------------------------------------------------------


class _TestConfig(AttributeConfig):
    def __init__(self, **kwargs):
        self.data_type = kwargs.pop("data_type", None)
        self.data_format = kwargs.pop("data_format", None)
        self.enum_labels = kwargs.pop("enum_labels", None)
        self.format = kwargs.pop("format", None)
        self.min_value = kwargs.pop("min_value", None)
        self.max_value = kwargs.pop("max_value", None)
        self.alarms = kwargs.pop("alarms", None)
        self.unit = kwargs.pop("unit", None)


@pytest.mark.parametrize(
    "tango_type, tango_format, expected",
    [
        # Scalar types
        (CmdArgType.DevVoid, AttrDataFormat.SCALAR, None),
        (CmdArgType.DevBoolean, AttrDataFormat.SCALAR, bool),
        (CmdArgType.DevShort, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevLong, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevLong64, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevFloat, AttrDataFormat.SCALAR, float),
        (CmdArgType.DevDouble, AttrDataFormat.SCALAR, float),
        (CmdArgType.DevUShort, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevULong, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevULong64, AttrDataFormat.SCALAR, int),
        (CmdArgType.DevString, AttrDataFormat.SCALAR, str),
        (
            CmdArgType.DevEncoded,
            AttrDataFormat.SCALAR,
            tuple[str, bytes],
        ),  # not supported
        (CmdArgType.DevEnum, AttrDataFormat.SCALAR, str),
        (CmdArgType.DevState, AttrDataFormat.SCALAR, DevStateEnum),
        (CmdArgType.ConstDevString, AttrDataFormat.SCALAR, str),
        (CmdArgType.DevUChar, AttrDataFormat.SCALAR, int),
        # Array types
        (CmdArgType.DevVarBooleanArray, AttrDataFormat.SPECTRUM, Array1D[np.bool_]),
        (
            CmdArgType.DevVarCharArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.uint8],
        ),
        (
            CmdArgType.DevVarShortArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.int16],
        ),
        (
            CmdArgType.DevVarShortArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.int16],
        ),
        (
            CmdArgType.DevVarLongArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.int32],
        ),
        (
            CmdArgType.DevVarLongArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.int32],
        ),
        (
            CmdArgType.DevVarFloatArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.float32],
        ),
        (
            CmdArgType.DevVarFloatArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.float32],
        ),
        (
            CmdArgType.DevVarDoubleArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.float64],
        ),
        (
            CmdArgType.DevVarDoubleArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.float64],
        ),
        (
            CmdArgType.DevVarUShortArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.uint16],
        ),
        (
            CmdArgType.DevVarUShortArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.uint16],
        ),
        (
            CmdArgType.DevVarULongArray,
            AttrDataFormat.SPECTRUM,
            Array1D[np.uint32],
        ),
        (
            CmdArgType.DevVarULongArray,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.uint32],
        ),
        (
            CmdArgType.DevVarLong64Array,
            AttrDataFormat.SPECTRUM,
            Array1D[np.int64],
        ),
        (
            CmdArgType.DevVarLong64Array,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.int64],
        ),
        (
            CmdArgType.DevVarULong64Array,
            AttrDataFormat.SPECTRUM,
            Array1D[np.uint64],
        ),
        (
            CmdArgType.DevVarULong64Array,
            AttrDataFormat.IMAGE,
            npt.NDArray[np.uint64],
        ),
        (
            CmdArgType.DevVarEncodedArray,
            AttrDataFormat.SPECTRUM,
            Sequence[tuple[str, bytes]],
        ),
        # String array types
        (CmdArgType.DevVarStringArray, AttrDataFormat.SPECTRUM, Sequence[str]),
        (
            CmdArgType.DevVarStringArray,
            AttrDataFormat.IMAGE,
            Sequence[Sequence[str]],
        ),  # not supported
        (
            CmdArgType.DevVarLongStringArray,
            AttrDataFormat.SPECTRUM,
            TangoLongStringTable,
        ),
        (
            CmdArgType.DevVarDoubleStringArray,
            AttrDataFormat.SPECTRUM,
            TangoDoubleStringTable,
        ),
        # Bad type
        (float, AttrDataFormat.SCALAR, (False, float, "number")),
        # Bad format
        (CmdArgType.DevVoid, "bad_format", None),
    ],
)
def test_get_python_type(tango_type, tango_format, expected):
    config = _TestConfig(
        data_format=tango_format,
        data_type=tango_type,
    )
    if tango_format == "bad_format":
        with pytest.raises(TypeError) as exc:
            get_python_type(config)
        assert "Unknown Tango format" in str(exc.value)
        return
    elif tango_type is not float:
        if (
            tango_format is AttrDataFormat.IMAGE
            and tango_type is CmdArgType.DevVarStringArray
        ):
            with pytest.raises(TypeError) as exc:
                get_python_type(config)
            assert str(exc.value) == "Images of type str or enum are not supported"
        elif tango_type in [CmdArgType.DevEncoded, CmdArgType.DevVarEncodedArray]:
            with pytest.raises(TypeError) as exc:
                get_python_type(config)
            assert "Unsupported Tango type" in str(exc.value)
        else:
            assert get_python_type(config) == expected
        return


# --------------------------------------------------------------------
def test_try_to_cast_as_float():
    # Test with a valid float value
    result = try_to_cast_as_float(3.14)
    assert result == 3.14

    # Test with a valid integer value
    result = try_to_cast_as_float(42)
    assert result == 42.0

    # Test with a string that can be converted to float
    result = try_to_cast_as_float("2.718")
    assert result == 2.718

    # Test with a string that cannot be converted to float
    result = try_to_cast_as_float("not_a_number")
    assert result is None


# --------------------------------------------------------------------
@pytest.mark.parametrize(
    "datatype, expected",
    [
        (npt.NDArray[np.float64], np.dtype("float64")),
        (npt.NDArray[np.int8], np.dtype("int8")),
        (npt.NDArray[np.uint8], np.dtype("uint8")),
        (npt.NDArray[np.int32], np.dtype("int32")),
        (npt.NDArray[np.int64], np.dtype("int64")),
        (npt.NDArray[np.uint16], np.dtype("uint16")),
        (npt.NDArray[np.uint32], np.dtype("uint32")),
        (npt.NDArray[np.uint64], np.dtype("uint64")),
        (npt.NDArray[np.bool_], np.dtype("bool")),
        # DevState arrays are a runtime-only form, numpy typing rejects them
        (npt.NDArray[DevState], CmdArgType.DevState),  # pyright: ignore[reportInvalidTypeForm]
        (npt.NDArray[np.str_], np.dtype("str")),
        (npt.NDArray[np.float32], np.dtype("float32")),
        (npt.NDArray[np.complex64], np.dtype("complex64")),
        (npt.NDArray[np.complex128], np.dtype("complex128")),
    ],
)
def test_get_dtype_extended(datatype, expected):
    assert get_dtype_extended(datatype) == expected


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attr_name, proxy_needed, expected_type, should_raise",
    [
        ("justvalue", True, AttributeProxy, False),
        ("justvalue", False, AttributeProxy, False),
        ("clear", True, CommandProxy, False),
        ("clear", False, CommandProxy, False),
        ("nonexistent", True, None, True),
    ],
)
@pytest.mark.timeout(10)
async def test_get_tango_trl(
    tango_test_device, attr_name, proxy_needed, expected_type, should_raise
):
    trl = get_full_attr_trl(tango_test_device, attr_name)
    device_trl, _, dbase_suffix = tango_test_device.partition("#")
    assert trl == f"{device_trl}/{attr_name}#{dbase_suffix}"
    # tango_test_device is of form tango://127.0.0.1:<port>/<prefix>/basic#dbase=no
    proxy = await DeviceProxy(tango_test_device) if proxy_needed else None
    if should_raise:
        with pytest.raises(RuntimeError):
            await get_tango_trl(trl, proxy, 1)
    else:
        await asyncio.sleep(0.1)
        result = await get_tango_trl(trl, proxy, 1)
        assert isinstance(result, expected_type)


# --------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("attr", ["justvalue", "array"])
async def test_attribute_proxy_get(tango_test_device, attr):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, attr)
    val = None
    val = await attr_proxy.get()
    assert val is not None


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attr",
    ["justvalue", "array"],
)
async def test_attribute_proxy_put(tango_test_device, attr):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, attr)
    old_value: Any = await attr_proxy.get()
    new_value = old_value + 1
    await attr_proxy.put(new_value)
    await asyncio.sleep(
        0.1
    )  # for some reason this is required otherwise justvalue fails???
    updated_value = await attr_proxy.get()
    if isinstance(new_value, np.ndarray):
        assert np.all(updated_value == new_value)
    else:
        assert updated_value == new_value


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_proxy_put_force_timeout(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "slow_attribute")
    with pytest.raises(TimeoutError) as exc:
        await attr_proxy.put(3.0, timeout=0.1)
    assert "Timeout" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_proxy_put_exceptions(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "raise_exception_attr")
    with pytest.raises(RuntimeError) as exc:
        await attr_proxy.put(3.0)
    assert "device failure" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_get_config(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "justvalue")
    config = await attr_proxy.get_config()
    assert config.data_format == AttrDataFormat.SCALAR


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_get_reading(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "justvalue")
    reading = await attr_proxy.get_reading()
    assert reading["value"] is not None


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_has_subscription(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "justvalue")
    expected = bool(attr_proxy._callback)
    has_subscription = attr_proxy.has_subscription()
    assert has_subscription is expected


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_set_polling(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "justvalue")
    attr_proxy.set_polling(True, 0.1, 1, 0.1)
    assert attr_proxy._allow_polling
    assert attr_proxy._polling_period == 0.1
    assert attr_proxy._abs_change == 1
    assert attr_proxy._rel_change == 0.1
    attr_proxy.set_polling(False)


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.timeout(3)
async def test_attribute_poll(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "floatvalue")
    attr_proxy.support_events = False

    def callback(reading):
        nonlocal val
        val = reading["value"]

    def bad_callback():
        pass

    # Test polling with absolute change
    val = None

    attr_proxy.set_polling(True, 0.1, 1, 1.0)
    attr_proxy.subscribe_callback(callback)
    current_value: Any = await attr_proxy.get()
    new_value = current_value + 2
    await attr_proxy.put(new_value)
    polling_period = attr_proxy._polling_period
    await asyncio.sleep(polling_period)
    assert val is not None
    attr_proxy.unsubscribe_callback()

    # Test polling with relative change
    val = None
    attr_proxy.set_polling(True, 0.1, 100, 0.1)
    attr_proxy.subscribe_callback(callback)
    current_value = await attr_proxy.get()
    new_value = current_value * 2
    await attr_proxy.put(new_value)
    polling_period = attr_proxy._polling_period
    await asyncio.sleep(polling_period)
    assert val is not None
    attr_proxy.unsubscribe_callback()

    # Test polling with small changes. This should not update last_reading
    attr_proxy.set_polling(True, 0.1, 100, 1.0)
    attr_proxy.subscribe_callback(callback)
    await asyncio.sleep(0.2)
    current_value = await attr_proxy.get()
    new_value = current_value + 1
    val = None
    await attr_proxy.put(new_value)
    polling_period = attr_proxy._polling_period
    await asyncio.sleep(polling_period * 2)
    assert val is None
    attr_proxy.unsubscribe_callback()

    # Test polling with bad callback
    # deliberately wrong, tests the runtime check
    attr_proxy.subscribe_callback(bad_callback)  # pyright: ignore[reportArgumentType]
    await asyncio.sleep(0.2)
    assert "Could not poll the attribute" in str(attr_proxy.exception)
    attr_proxy.unsubscribe_callback()


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("attr", ["array", "label"])
@pytest.mark.timeout(4.2)
async def test_attribute_poll_stringsandarrays(tango_test_device, attr):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, attr)
    attr_proxy.support_events = False

    def callback(reading):
        nonlocal val
        val = reading["value"]

    val = None
    attr_proxy.set_polling(True, 0.1)
    attr_proxy.subscribe_callback(callback)
    await asyncio.sleep(0.2)
    assert val is not None
    if isinstance(val, np.ndarray):
        await attr_proxy.put(np.array([[2, 3, 4], [5, 6, 7]]))
        await asyncio.sleep(0.3)
        assert np.all(val == np.array([[2, 3, 4], [5, 6, 7]]))
    if isinstance(val, str):
        await attr_proxy.put("new label")
        await asyncio.sleep(0.3)
        assert val == "new label"

    assert attr_proxy._poll_task
    attr_proxy.unsubscribe_callback()


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_attribute_poll_exceptions(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    # Try to poll a non-existent attribute
    attr_proxy = AttributeProxy(device_proxy, "nonexistent")
    attr_proxy.support_events = False
    attr_proxy.set_polling(True, 0.1)

    def callback(reading):
        pass

    attr_proxy.subscribe_callback(callback)
    await asyncio.sleep(0.2)
    assert "Could not poll the attribute" in str(attr_proxy.exception)
    attr_proxy.unsubscribe_callback()


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [True, False])
async def test_command_proxy_put_exceptions(tango_test_device, wait):
    device_proxy = await DeviceProxy(tango_test_device)
    cmd_proxy = CommandProxy(device_proxy, "raise_exception_cmd")
    await cmd_proxy.connect()
    with pytest.raises(RuntimeError) as exc:
        await cmd_proxy.put(None)
    assert "device failure" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_command_get_config(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    cmd_proxy = CommandProxy(device_proxy, "clear")
    config = await cmd_proxy.get_config()
    assert config.out_type is not None


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_command_proxy_cannot_be_read(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    cmd_proxy = CommandProxy(device_proxy, "clear")
    with pytest.raises(NotImplementedError, match="value of a command"):
        await cmd_proxy.get()
    with pytest.raises(NotImplementedError, match="reading from a command"):
        await cmd_proxy.get_reading()
    assert not cmd_proxy.has_subscription()


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_command_set_polling(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    cmd_proxy = CommandProxy(device_proxy, "clear")
    cmd_proxy.set_polling(True, 0.1)
    # Set polling in the command proxy currently does nothing
    assert True


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_init(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "justvalue")
    transport = await make_backend(float, source, connect=False)
    assert transport is not None


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_source(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "justvalue")
    transport = await make_backend(int, source)
    transport_source = transport.source("", True)
    assert transport_source == source


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_datatype_allowed(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    backend = await make_backend(float, source)

    assert backend.datatype_allowed(int)
    assert backend.datatype_allowed(float)
    assert backend.datatype_allowed(str)
    assert backend.datatype_allowed(bool)
    assert backend.datatype_allowed(np.ndarray)
    assert backend.datatype_allowed(StrictEnum)
    assert not backend.datatype_allowed(list)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_connect(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    backend = await make_backend(float, source, connect=False)
    assert backend is not None
    await backend.connect(1)
    backend.read_trl = ""
    with pytest.raises(RuntimeError) as exc:
        await backend.connect(1)
    assert "trl not set" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_connect_and_store_config(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    transport = await make_backend(float, source, connect=False)
    await transport._connect_and_store_config(source, 1)
    assert transport.trl_configs[source] is not None

    with pytest.raises(RuntimeError) as exc:
        await transport._connect_and_store_config("", 1)
    assert "trl not set" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_put(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    transport = await make_backend(float, source, connect=False)

    with pytest.raises(NotConnectedError) as exc:
        await transport.put(1.0)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    source = transport.source("", True)
    await transport.put(2.0)
    proxy = transport.proxies[source]
    assert proxy is not None
    val = await proxy.get_w_value()
    assert val == 2.0


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_get_datakey(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "limitedvalue")

    transport = TangoSignalBackend(float, trl, trl, device_proxy)

    with pytest.raises(NotConnectedError) as exc:
        await transport.get_datakey(transport.read_trl)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    datakey = await transport.get_datakey(trl)
    for key in ["source", "dtype", "shape", "limits", "precision", "units"]:
        assert key in datakey
    assert datakey["source"] == trl
    assert datakey["dtype"] == "number"
    assert datakey["shape"] == []
    limits = datakey.get("limits")
    assert limits is not None
    for key in ["alarm", "control", "rds", "warning"]:
        assert key in limits
    assert limits.get("alarm") == {"high": 5.0, "low": 1.0}
    assert limits.get("control") == {"high": 6.0, "low": 0.0}
    assert limits.get("rds") == {"time_difference": 1.0, "value_difference": 1.0}
    assert limits.get("warning") == {"high": 4.0, "low": 2.0}


# --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tango_transport_get_datakey_enum(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "test_enum")

    class TestEnumType(StrictEnum):
        A = "A"
        B = "B"

    transport = TangoSignalBackend(TestEnumType, trl, trl, device_proxy)
    await transport.connect(1)
    datakey = await transport.get_datakey(trl)
    assert "choices" in datakey
    assert datakey["choices"] == ["A", "B"]


# --------------------------------------------------------------------
class ReorderedEnum(StrictEnum):
    # The server has these labels in the opposite order
    ON = "Switched On"
    OFF = "Turned Off"


class WrongEnum(StrictEnum):
    ON = "Wrong On"
    OFF = "Wrong Off"


@pytest.mark.asyncio
@pytest.mark.parametrize("read_attr", ["enum_rw", "enum_readback"])
async def test_enum_maps_by_server_label(tango_test_device, read_attr):
    proxy = await DeviceProxy(tango_test_device)
    await proxy.write_attribute("enum_rw", 0)
    backend = TangoSignalBackend(
        ReorderedEnum,
        get_full_attr_trl(tango_test_device, read_attr),
        get_full_attr_trl(tango_test_device, "enum_rw"),
    )
    await backend.connect(1)
    assert await backend.get_value() == "Turned Off"
    await backend.put(ReorderedEnum.ON)
    # Check the index too, as a round trip would hide a wrong mapping
    assert (await proxy.read_attribute("enum_rw")).value == 1


@pytest.mark.asyncio
async def test_enum_spectrum_maps_by_server_label(tango_test_device):
    trl = get_full_attr_trl(tango_test_device, "enum_spectrum")
    backend = await make_backend(Sequence[ReorderedEnum], trl)
    await backend.put([ReorderedEnum.ON, ReorderedEnum.OFF])
    proxy = await DeviceProxy(tango_test_device)
    assert list((await proxy.read_attribute("enum_spectrum")).value) == [1, 0]
    assert list(await backend.get_value()) == ["Switched On", "Turned Off"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "datatype, attr, message",
    [
        (WrongEnum, "enum_rw", "strictly equal"),
        (Sequence[WrongEnum], "enum_spectrum", "strictly equal"),
        (WrongEnum, "justvalue", "has type"),
        (WrongEnum, "label", "has type"),
    ],
)
async def test_enum_mismatch_raises_on_connect(
    tango_test_device, datatype, attr, message
):
    trl = get_full_attr_trl(tango_test_device, attr)
    with pytest.raises(TypeError, match=f"{attr}.*{message}"):
        await make_backend(datatype, trl)


@pytest.mark.asyncio
async def test_enum_mismatch_on_write_trl_raises_on_connect(tango_test_device):
    class AB(StrictEnum):
        A = "A"
        B = "B"

    read_trl = get_full_attr_trl(tango_test_device, "test_enum")
    write_trl = get_full_attr_trl(tango_test_device, "enum_rw")
    with pytest.raises(NotConnectedError, match="enum_rw.*strictly equal"):
        await TangoSignalBackend(AB, read_trl, write_trl).connect(1)


# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tango_transport_get_reading(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    transport = await make_backend(float, source, connect=False)

    with pytest.raises(NotConnectedError) as exc:
        await transport.put(1.0)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    reading = await transport.get_reading()
    assert reading["value"] == 2.0


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_get_value(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    transport = await make_backend(float, source, connect=False)

    with pytest.raises(NotConnectedError) as exc:
        await transport.put(1.0)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    value = await transport.get_value()
    assert value == 2.0


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_get_location(tango_test_device):
    source = get_full_attr_trl(tango_test_device, "floatvalue")
    transport = await make_backend(float, source, connect=False)

    with pytest.raises(NotConnectedError) as exc:
        await transport.put(1.0)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    new_setpoint = 2.0
    await transport.put(new_setpoint)
    location = await transport.get_location()
    assert location["setpoint"] == new_setpoint


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_read_and_write_trl(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    # Must use a FQTRL, at least on windows.
    read_trl = get_full_attr_trl(tango_test_device, "readback")
    write_trl = get_full_attr_trl(tango_test_device, "setpoint")

    # Test with existing proxy
    transport = TangoSignalBackend(float, read_trl, write_trl, device_proxy)
    await transport.connect(1)
    reading = await transport.get_reading()
    initial_value = reading["value"]
    new_value = initial_value + 1.0
    await transport.put(new_value)
    updated_value = await transport.get_value()
    assert updated_value == new_value

    # Without pre-existing proxy
    transport = TangoSignalBackend(float, read_trl, write_trl, None)
    await transport.connect(1)
    reading = await transport.get_reading()
    initial_value = reading["value"]
    new_value = initial_value + 1.0
    await transport.put(new_value)
    updated_value = await transport.get_value()
    assert updated_value == new_value


# --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_tango_transport_read_only_trl(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    read_trl = get_full_attr_trl(tango_test_device, "readonly")

    # Test with existing proxy
    transport = TangoSignalBackend(int, read_trl, read_trl, device_proxy)
    await transport.connect(1)
    with pytest.raises(RuntimeError) as exc:
        await transport.put(1)
    assert "is not writable" in str(exc.value)


# --------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.timeout(14)
async def test_tango_transport_nonexistent_trl(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    nonexistent_trl = get_full_attr_trl(tango_test_device, "nonexistent")

    # Test with existing proxy
    transport = TangoSignalBackend(int, nonexistent_trl, nonexistent_trl, device_proxy)
    with pytest.raises(RuntimeError) as exc:
        await transport.connect(1)
    assert "cannot be found" in str(exc.value)

    # Without pre-existing proxy
    transport = TangoSignalBackend(int, nonexistent_trl, nonexistent_trl, None)
    with pytest.raises(RuntimeError) as exc:
        await transport.connect(1)
    assert "cannot be found" in str(exc.value)


# ----------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.timeout(10)
async def test_type_mismatch_justvalue(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "justvalue")

    transport = TangoSignalBackend(float, trl, trl, device_proxy)
    with pytest.raises(TypeError) as exc:
        await transport.connect(1)
    val = str(exc.value)
    assert "has type" in val
    assert "int" in val
    assert "float" in val


@pytest.mark.asyncio
@pytest.mark.timeout(10)
async def test_type_mismatch_array(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "array")

    transport = TangoSignalBackend(npt.NDArray[np.int64], trl, trl, device_proxy)
    with pytest.raises(TypeError) as exc:
        await transport.connect(1)
    val = str(exc.value)
    # numpy: float is not a numpy scalar type, but gives the repr we want
    assert f"has type {npt.NDArray[float]!r}" in val  # pyright: ignore[reportInvalidTypeForm]
    assert f"expected {npt.NDArray[np.int64]!r}" in val


@pytest.mark.asyncio
@pytest.mark.timeout(10)
async def test_type_mismatch_sequence(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "sequence")

    transport = TangoSignalBackend(
        # deliberately wrong, tests the runtime check
        Sequence[int],  # pyright: ignore[reportArgumentType]
        trl,
        trl,
        device_proxy,
    )
    with pytest.raises(TypeError) as exc:
        await transport.connect(1)
    val = str(exc.value)
    assert "has type" in val
    assert "str" in val
    assert "Sequence" in val
    assert "int" in val


@pytest.mark.asyncio
@pytest.mark.timeout(10)
async def test_type_mismatch_longstringarray(tango_test_device):
    device_proxy = await DeviceProxy(tango_test_device)
    trl = get_full_attr_trl(tango_test_device, "get_longstringarray")

    transport = TangoSignalBackend(TangoDoubleStringTable, trl, trl, device_proxy)
    with pytest.raises(TypeError) as exc:
        await transport.connect(1)
    val = str(exc.value)
    assert "has type" in val
    assert "TangoLongStringTable" in val
    assert "TangoDoubleStringTable" in val


@pytest.mark.asyncio
@pytest.mark.timeout(10)
@pytest.mark.parametrize(
    "attr, datatype, rejected",
    [
        ("float64_spectrum", Array1D[np.float64], False),
        ("float64_spectrum", npt.NDArray[np.float64], False),
        ("float64_spectrum", np.ndarray, True),
        ("float64_image", npt.NDArray[np.float64], False),
        ("float64_image", Array1D[np.float64], False),
        ("float64_image", np.ndarray, True),
    ],
)
async def test_array_datatype_spellings(
    everything_device_trl, attr, datatype, rejected
):
    """Which of the three array spellings a real SPECTRUM or IMAGE attribute
    accepts.

    Tango matches the dtype and not the rank, so `Array1D` connects to an IMAGE
    attribute and reads a 2D array. A bare `np.ndarray` has no dtype to match
    and is refused for both formats.
    """
    trl = get_full_attr_trl(everything_device_trl, attr)
    backend = TangoSignalBackend(datatype, trl, trl)
    if rejected:
        with pytest.raises(TypeError) as exc:
            await backend.connect(1)
        assert "which is not recognized" in str(exc.value)
    else:
        await backend.connect(1)
        value = await backend.get_value()
        assert value.dtype == np.dtype(np.float64)
        assert value.ndim == (1 if attr.endswith("_spectrum") else 2)


@pytest.mark.asyncio
async def test_attribute_subscribe_event_fail(tango_test_device, caplog):
    device_proxy = await DeviceProxy(tango_test_device)
    attr_proxy = AttributeProxy(device_proxy, "nonexistent")
    attr_proxy.support_events = True

    def callback(reading):
        pass

    with caplog.at_level(logging.DEBUG, logger="ophyd_async"):
        attr_proxy.subscribe_callback(callback)
        await asyncio.sleep(0.1)

    assert any(
        "Subscribe to event failed" in record.message for record in caplog.records
    )


# --------------------------------------------------------------------
# More folded-forward TangoSignalBackend-mechanism coverage from the
# now-deleted test_tango_signals.py (see the block comment above
# `make_backend` near the top of this file).
# --------------------------------------------------------------------
def get_test_descriptor(python_type: Any, value: Any, is_cmd: bool) -> dict:
    if python_type in [bool]:
        return {"dtype": "boolean", "shape": []}
    if python_type in [int]:
        return {"dtype": "integer", "shape": []}
    if python_type in [float]:
        return {"dtype": "number", "shape": []}
    if python_type in [str]:
        return {"dtype": "string", "shape": []}
    if get_origin(python_type) is Sequence:
        return {"dtype": "array", "shape": [len(value)]}
    # Array-typed fields (Array1D[dtype], np.ndarray[Any, np.dtype[dtype]]) are
    # types.GenericAlias instances, not plain classes - isinstance(..., type)
    # guards issubclass() against them explicitly rather than relying on
    # however leniently a given Python version resolves issubclass() against
    # a GenericAlias's origin. Confirmed version-dependent: harmlessly False
    # on 3.11/3.12 (issubclass() resolves via the alias's __origin__, e.g.
    # np.ndarray, which isn't a StrictEnum subclass either way), but a hard
    # TypeError ("issubclass() arg 1 must be a class") on 3.13/3.14 - only
    # ever exercised on those versions once Tango stopped being matrix-
    # restricted to ubuntu+3.11 (#1145).
    if isinstance(python_type, type) and issubclass(python_type, StrictEnum):
        return {"dtype": "string", "shape": []}
    return {
        "dtype": "array",
        "shape": [np.iinfo(np.int32).max] if is_cmd else list(np.array(value).shape),
    }


async def assert_monitor_then_put(
    signal: SignalRW,
    source: str,
    initial_value: T,
    put_value: T,
    descriptor: dict,
):
    backend = signal._connector.backend
    # Make a monitor queue that will monitor for updates
    with MonitorQueue(signal) as q:
        test_descriptor = dict(source=source, **descriptor)
        try:
            backend_datakey = await backend.get_datakey(source)
        except Exception as exc:
            pytest.fail(f"Failed to get datakey for {source}: {exc}")
        for key, value in test_descriptor.items():
            assert backend_datakey[key] == value, (
                f"Key {key} mismatch: {value} != {backend_datakey[key]}."
                f" Source: {source}"
            )
        # Check initial value
        await q.assert_updates(initial_value)
        # Put to new value and check that
        await backend.put(put_value)
        await q.assert_updates(put_value)


@pytest.mark.asyncio
@pytest.mark.timeout(18.8)
async def test_backend_get_put_monitor_attr(
    everything_device_trl: str, everything_signal_info
):
    """Exercises `TangoSignalBackend`'s own `get_datakey`/`put`/monitor
    directly, over every field - distinct from
    `test_tango_signal_lifecycle.py`'s exhaustive Signal-level tier (which
    goes through `Signal.describe()`/`.set()`/`.locate()`, not the backend
    directly), since this also checks backend-level datakey shape/dtype
    values (`get_test_descriptor`) that Signal.describe() doesn't expose in
    the same shape (e.g. a command's `np.iinfo(np.int32).max` placeholder
    shape).
    """
    device = TangoDevice(everything_device_trl, name="backend_get_put_monitor")
    await device.connect()
    connector = device._connector
    assert isinstance(connector, TangoDeviceConnector)
    assert connector.trl is not None
    try:
        for attr_data in everything_signal_info.values():
            signal = getattr(device, attr_data.name)
            source = get_full_attr_trl(connector.trl, attr_data.name)
            await asyncio.wait_for(
                assert_monitor_then_put(
                    signal,
                    source,
                    attr_data.initial,
                    attr_data.random_value(),
                    get_test_descriptor(attr_data.py_type, attr_data.initial, False),
                ),
                timeout=10,  # Timeout in seconds
            )
    except TimeoutError:
        pytest.fail("Test timed out")
    except Exception as exc:
        pytest.fail(f"Test failed with exception: {exc}")


@pytest.mark.asyncio
async def test_set_callback(everything_device_trl):
    source = get_full_attr_trl(everything_device_trl, "float32")
    transport = await make_backend(float, source, connect=False)

    with pytest.raises(NotConnectedError) as exc:
        await transport.put(1.0)
    assert "Not connected" in str(exc.value)

    await transport.connect(1)
    val = None

    def callback(reading):
        nonlocal val
        val = reading["value"]

    # Correct usage
    transport.set_callback(callback)
    current_value = await transport.get_value()
    new_value = current_value + 2
    await transport.put(new_value)
    await asyncio.sleep(0.1)
    # approx, not ==: "float32" is a real DevFloat (server-side float32)
    # attribute, so `new_value` (float64-precision Python arithmetic) loses
    # precision on the round trip through the wire - exact equality only
    # ever passed by coincidence, depending on what `current_value` was left
    # at by whichever test ran before this one shared this session-scoped
    # device (e.g. `test_backend_get_put_monitor_attr` above, or
    # `test_tango_signal_lifecycle.py`'s exhaustive tier, both of which
    # exercise this same field).
    assert val == pytest.approx(new_value)

    # Try to add second callback
    with pytest.raises(RuntimeError) as exc:
        transport.set_callback(callback)
    assert "Cannot set a callback when one is already set"

    transport.set_callback(None)

    # Try to add a callback to a non-callable proxy
    transport.allow_events(False)
    transport.set_polling(False)
    with pytest.raises(RuntimeError) as exc:
        transport.set_callback(callback)
    assert "Cannot set event" in str(exc.value)

    # Try to add a non-callable callback
    transport.allow_events(True)
    with pytest.raises(RuntimeError) as exc:
        # deliberately wrong, tests the runtime check
        transport.set_callback(1)  # pyright: ignore[reportArgumentType]
    assert "Callback must be a callable" in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [True, False])
async def test_tango_transport_allow_events(everything_device_trl, allow):
    source = get_full_attr_trl(everything_device_trl, "float32")
    transport = await make_backend(float, source, connect=False)
    transport.allow_events(allow)
    assert transport.support_events == allow


@pytest.mark.asyncio
async def test_tango_transport_set_polling(everything_device_trl):
    source = get_full_attr_trl(everything_device_trl, "float32")
    transport = await make_backend(float, source, connect=False)
    transport.set_polling(True, 0.1, 1, 0.1)
    assert transport._polling == (True, 0.1, 1, 0.1)


@pytest.mark.asyncio
@pytest.mark.timeout(12.0)
async def test_attribute_subscribe_callback(everything_device_trl):
    source = get_full_attr_trl(everything_device_trl, "int64")
    backend = await make_backend(int, source)
    attr_proxy = backend.proxies[source]
    assert isinstance(attr_proxy, AttributeProxy)
    val = None

    def callback(reading):
        nonlocal val
        val = reading["value"]

    attr_proxy.subscribe_callback(callback)
    assert attr_proxy.has_subscription()
    old_value: Any = await attr_proxy.get()
    new_value = old_value + 1
    await attr_proxy.put(new_value)
    await asyncio.sleep(0.2)
    attr_proxy.unsubscribe_callback()
    assert val == new_value

    attr_proxy.set_polling(False)
    attr_proxy.support_events = False
    with pytest.raises(RuntimeError) as exc:
        attr_proxy.subscribe_callback(callback)
    assert "Cannot set a callback" in str(exc.value)


@pytest.mark.asyncio
async def test_attribute_unsubscribe_callback(everything_device_trl):
    source = get_full_attr_trl(everything_device_trl, "float32")
    backend = await make_backend(float, source)
    attr_proxy = backend.proxies[source]
    assert isinstance(attr_proxy, AttributeProxy)

    def callback(reading):
        pass

    attr_proxy.subscribe_callback(callback)
    assert attr_proxy.has_subscription()
    # No await in between, so this lands before the background subscribe task
    # subscribe_callback() started has had a chance to run
    attr_proxy.unsubscribe_callback()
    assert not attr_proxy.has_subscription()
    await asyncio.sleep(0.1)
    # ...and once it has run, it must have undone its own subscription rather
    # than storing one that nothing will ever unsubscribe. A leaked
    # subscription outlives this test's event loop, and tango then dispatches
    # events into a closed loop from its own event thread.
    assert attr_proxy._eid is None


@pytest.mark.asyncio
@pytest.mark.timeout(3.0)
async def test_parse_precision(everything_device_trl):
    proxy = await DeviceProxy(everything_device_trl)
    for attr in proxy.get_attribute_list():
        config = await proxy.get_attribute_config(attr)
        precision = parse_precision(config)
        if attr in [
            "float32",
            "float32_image",
            "float32_spectrum",
            "float64",
            "float64_image",
            "float64_spectrum",
        ]:
            assert precision == 2
        else:
            assert precision is None


@pytest.mark.asyncio
async def test_infer_python_type(everything_device_trl):
    proxy = await DeviceProxy(everything_device_trl)
    bad_attr = everything_device_trl + "/this_does_not_exist"
    with pytest.raises(RuntimeError) as exc:
        await infer_python_type(trl=bad_attr, proxy=proxy)
    assert "Cannot find" in str(exc.value)
