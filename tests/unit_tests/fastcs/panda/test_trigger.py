import asyncio

import numpy as np
import pytest
from pydantic import ValidationError
from scanspec.specs import Fly, Line

from ophyd_async.core import (
    DeviceVector,
    callback_on_mock_put,
    get_mock,
    init_devices,
    set_mock_value,
)
from ophyd_async.epics.motor import Motor
from ophyd_async.fastcs.core import fastcs_connector
from ophyd_async.fastcs.panda import (
    CommonPandaBlocks,
    InencBlock,
    PandaBitMux,
    PandaPcompDirection,
    PandaSeqWrite,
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
from ophyd_async.testing import ApproxTable, wait_for_pending_wakeups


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
    assert out.repeats == pytest.approx([1, 1, 1, 5, 1, 1, 1, 5, 1, 1, 1, 5])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_LT,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 25, 0, 0, 0, 275, 0, 0, 0, 25, 0])
    assert out.time1 == pytest.approx(
        [0, 0, 0, 900000, 0, 0, 0, 900000, 0, 0, 0, 900000]
    )
    assert out.time2 == pytest.approx(
        [0, 0, 0, 100000, 0, 0, 0, 100000, 0, 0, 0, 100000]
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
    assert out.repeats == pytest.approx([1, 1, 1, 3])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.POSA_GT,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 3, 0])
    assert out.time1 == pytest.approx([0, 0, 0, 1900000])
    assert out.time2 == pytest.approx([0, 0, 0, 100000])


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
    assert out.repeats == pytest.approx([1, 1, 3])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 0])
    assert out.time1 == pytest.approx([0, 0, 1900000])
    assert out.time2 == pytest.approx([0, 0, 100000])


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
    assert out.repeats == pytest.approx([1, 1, 1, 1, 1, 1, 1, 1, 1])
    assert out.trigger == [
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
        SeqTrigger.BITA_0,
        SeqTrigger.BITA_1,
        SeqTrigger.IMMEDIATE,
    ]
    assert out.position == pytest.approx([0, 0, 0, 0, 0, 0, 0, 0, 0])
    assert out.time1 == pytest.approx([0, 0, 1900000, 0, 0, 1900000, 0, 0, 1900000])
    assert out.time2 == pytest.approx([0, 0, 100000, 0, 0, 100000, 0, 0, 100000])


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


def _window_rows(compare: SeqTrigger, position: int) -> SeqTable:
    return (
        SeqTable.row(trigger=SeqTrigger.BITA_0)
        + SeqTable.row(trigger=SeqTrigger.BITA_1)
        + SeqTable.row(trigger=compare, position=position)
        + SeqTable.row(
            repeats=5,
            trigger=SeqTrigger.IMMEDIATE,
            time1=900000,
            time2=100000,
            outa1=True,
        )
    )


