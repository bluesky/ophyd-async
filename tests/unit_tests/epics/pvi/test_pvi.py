from typing import Annotated as A
from typing import TypeVar

import pytest
from bluesky.protocols import HasHints, Hints

from ophyd_async.core import (
    Device,
    DeviceMap,
    DeviceMock,
    DeviceVector,
    SignalR,
    SignalRW,
    SignalW,
    StandardReadable,
    TriggerableCommand,
    init_devices,
)
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.epics.core import PviDeviceConnector, PviTree, SignalDetails


class Block1(Device, HasHints):
    device_vector_signal_x: DeviceVector[TriggerableCommand]
    device_vector_signal_rw: DeviceVector[SignalRW[float]]
    signal_x: TriggerableCommand
    signal_rw: SignalRW[int]

    @property
    def hints(self) -> Hints:
        return {}


class Block2(Device):
    device_vector: DeviceVector[Block1]
    device: Block1
    signal_x: TriggerableCommand
    signal_rw: SignalRW[int]


class Block3(Device):
    device_vector: DeviceVector[Block2]
    device: Block2
    signal_device: Block1
    signal_x: TriggerableCommand
    signal_rw: SignalRW[int]


class Block4(StandardReadable):
    device_vector: DeviceVector[Block1]
    device: A[Block1, Format.CHILD]
    signal_x: TriggerableCommand
    signal_rw: SignalRW[int]


class Block5(Device):
    signal_rw: SignalRW[int] | None


DeviceT = TypeVar("DeviceT", bound=Device)


def with_pvi_connector(
    device_type: type[DeviceT], prefix: str, name: str = ""
) -> DeviceT:
    connector = PviDeviceConnector(prefix + ":PVI")
    device = device_type(connector=connector, name=name)
    connector.create_children_from_annotations(device)
    return device


async def test_init_devices_mock_mapping_overrides_pvi_filled_children():
    class RecordingMock(DeviceMock):
        connected: list[Device] = []

        async def connect(self, device: Device) -> None:
            RecordingMock.connected.append(device)

    async with init_devices(mock={Device: True, Block1: RecordingMock}):
        test_device = with_pvi_connector(Block3, "PREFIX:")

    # Block1s at every depth were connected with RecordingMock, and nothing else
    connected = RecordingMock.connected
    assert all(isinstance(device, Block1) for device in connected)
    for block in [
        test_device.signal_device,
        test_device.device.device,
        test_device.device_vector[1].device,
        test_device.device_vector[1].device_vector[1],
    ]:
        assert block in connected


async def test_fill_pvi_entries_mock_mode():
    async with init_devices(mock=True):
        test_device = with_pvi_connector(Block3, "PREFIX:")

    # device vectors are typed
    assert isinstance(test_device.device_vector[1], Block2)
    assert isinstance(test_device.device_vector[2], Block2)

    # elements of device vectors are typed recursively
    assert test_device.device_vector[1].signal_rw._connector.backend.datatype is int
    assert isinstance(test_device.device_vector[1].device, Block1)
    assert (
        test_device.device_vector[1].device.signal_rw._connector.backend.datatype is int
    )
    assert (
        test_device.device_vector[1]
        .device.device_vector_signal_rw[1]
        ._connector.backend.datatype
        is float
    )

    # top level blocks are typed
    assert isinstance(test_device.signal_device, Block1)
    assert isinstance(test_device.device, Block2)

    # elements of top level blocks are typed recursively
    assert test_device.device.signal_rw._connector.backend.datatype is int
    assert isinstance(test_device.device.device, Block1)
    assert test_device.device.device.signal_rw._connector.backend.datatype is int

    assert test_device.signal_rw.parent == test_device
    assert test_device.device_vector.parent == test_device
    assert test_device.device_vector[1].parent == test_device.device_vector
    assert test_device.device_vector[1].device.parent == test_device.device_vector[1]

    assert test_device.name == "test_device"
    assert test_device.device_vector.name == "test_device-device_vector"
    assert test_device.device_vector[1].name == "test_device-device_vector-1"
    assert (
        test_device.device_vector[1].device.name == "test_device-device_vector-1-device"
    )

    # top level signals are typed
    assert test_device.signal_rw._connector.backend.datatype is int


async def test_device_create_children_from_annotations():
    device = with_pvi_connector(Block3, "PREFIX:")

    block_2_device = device.device
    block_1_device = device.device.device
    top_block_1_device = device.signal_device

    # The create_children_from_annotations has made blocks all the way down
    assert isinstance(block_2_device, Block2)
    assert isinstance(block_1_device, Block1)
    assert isinstance(top_block_1_device, Block1)
    assert hasattr(device, "signal_x")
    assert hasattr(device, "signal_rw")
    assert hasattr(top_block_1_device, "signal_rw")

    await device.connect(mock=True)

    # The memory addresses have not changed
    assert device.device is block_2_device
    assert device.device.device is block_1_device
    assert device.signal_device is top_block_1_device


async def test_device_create_device_with_optional_signals():
    device = with_pvi_connector(Block5, "PREFIX:")

    # Makes sure before connecting we create a signal and it exists in the device
    assert hasattr(device, "signal_rw")
    assert isinstance(device.signal_rw, SignalRW)

    await device.connect(mock=True)

    # After connecting if the optional signal is not filled it's set to None
    assert isinstance(device.signal_rw, SignalRW)


