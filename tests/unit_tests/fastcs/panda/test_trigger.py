import asyncio

import numpy as np
import pytest
from pydantic import ValidationError
from scanspec.specs import Fly, Line

from ophyd_async.core import DeviceVector, init_devices, set_mock_value
from ophyd_async.epics.motor import Motor
from ophyd_async.fastcs.core import fastcs_connector
from ophyd_async.fastcs.panda import (
    CommonPandaBlocks,
    InencBlock,
    PandaPcompDirection,
    PandaTimeUnits,
    PcompInfo,
    PosOutScaleOffset,
    ScanSpecInfo,
    ScanSpecSeqTableFlyableLogic,
    SeqTable,
    SeqTableInfo,
    SeqTrigger,
    StaticPcompFlyableLogic,
    StaticSeqTableFlyableLogic,
)


@pytest.fixture
async def mock_panda():
    class Panda(CommonPandaBlocks):
        inenc: DeviceVector[InencBlock]

        def __init__(self, uri: str, name: str = ""):
            super().__init__(name=name, connector=fastcs_connector(uri, self))

    async with init_devices(mock=True):
        mock_panda = Panda("PANDAQSRV:", "mock_panda")
    set_mock_value(mock_panda.inenc[1].val_scale, 0.02)
    set_mock_value(mock_panda.inenc[1].val_offset, 0.0)
    set_mock_value(mock_panda.inenc[2].val_scale, 0.2)
    set_mock_value(mock_panda.inenc[2].val_offset, 0.0)
    assert mock_panda.name == "mock_panda"
    return mock_panda


async def test_from_inenc(mock_panda):
    panda = mock_panda
    number = 1
    pos_out_scale_offset = PosOutScaleOffset.from_inenc(panda, number)
    assert pos_out_scale_offset.name == "INENC1.VAL"
    assert await pos_out_scale_offset.scale.get_value() == 0.02
    assert await pos_out_scale_offset.offset.get_value() == 0.0


@pytest.mark.parametrize(
    "has_units, expected_prescale", [(True, 5.0), (False, 5e-6)], ids=["us", "s"]
)
async def test_seq_table_trigger_logic(mock_panda, has_units, expected_prescale):
    seq = mock_panda.seq[1]
    if not has_units:
        # Newer PandA servers drop prescale_units and fix prescale to seconds
        seq.prescale_units = None
    trigger_logic = StaticSeqTableFlyableLogic(seq)
    seq_table = (
        SeqTable.row(outa1=True, outa2=True)
        + SeqTable.row(outa1=False, outa2=False)
        + SeqTable.row(outa1=True, outa2=False)
        + SeqTable.row(outa1=False, outa2=True)
    )
    seq_table_info = SeqTableInfo(sequence_table=seq_table, repeats=1, prescale_as_us=5)

    async def set_active(value: bool):
        await asyncio.sleep(0.1)
        set_mock_value(mock_panda.seq[1].active, value)

    flyer = trigger_logic.with_device()
    await flyer.stage()
    await flyer.prepare(seq_table_info)
    await asyncio.gather(flyer.kickoff(), set_active(True))
    await asyncio.gather(flyer.complete(), set_active(False))
    assert await seq.prescale.get_value() == pytest.approx(expected_prescale)
    if seq.prescale_units is not None:
        assert await seq.prescale_units.get_value() == PandaTimeUnits.US


@pytest.fixture
async def sim_x_motor():
    async with init_devices(mock=True):
        sim_motor = Motor("BLxxI-MO-STAGE-01:X", name="sim_x_motor")

    yield sim_motor


@pytest.fixture
async def sim_y_motor():
    async with init_devices(mock=True):
        sim_motor = Motor("BLxxI-MO-STAGE-01:Y", name="sim_x_motor")

    yield sim_motor


