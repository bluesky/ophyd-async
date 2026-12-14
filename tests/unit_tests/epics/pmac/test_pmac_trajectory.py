import asyncio
from unittest.mock import AsyncMock, call, patch

import numpy as np
import pytest
from scanspec.specs import Fly, Line

from ophyd_async.core import (
    DEFAULT_TIMEOUT,
    callback_on_mock_execute,
    callback_on_mock_put,
    get_mock,
    get_mock_execute,
    mock_puts_blocked,
    set_and_wait_for_value,
    set_callback_filter,
    set_mock_value,
)
from ophyd_async.epics.motor import Motor

# PmacScanInfo/PmacTrajectoryFlyableLogic are already public - use the
# public path rather than the private module they happen to be defined in.
from ophyd_async.epics.pmac import PmacIO, PmacScanInfo, PmacTrajectoryFlyableLogic

# PmacExecuteState (a status enum PmacTrajectoryFlyableLogic compares
# against internally) and _PmacMotorInfo (an internal dataclass of
# computed per-motor accel/resolution numbers, built via its own
# from_motors() classmethod - not something a caller constructs) are both
# genuinely internal to trajectory generation, not part of the public
# get/set/prepare surface PmacTrajectoryFlyableLogic exposes - checked,
# nothing here looks missing from the public interface.
from ophyd_async.epics.pmac._pmac_trajectory import (  # noqa: PLC2701
    PmacExecuteState,  # noqa: PLC2701
    PmacStatus,
)
from ophyd_async.epics.pmac._utils import (  # noqa: PLC2701
    _PmacMotorInfo,  # noqa: PLC2701
)
from ophyd_async.testing import wait_for_pending_wakeups


async def test_pmac_prepare(sim_motors: tuple[PmacIO, Motor, Motor]):
    pmac_io, sim_x_motor, _ = sim_motors
    spec = Fly(2.0 @ Line(sim_x_motor, 1, 5, 2))
    value = PmacScanInfo(spec=spec, ramp_time=None, turnaround_time=None)
    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    await flyer.stage()
    await flyer.prepare(value)

    assert await pmac_io.coord[1].cs_axis_setpoint[7].get_value() == -1.2

    assert await pmac_io.trajectory.positions[7].get_value() == pytest.approx(
        [-1.0, 1.0, 3.0, 5.0, 7.0, 7.2]
    )

    assert await pmac_io.trajectory.velocities[7].get_value() == pytest.approx(
        [2.0, 2.0, 2.0, 2.0, 2.0, 0]
    )

    assert await pmac_io.trajectory.time_array.get_value() == pytest.approx(
        [200000, 1000000, 1000000, 1000000, 1000000, 200000]
    )

    assert await pmac_io.trajectory.points_to_build.get_value() == 6