async def test_device_create_children_from_annotations_with_device_vectors():
    device = with_pvi_connector(Block4, "PREFIX:", name="test_device")
    await device.connect(mock=True)

    block_1_device = device.device
    assert (block_1_device, Format.CHILD) in device.get_readable_formats()
    block_2_device_vector = device.device_vector

    assert device.device_vector[1].name == "test_device-device_vector-1"
    assert device.device_vector[2].name == "test_device-device_vector-2"

    # create_children_from_annotiations should have made DeviceVectors
    # and an optional Block, but no signals
    assert hasattr(device, "device_vector")
    assert hasattr(device, "signal_rw")
    assert isinstance(block_2_device_vector, DeviceVector)
    assert isinstance(block_2_device_vector[1], Block1)
    assert len(device.device_vector) == 2
    assert isinstance(block_1_device, Block1)

    # The memory addresses have not changed
    assert device.device is block_1_device
    assert device.device_vector is block_2_device_vector


class NoSignalType(Device):
    a: SignalRW


class NoSignalTypeInVector(Device):
    a: DeviceVector[SignalRW]


class NoSignalTypeInMap(Device):
    a: DeviceMap[SignalRW]


@pytest.mark.parametrize("cls", [NoSignalType, NoSignalTypeInVector, NoSignalTypeInMap])
async def test_no_type_annotation_blocks(cls):
    with pytest.raises(TypeError) as exc:
        with_pvi_connector(cls, "PREFIX:")
    assert str(exc.value) == (
        f"{cls.__name__}.a: Expected SignalX or SignalR/W/RW[type], "
        "got <class 'ophyd_async.core._signal.SignalRW'>"
    )


@pytest.mark.parametrize(
    "mock_entry, expected_signal_type",
    [
        ({"r": "read_pv"}, SignalR),
        ({"r": "read_pv", "w": "write_pv"}, SignalRW),
        ({"rw": "read_and_write_pv"}, SignalRW),
        ({"w": "write_pv"}, SignalW),
        ({"x": "triggerable_pv"}, None),  # "x" entries are commands, not signals
        ({"invalid": "invalid_pv"}, None),
    ],
)
async def test_correctly_setting_signal_type_from_signal_details(
    mock_entry, expected_signal_type
):
    if not expected_signal_type:
        with pytest.raises(TypeError) as exc:
            SignalDetails.from_entry(mock_entry)
        assert "Can't process entry" in str(exc.value)
    else:
        details = SignalDetails.from_entry(mock_entry)
        assert details.signal_type == expected_signal_type


async def test_pvi_x_entry_creates_triggerable_command():
    """PVI 'x' entries should appear as TriggerableCommand in the PviTree.commands."""
    tree = PviTree(
        commands={"do_thing": "PREFIX:DoThing"},
        signals={},
    )
    assert tree.commands == {"do_thing": "PREFIX:DoThing"}

    # Verify that connecting a device with a TriggerableCommand annotation
    # using a PVI tree with an 'x' entry fills it correctly
    class CommandDevice(Device):
        do_thing: TriggerableCommand

    connector = PviDeviceConnector("PREFIX:")
    device = CommandDevice(connector=connector, name="cmd_device")
    connector.create_children_from_annotations(device)

    assert isinstance(device.do_thing, TriggerableCommand)

    connector.pvi_tree = tree
    connector.pvi_pv = "PREFIX:PVI"
    await device.connect(mock=True)
    # In mock mode the backend is a MockCommandBackend, not PvaCommandBackend
    assert isinstance(device.do_thing, TriggerableCommand)


class MapDeviceFromAnnotations(Device):
    device_map: DeviceMap[SignalR[float]]


async def test_device_map_is_empty_in_mock_mode():
    # A DeviceMap is created from its annotation but, unlike a DeviceVector, has
    # no fabricated mock children: its entries come from the served PVI tree, so
    # in mock mode (no tree) it connects empty. Its real, annotation-driven fill
    # is covered end-to-end against a live IOC in
    # tests/system_tests/epics/core/test_pvi_nested.py.
    async with init_devices(mock=True):
        test_device = with_pvi_connector(MapDeviceFromAnnotations, "PREFIX:")

    assert isinstance(test_device.device_map, DeviceMap)
    assert test_device.device_map.name == "test_device-device_map"
    assert len(test_device.device_map) == 0


class DirectVector(DeviceVector[Block5]):
    pass


class GenericVector(DeviceVector[DeviceT]):
    pass


class VectorOfGenericVector(GenericVector[Block5]):
    pass


class VectorSubclasses(Device):
    direct: DirectVector
    through_generic: VectorOfGenericVector


async def test_fill_entries_of_device_vector_subclasses_mock_mode():
    """Type the entries of a DeviceVector subclass, also through a generic base."""
    async with init_devices(mock=True):
        test_device = with_pvi_connector(VectorSubclasses, "PREFIX:")

    assert [type(entry) for entry in test_device.direct.values()] == [Block5, Block5]
    assert [type(entry) for entry in test_device.through_generic.values()] == [
        Block5,
        Block5,
    ]


class Writer(StandardReadable):
    frames_written: A[SignalR[int], Format.HINTED_SIGNAL]


class Writers(DeviceVector[Writer], StandardReadable):
    chunk_size: A[SignalRW[int], Format.CONFIG_SIGNAL]


class Odin(StandardReadable):
    writers: A[Writers, Format.CHILD]


async def test_a_declared_readable_device_vector_contributes_its_members_and_entries():
    """Read a connector-filled readable DeviceVector, alone and in its parent."""
    async with init_devices(mock=True):
        odin = with_pvi_connector(Odin, "PREFIX:")
    entries = ["odin-writers-1-frames_written", "odin-writers-2-frames_written"]

    for device in (odin, odin.writers):
        assert list(await device.read()) == entries
        assert list(await device.read_configuration()) == ["odin-writers-chunk_size"]
        assert device.hints == {"fields": entries}