async def test_seq_scanspec_trigger_logic(mock_panda, sim_x_motor, sim_y_motor) -> None:
    spec = Fly(1.0 @ (Line(sim_y_motor, 1, 2, 3) * ~Line(sim_x_motor, 1, 5, 5)))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    trigger_logic = ScanSpecSeqTableFlyableLogic(
        mock_panda.seq[1],
        {
            sim_x_motor: PosOutScaleOffset(
                "INENC1.VAL",
                mock_panda.inenc[1].val_scale,
                mock_panda.inenc[1].val_offset,
            ),
            sim_y_motor: PosOutScaleOffset(
                "INENC2.VAL",
                mock_panda.inenc[2].val_scale,
                mock_panda.inenc[2].val_offset,
            ),
        },
    )
    async for _ in trigger_logic.prepare_to_fly("", info, None):
        pass
    out = await trigger_logic.seq.table.get_value()
    assert out.repeats == pytest.approx([1, 1, 1, 1, 5, 1, 1, 1, 1, 5, 1, 1, 1, 1, 5])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_LT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx(
        [0, 0, 25, 0, 0, 0, 0, 275, 0, 0, 0, 0, 25, 0, 0]
    )
    assert out.time1 == pytest.approx(
        [0, 0, 0, 50000, 900000, 0, 0, 0, 50000, 900000, 0, 0, 0, 50000, 900000]
    )
    assert out.time2 == pytest.approx(
        [0, 0, 0, 0, 100000, 0, 0, 0, 0, 100000, 0, 0, 0, 0, 100000]
    )


async def test_seq_scanspec_trigger_logic_no_gaps(
    mock_panda, sim_x_motor, sim_y_motor
) -> None:
    spec = Fly(2.0 @ (Line(sim_y_motor, 1, 2, 3)))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    trigger_logic = ScanSpecSeqTableFlyableLogic(
        mock_panda.seq[1],
        {
            sim_y_motor: PosOutScaleOffset(
                "INENC2.VAL",
                mock_panda.inenc[2].val_scale,
                mock_panda.inenc[2].val_offset,
            )
        },
    )
    async for _ in trigger_logic.prepare_to_fly("", info, None):
        pass
    out = await trigger_logic.seq.table.get_value()
    assert out.repeats == pytest.approx([1, 1, 1, 1, 3])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 3, 0, 0])
    assert out.time1 == pytest.approx([0, 0, 0, 50000, 1900000])
    assert out.time2 == pytest.approx([0, 0, 0, 0, 100000])


async def test_seq_scanspec_trigger_logic_duration_error(
    mock_panda, sim_x_motor, sim_y_motor
) -> None:
    spec = Fly(Line(sim_y_motor, 1, 2, 3) * ~Line(sim_x_motor, 1, 5, 5))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    trigger_logic = ScanSpecSeqTableFlyableLogic(
        mock_panda.seq[1],
        {
            sim_x_motor: PosOutScaleOffset(
                "INENC1.VAL",
                mock_panda.inenc[1].val_scale,
                mock_panda.inenc[1].val_offset,
            ),
            sim_y_motor: PosOutScaleOffset(
                "INENC2.VAL",
                mock_panda.inenc[2].val_scale,
                mock_panda.inenc[2].val_offset,
            ),
        },
    )
    with pytest.raises(RuntimeError, match="Slice must have duration"):
        async for _ in trigger_logic.prepare_to_fly("", info, None):
            pass


async def test_seq_scanspec_trigger_logic_motor_not_passed(
    mock_panda, sim_x_motor, sim_y_motor
) -> None:
    spec = Fly(2.0 @ (Line(sim_y_motor, 1, 2, 3)))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    trigger_logic = ScanSpecSeqTableFlyableLogic(
        mock_panda.seq[1],
        {
            sim_x_motor: PosOutScaleOffset(
                "INENC1.VAL",
                mock_panda.inenc[1].val_scale,
                mock_panda.inenc[1].val_offset,
            )
        },
    )
    async for _ in trigger_logic.prepare_to_fly("", info, None):
        pass
    out = await trigger_logic.seq.table.get_value()
    assert out.repeats == pytest.approx([1, 1, 1, 3])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 0, 0])
    assert out.time1 == pytest.approx([0, 0, 50000, 1900000])
    assert out.time2 == pytest.approx([0, 0, 0, 100000])