async def test_pmac_prepare_with_configured_ramp(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, sim_x_motor, _ = sim_motors
    spec = Fly(2.0 @ Line(sim_x_motor, 1, 5, 2))
    value = PmacScanInfo(spec=spec, ramp_time=2, turnaround_time=None)
    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    await flyer.stage()
    await flyer.prepare(value)

    assert await pmac_io.coord[1].cs_axis_setpoint[7].get_value() == -3.0

    assert await pmac_io.trajectory.positions[7].get_value() == pytest.approx(
        [-1.0, 1.0, 3.0, 5.0, 7.0, 7.2]
    )

    assert await pmac_io.trajectory.velocities[7].get_value() == pytest.approx(
        [2.0, 2.0, 2.0, 2.0, 2.0, 0]
    )

    assert await pmac_io.trajectory.time_array.get_value() == pytest.approx(
        [2000000, 1000000, 1000000, 1000000, 1000000, 200000]
    )

    assert await pmac_io.trajectory.points_to_build.get_value() == 6


async def test_pmac_prepare_with_configured_ramp_and_turnaround(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, sim_x_motor, _ = sim_motors
    spec = Fly(2.0 @ (2 * ~Line(sim_x_motor, 1, 5, 2)))
    value = PmacScanInfo(spec=spec, ramp_time=2, turnaround_time=3)
    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    await flyer.stage()
    await flyer.prepare(value)

    assert await pmac_io.coord[1].cs_axis_setpoint[7].get_value() == -3.0

    assert await pmac_io.trajectory.positions[7].get_value() == pytest.approx(
        [
            -1.0,
            1.0,
            3.0,
            5.0,
            7.0,
            7.2,
            7.2,
            7.0,
            5.0,
            3.0,
            1.0,
            -1,
            -1.2,
        ]
    )

    assert await pmac_io.trajectory.velocities[7].get_value() == pytest.approx(
        [
            2.0,
            2.0,
            2.0,
            2.0,
            2.0,
            0.0,
            0.0,
            -2.0,
            -2.0,
            -2.0,
            -2.0,
            -2.0,
            0.0,
        ]
    )

    assert await pmac_io.trajectory.time_array.get_value() == pytest.approx(
        [
            2000000,
            1000000,
            1000000,
            1000000,
            1000000,
            200000,
            2600000,
            200000,
            1000000,
            1000000,
            1000000,
            1000000,
            200000,
        ]
    )

    assert await pmac_io.trajectory.points_to_build.get_value() == 13


@pytest.mark.parametrize(
    "x_pos, y_pos, expected_timeout",
    [
        # No cruise, just acceleration
        (1.25, 1, 10.712),
        # Intermediate cruise
        (-10, -5, 12.004),
    ],
)
async def test_pmac_move_to_start(
    x_pos, y_pos, expected_timeout, sim_motors: tuple[PmacIO, Motor, Motor]
):
    pmac_io, sim_x_motor, sim_y_motor = sim_motors
    motor_info = _PmacMotorInfo(
        "CS1",
        1,
        {sim_x_motor: 7, sim_y_motor: 8},
        {sim_x_motor: 10, sim_y_motor: 20},
        {sim_x_motor: 10, sim_y_motor: 10},
        {sim_x_motor: -20, sim_y_motor: -20},
        {sim_x_motor: 20, sim_y_motor: 20},
    )
    coord = pmac_io.coord[motor_info.cs_number]
    ramp_up_position = {sim_x_motor: np.float64(x_pos), sim_y_motor: np.float64(y_pos)}
    pmac_trajectory = PmacTrajectoryFlyableLogic(pmac_io)

    # Wrap set_and_wait_for_value to check passed arguments
    with patch(
        "ophyd_async.epics.pmac._pmac_trajectory.set_and_wait_for_value",
        wraps=set_and_wait_for_value,
    ) as spy_set_and_wait_for_value:
        await pmac_trajectory._move_to_start(motor_info, ramp_up_position)

        coord_mock_calls = get_mock(coord).mock_calls

        assert coord_mock_calls[0] == call.defer_moves.put(True)
        assert coord_mock_calls[1] == (
            "cs_axis_setpoint.7.put",
            (np.float64(x_pos)),
            {},
        )
        assert coord_mock_calls[2] == (
            "cs_axis_setpoint.8.put",
            (np.float64(y_pos)),
            {},
        )
        assert coord_mock_calls[3] == call.defer_moves.put(False)

        # All motors should have the same move timeout
        assert all(
            call_.kwargs["set_timeout"] == expected_timeout
            for call_ in spy_set_and_wait_for_value.mock_calls
        )


async def test_pmac_trajectory_kickoff(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, sim_x_motor, sim_y_motor = sim_motors

    # We append once, so mock successful execution after an append
    callback_on_mock_execute(
        pmac_io.trajectory.append_profile,
        lambda: set_mock_value(pmac_io.trajectory.execute_profile, False),
    )
    set_mock_value(pmac_io.trajectory.execute_status, PmacStatus.SUCCESS)

    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    spec = Fly(2.0 @ (Line(sim_y_motor, 1, 5, 2) * ~Line(sim_x_motor, 1, 5, 2)))
    value = PmacScanInfo(spec=spec, ramp_time=None, turnaround_time=None)
    with patch("ophyd_async.epics.pmac._pmac_trajectory.PMAC_SLICE_SIZE", 2):
        # This will prepare the buffer with 2 frames of info
        await flyer.stage()
        await flyer.prepare(value)
        # This will consume another 2 frames
        set_mock_value(
            pmac_io.trajectory.total_points, 2
        )  # Only one value in observe_value(total_points)
        await flyer.kickoff()  # Executes trajectory, appending once
        await flyer.complete()  # Block until trajectory is complete

    sim_y_motor_position_arrays = [
        np.array(call.args[0])
        for call in get_mock(pmac_io.trajectory.positions[7]).mock_calls
    ]

    sim_x_motor_position_arrays = [
        np.array(call.args[0])
        for call in get_mock(pmac_io.trajectory.positions[8]).mock_calls
    ]

    # Appended to buffer once in prepare and once after kickoff
    assert len(sim_x_motor_position_arrays) == len(sim_y_motor_position_arrays) == 2

    assert np.concatenate(sim_y_motor_position_arrays) == pytest.approx(
        [
            -1.0,
            1.0,
            3.0,
            5.0,
            7.0,
            7.2,
            7.2,
            7.2,
            7.0,
            5.0,
            3.0,
            1.0,
            -1,
            -1.2,
        ]
    )
    assert np.concatenate(sim_x_motor_position_arrays) == pytest.approx(
        [
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.395,
            3.0,
            4.605,
            5.0,
            5.0,
            5.0,
            5.0,
            5.0,
            5.0,
        ],
        1e-3,
    )

    sim_y_motor_velocity_arrays = [
        np.array(call.args[0])
        for call in get_mock(pmac_io.trajectory.velocities[7]).mock_calls
    ]

    sim_x_motor_velocity_arrays = [
        np.array(call.args[0])
        for call in get_mock(pmac_io.trajectory.velocities[8]).mock_calls
    ]

    assert np.concatenate(sim_y_motor_velocity_arrays) == pytest.approx(
        [
            2.0,
            2.0,
            2.0,
            2.0,
            2.0,
            0.0,
            0.0,
            0.0,
            -2.0,
            -2.0,
            -2.0,
            -2.0,
            -2.0,
            0.0,
        ]
    )
    assert np.concatenate(sim_x_motor_velocity_arrays) == pytest.approx(
        [
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            3.951,
            8.888,
            3.951,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
        ],
        1e-3,
    )


@pytest.mark.parametrize("run_up_ends_by", ["timeout", "unstage"])
async def test_pmac_kickoff_that_fails_during_run_up_stops_the_trajectory(
    sim_motors: tuple[PmacIO, Motor, Motor], run_up_ends_by: str
):
    pmac_io, sim_x_motor, sim_y_motor = sim_motors
    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    spec = Fly(2.0 @ (Line(sim_y_motor, 1, 5, 2) * ~Line(sim_x_motor, 1, 5, 2)))
    value = PmacScanInfo(spec=spec, ramp_time=None, turnaround_time=None)
    positions = get_mock(pmac_io.trajectory.positions[7])
    with patch("ophyd_async.epics.pmac._pmac_trajectory.SLICE_SIZE", 2):
        await flyer.stage()
        await flyer.prepare(value)
        appends = len(positions.mock_calls)
        # Keep the trajectory executing so it would go on appending
        with mock_puts_blocked(pmac_io.trajectory.execute_profile):
            if run_up_ends_by == "timeout":
                with patch(
                    "ophyd_async.epics.pmac._pmac_trajectory.wait_for_value",
                    AsyncMock(side_effect=TimeoutError),
                ):
                    with pytest.raises(TimeoutError):
                        await flyer.kickoff()
            else:
                status = flyer.kickoff()
                await wait_for_pending_wakeups()
                await flyer.unstage()
                with pytest.raises(asyncio.CancelledError):
                    await status
            # A trajectory still running would refill the buffer as it empties
            set_mock_value(pmac_io.trajectory.total_points, 2)
            await wait_for_pending_wakeups()
    assert len(positions.mock_calls) == appends


async def test_pmac_trajectory_stage(sim_motors: tuple[PmacIO, Motor, Motor]):
    pmac_io, _, _ = sim_motors
    logic = PmacTrajectoryFlyableLogic(pmac_io)
    flyer = logic.with_device()
    mock_pmac_trajectory_io = get_mock(logic.pmac.trajectory)
    await flyer.stage()

    # Check that all axes are then set not be used
    assert all(
        get_mock(axis).put.assert_called_once_with(False) is None
        for axis in logic.pmac.trajectory.use_axis.values()
    )

    # Check that an empty trajectory is then executed
    assert mock_pmac_trajectory_io.mock_calls[
        len(logic.pmac.trajectory.use_axis) :
    ] == [
        call.time_array.put(np.array([0])),
        call.user_array.put(np.array([8])),
        call.points_to_build.put(1),
        call.build_profile.execute(),
        call.execute_profile.put(True),
    ]

    # Stopping with no prepared trajectory leaves the CS alone
    assert get_mock(pmac_io.coord[1]).mock_calls == []


async def test_pmac_trajectory_unstage(sim_motors: tuple[PmacIO, Motor, Motor]):
    pmac_io, _, _ = sim_motors
    logic = PmacTrajectoryFlyableLogic(pmac_io)
    logic.ensure_stopped = AsyncMock()
    flyer = logic.with_device()
    await flyer.unstage()
    # Unstage stops even though it was not prepared since stage
    logic.ensure_stopped.assert_awaited_once()


@pytest.fixture
async def prepared_logic(sim_motors: tuple[PmacIO, Motor, Motor]):
    pmac_io, sim_x_motor, sim_y_motor = sim_motors
    logic = PmacTrajectoryFlyableLogic(pmac_io)
    spec = Fly(2.0 @ (Line(sim_x_motor, 1, 5, 2) * Line(sim_y_motor, 1, 5, 2)))
    flyer = logic.with_device()
    await flyer.stage()
    await flyer.prepare(PmacScanInfo(spec=spec, ramp_time=None, turnaround_time=None))
    return logic


async def test_trajectory_stop_if_running(
    sim_motors: tuple[PmacIO, Motor, Motor], prepared_logic: PmacTrajectoryFlyableLogic
):
    pmac_io, _, sim_y_motor = sim_motors
    coord = pmac_io.coord[1]
    abort_profile_mock = get_mock_execute(pmac_io.trajectory.abort_profile)
    abort_mock = get_mock_execute(coord.abort)

    # Only the CS aborted as there is no running trajectory
    await prepared_logic.ensure_stopped()
    abort_profile_mock.assert_not_awaited()
    abort_mock.assert_awaited_once_with()
    abort_mock.reset_mock()

    # Mocking that trajectory is executing and a motor is moving
    set_mock_value(pmac_io.trajectory.execute_state, PmacExecuteState.EXECUTING)
    set_mock_value(sim_y_motor.motor_done_move, 0)
    callback_on_mock_execute(
        pmac_io.trajectory.abort_profile,
        lambda: set_mock_value(pmac_io.trajectory.execute_state, PmacExecuteState.DONE),
    )
    callback_on_mock_execute(
        coord.abort, lambda: set_mock_value(sim_y_motor.motor_done_move, 1)
    )

    # Both aborted as there is now a running trajectory and a moving motor
    await prepared_logic.ensure_stopped()
    abort_profile_mock.assert_awaited_once_with()
    abort_mock.assert_awaited_once_with()


async def test_unstage_during_move_to_start_aborts(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, sim_x_motor, _ = sim_motors
    coord = pmac_io.coord[1]
    value = PmacScanInfo(
        spec=Fly(2.0 @ Line(sim_x_motor, 1, 5, 2)), ramp_time=None, turnaround_time=None
    )
    flyer = PmacTrajectoryFlyableLogic(pmac_io).with_device()
    await flyer.stage()
    events: list[str] = []
    moves_released = asyncio.Event()

    def on_defer_moves(held: bool) -> None:
        events.append(f"defer_moves {held}")
        if not held:
            moves_released.set()

    callback_on_mock_put(coord.defer_moves, on_defer_moves)
    # The CS moves the motor, and stays moving until it is aborted
    callback_on_mock_put(
        coord.cs_axis_setpoint[7],
        lambda _: set_mock_value(sim_x_motor.motor_done_move, 0),
    )

    def abort() -> None:
        events.append("abort")
        set_mock_value(sim_x_motor.motor_done_move, 1)

    callback_on_mock_execute(coord.abort, abort)

    with mock_puts_blocked(coord.cs_axis_setpoint[7]):
        prepare_status = flyer.prepare(value)
        # Prepare has released the held moves, so the motor is moving and the
        # setpoint put that started it is still blocked
        await asyncio.wait_for(moves_released.wait(), DEFAULT_TIMEOUT)
        assert not prepare_status.done
        await flyer.unstage()

    # Unstage cancels the prepare, then aborts the CS
    with pytest.raises(asyncio.CancelledError):
        await prepare_status
    assert events == ["defer_moves True", "defer_moves False", "abort"]
    assert await sim_x_motor.motor_done_move.get_value() == 1


@pytest.mark.parametrize(
    "defer_moves, motors_moving, expected_events",
    [
        # Moves just released but not yet started by the driver
        (False, False, ["abort"]),
        (False, True, ["abort"]),
        (True, False, ["defer_moves False", "abort"]),
    ],
)
async def test_stop_always_aborts_cs_releasing_held_moves_first(
    defer_moves: bool,
    motors_moving: bool,
    expected_events: list[str],
    sim_motors: tuple[PmacIO, Motor, Motor],
    prepared_logic: PmacTrajectoryFlyableLogic,
):
    pmac_io, _, sim_y_motor = sim_motors
    coord = pmac_io.coord[1]
    set_mock_value(coord.defer_moves, defer_moves)
    set_mock_value(sim_y_motor.motor_done_move, 0 if motors_moving else 1)
    events: list[str] = []
    callback_on_mock_put(coord.defer_moves, lambda v: events.append(f"defer_moves {v}"))

    def abort() -> None:
        events.append("abort")
        set_mock_value(sim_y_motor.motor_done_move, 1)

    callback_on_mock_execute(coord.abort, abort)

    await prepared_logic.ensure_stopped()

    assert events == expected_events


async def test_trajectory_raises_if_profile_status_not_in_good_state(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, _, _ = sim_motors
    set_mock_value(pmac_io.trajectory.execute_message, "Failed to execute")
    set_mock_value(pmac_io.trajectory.execute_status, PmacStatus.FAILURE)
    pmac_trajectory = PmacTrajectoryFlyableLogic(pmac_io)
    with pytest.raises(
        ValueError,
        match="PMAC profile sim_pmac-trajectory-execute_status "
        "'Failure' is not in good end state of "
        "'Success'. Message reported from pmac is: "
        "'Failed to execute'",
    ):
        await pmac_trajectory._check_profile_status(
            pmac_io.trajectory.execute_status,
            pmac_io.trajectory.execute_message,
            timeout=0.02,
        )


async def test_pmac_ensure_trajectory_complete_raises_if_cannot_monitor(
    sim_motors: tuple[PmacIO, Motor, Motor],
):
    pmac_io, _, _ = sim_motors
    pmac_trajectory = PmacTrajectoryFlyableLogic(pmac_io)

    set_callback_filter(pmac_io.trajectory.execute_status, lambda v: None)

    with pytest.raises(TimeoutError, match="Could not monitor PMAC status:"):
        await pmac_trajectory._check_profile_status(
            pmac_io.trajectory.execute_status,
            pmac_io.trajectory.execute_message,
            timeout=0.02,
        )