def _written_chunks(seq) -> list[tuple[PandaSeqWrite, SeqTable]]:
    """Pair each table_next_write put with the table put that follows it."""
    puts = [
        (name, args[0])
        for name, args, _ in get_mock(seq).mock_calls
        if name in ("table_next_write.put", "table.put")
    ]
    names = [name for name, _ in puts]
    assert names == ["table_next_write.put", "table.put"] * (len(puts) // 2)
    return [(puts[i][1], puts[i + 1][1]) for i in range(0, len(puts), 2)]


@pytest.fixture
def chunked_flyer(mock_panda, sim_x_motor, sim_y_motor, monkeypatch):
    """Return (flyer, logic, seq, info) for a scan written as 4 single-window
    chunks, with seq.active following seq.enable like the real PandA."""
    monkeypatch.setattr("ophyd_async.fastcs.panda._fly_logic.MAX_TABLE_ROWS", 4)
    seq = mock_panda.seq[1]
    callback_on_mock_put(
        seq.enable, lambda value: set_mock_value(seq.active, value == PandaBitMux.ONE)
    )
    logic = ScanSpecSeqTableFlyableLogic(
        seq,
        {
            sim_x_motor: PosOutScaleOffset(
                "INENC1.VAL",
                mock_panda.inenc[1].val_scale,
                mock_panda.inenc[1].val_offset,
            ),
        },
    )
    spec = Fly(1.0 @ (Line(sim_y_motor, 1, 2, 4) * ~Line(sim_x_motor, 1, 5, 5)))
    info = ScanSpecInfo(spec=spec, deadtime=0.1)
    return logic.with_device("seq_flyer"), logic, seq, info


async def _advance_table_line(seq, line: int):
    set_mock_value(seq.table_line, line)
    await wait_for_pending_wakeups()


async def test_seq_scanspec_appends_chunks_one_ahead(chunked_flyer):
    flyer, _, seq, info = chunked_flyer
    gt = _window_rows(SeqTrigger.POSA_GT, 25)
    lt = _window_rows(SeqTrigger.POSA_LT, 275)

    # prepare clears the table and queues the first two chunks
    await flyer.stage()
    await flyer.prepare(info)
    assert len(_written_chunks(seq)) == 2

    await flyer.kickoff()

    # Still in chunk 1 (lines 1-4): chunk 2 is already queued, so no refill
    await _advance_table_line(seq, 4)
    assert len(_written_chunks(seq)) == 2
    # Entering chunk 2 (line 5) keeps one chunk ahead by appending chunk 3
    await _advance_table_line(seq, 5)
    assert len(_written_chunks(seq)) == 3
    # Entering chunk 3 appends the final chunk
    await _advance_table_line(seq, 9)
    assert len(_written_chunks(seq)) == 4
    # Nothing left to write, so later lines don't trigger anything
    await _advance_table_line(seq, 13)

    set_mock_value(seq.active, False)
    await flyer.complete()

    # Exact puts: mode then rows, per chunk, finishing with APPEND_LAST
    chunks = _written_chunks(seq)
    assert [mode for mode, _ in chunks] == [
        PandaSeqWrite.APPEND,
        PandaSeqWrite.APPEND,
        PandaSeqWrite.APPEND,
        PandaSeqWrite.APPEND_LAST,
    ]
    for (_, rows), expected in zip(chunks, [gt, lt, gt, lt], strict=True):
        assert ApproxTable(expected) == rows
    # Invariants: chunks fit the table and together trigger every point
    assert all(len(rows) <= 4 for _, rows in chunks)
    triggered = sum(
        int(r)
        for _, rows in chunks
        for r, t in zip(rows.repeats, rows.trigger, strict=True)
        if t == SeqTrigger.IMMEDIATE
    )
    assert triggered == 4 * 5  # 4 lines of 5 points


async def test_seq_scanspec_single_chunk_writes_append_last(
    mock_panda, sim_x_motor, sim_y_motor
):
    seq = mock_panda.seq[1]
    callback_on_mock_put(
        seq.enable, lambda value: set_mock_value(seq.active, value == PandaBitMux.ONE)
    )
    flyer = ScanSpecSeqTableFlyableLogic(seq).with_device("seq_flyer")
    spec = Fly(1.0 @ (Line(sim_y_motor, 1, 2, 3) * ~Line(sim_x_motor, 1, 5, 5)))
    await flyer.stage()
    await flyer.prepare(ScanSpecInfo(spec=spec, deadtime=0.1))
    await flyer.kickoff()
    await _advance_table_line(seq, 100)
    set_mock_value(seq.active, False)
    await flyer.complete()

    chunks = _written_chunks(seq)
    assert [mode for mode, _ in chunks] == [PandaSeqWrite.APPEND_LAST]


async def test_seq_scanspec_complete_raises_if_sequencer_stops_early(chunked_flyer):
    flyer, _, seq, info = chunked_flyer
    await flyer.stage()
    await flyer.prepare(info)
    await flyer.kickoff()
    # Sequencer finishes before the monitor gets a chance to append chunks 3-4
    set_mock_value(seq.active, False)
    with pytest.raises(RuntimeError, match="did not complete for 10 points"):
        await flyer.complete()


async def test_seq_scanspec_stop_mid_scan_stops_appending(chunked_flyer):
    flyer, logic, seq, info = chunked_flyer
    await flyer.stage()
    await flyer.prepare(info)
    await flyer.kickoff()

    await logic.ensure_stopped()
    assert await seq.active.get_value() is False
    await _advance_table_line(seq, 100)

    assert len(_written_chunks(seq)) == 2


@pytest.mark.parametrize("missing", ["table_next_write", "table_clear"])
async def test_seq_scanspec_missing_signal_errors(chunked_flyer, missing):
    flyer, _, seq, info = chunked_flyer
    object.__setattr__(seq, missing, None)
    with pytest.raises(RuntimeError, match=f"{missing} signal is not available"):
        await flyer.stage()
        await flyer.prepare(info)
        await flyer.kickoff()
        set_mock_value(seq.active, False)
        await flyer.complete()