async def test_seq_scanspec_trigger_logic_equal(
    mock_panda, sim_x_motor, sim_y_motor
) -> None:
    spec = 2.0 @ (Line(sim_x_motor, 1, 2, 3))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    trigger_logic = ScanSpecSeqTableFlyableLogic(
        mock_panda.seq[1],
        {
            sim_x_motor: PosOutScaleOffset(
                "INENC1.VAL",
                mock_panda.inenc[1].val_scale,
                mock_panda.inenc[1].val_offset,
            )
        },
    )
    async for _ in trigger_logic.prepare_to_fly("", info, None):
        pass
    out = await trigger_logic.seq.table.get_value()
    assert out.repeats == pytest.approx([1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    assert out.time1 == pytest.approx(
        [0, 0, 50000, 1900000, 0, 0, 50000, 1900000, 0, 0, 50000, 1900000]
    )
    assert out.time2 == pytest.approx(
        [0, 0, 0, 100000, 0, 0, 0, 100000, 0, 0, 0, 100000]
    )


async def test_pcomp_trigger_logic(mock_panda):
    trigger_logic = StaticPcompFlyableLogic(mock_panda.pcomp[1])
    pcomp_info = PcompInfo(
        start_position=0,
        pulse_width=1,
        rising_edge_step=1,
        number_of_pulses=5,
        direction=PandaPcompDirection.POSITIVE,
    )

    async def set_active(value: bool):
        await asyncio.sleep(0.1)
        set_mock_value(mock_panda.pcomp[1].active, value)

    flyer = trigger_logic.with_device()
    await flyer.stage()
    await flyer.prepare(pcomp_info)
    await asyncio.gather(flyer.kickoff(), set_active(True))
    await asyncio.gather(flyer.complete(), set_active(False))


@pytest.mark.parametrize(
    ["kwargs", "error_msg"],
    [
        (
            {
                "sequence_table_factory": lambda: SeqTable.row(outc2=True),
                "repeats": 0,
                "prescale_as_us": -1,
            },
            "Input should be greater than or equal to 0 "
            "[type=greater_than_equal, input_value=-1, input_type=int]",
        ),
        (
            {
                "sequence_table_factory": lambda: (
                    SeqTable.row(outc2=True)
                    + SeqTable.row(outc2=False)
                    + SeqTable.row(outc2=True)
                    + SeqTable.row(outc2=False)
                ),
                "repeats": -1,
            },
            "Input should be greater than or equal to 0 "
            "[type=greater_than_equal, input_value=-1, input_type=int]",
        ),
        (
            {
                "sequence_table_factory": lambda: 1,
                "repeats": 1,
            },
            "Assertion failed, Cannot construct Table from 1 "
            "[type=assertion_error, input_value=1, input_type=int]",
        ),
    ],
)
def test_malformed_seq_table_info(kwargs, error_msg):
    with pytest.raises(ValidationError) as exc:
        SeqTableInfo(sequence_table=kwargs.pop("sequence_table_factory")(), **kwargs)
    assert error_msg in str(exc.value)


def test_malformed_trigger_in_seq_table():
    def full_seq_table(trigger):
        return SeqTable(
            repeats=np.array([1], dtype=np.uint16),
            trigger=trigger,
            position=np.array([1], dtype=np.int32),
            time1=np.array([1], dtype=np.uint32),
            outa1=np.array([1], dtype=np.bool_),
            outb1=np.array([1], dtype=np.bool_),
            outc1=np.array([1], dtype=np.bool_),
            outd1=np.array([1], dtype=np.bool_),
            oute1=np.array([1], dtype=np.bool_),
            outf1=np.array([1], dtype=np.bool_),
            time2=np.array([1], dtype=np.uint32),
            outa2=np.array([1], dtype=np.bool_),
            outb2=np.array([1], dtype=np.bool_),
            outc2=np.array([1], dtype=np.bool_),
            outd2=np.array([1], dtype=np.bool_),
            oute2=np.array([1], dtype=np.bool_),
            outf2=np.array([1], dtype=np.bool_),
        )

    for attempted_table in [
        np.array(["A"], dtype="U32"),
        np.array(["Immediate"], dtype="U32"),
        {"Immediate"},
    ]:
        with pytest.raises(ValidationError) as exc:
            full_seq_table(attempted_table)
        assert "Input should be an instance of Sequence" in str(exc)

    with pytest.raises(ValidationError) as exc:
        full_seq_table(["A"])
    assert (
        "Input should be 'Immediate', 'BITA=0', 'BITA=1', 'BITB=0', 'BITB=1', "
        "'BITC... [type=enum, input_value='A', input_type=str]"
    ) in str(exc)

    # Pydantic is able to infer type from these
    table = full_seq_table([SeqTrigger.IMMEDIATE])
    assert table.trigger == ["Immediate"] == [SeqTrigger.IMMEDIATE]
    table = full_seq_table(["Immediate"])
    assert table.trigger == ["Immediate"] == [SeqTrigger.IMMEDIATE]
