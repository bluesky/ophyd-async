import asyncio
import contextlib
import re
from unittest.mock import Mock, patch

import pytest
from bluesky.protocols import Reading

from ophyd_async.core import (
    CALCULATE_TIMEOUT,
    DEFAULT_TIMEOUT,
    Device,
    DeviceMock,
    FlyMotorInfo,
    StoppedError,
    callback_on_mock_put,
    default_mock_class,
    get_mock,
    get_mock_put,
    init_devices,
    set_mock_precision,
    set_mock_put_proceeds,
    set_mock_units,
    set_mock_value,
    soft_signal_rw,
    wait_for_value,
)
from ophyd_async.epics.motor import (
    Motor,
    MotorAlarmError,
    MotorLimitsError,
    VeloAndAcclRespectingMotorMock,
)
from ophyd_async.testing import (
    StatusWatcher,
    wait_for_pending_wakeups,
)


@pytest.fixture
async def motor():
    # Opt out of the default mocking behaviour so we can test it
    # better below
    motor = Motor("BLxxI-MO-TABLE-01:X", name="motor")
    await motor.connect(mock=DeviceMock())

    set_mock_units(motor.user_readback, "mm")
    set_mock_precision(motor.user_readback, 3)
    set_mock_value(motor.velocity, 1)
    # Widen limits to accommodate ramp distances in fly scan trajectories
    # (Previously dial limits were 0,0 which skipped all limit checks)
    set_mock_value(motor.low_limit_travel, -11)
    set_mock_value(motor.high_limit_travel, 21)
    set_mock_value(motor.dial_low_limit_travel, -11)
    set_mock_value(motor.dial_high_limit_travel, 21)
    # Not moving, and a STOP stops it
    set_mock_value(motor.motor_done_move, 1)
    callback_on_mock_put(
        motor.motor_stop, lambda _: set_mock_value(motor.motor_done_move, 1)
    )
    yield motor


@pytest.fixture
async def velo_and_accl_respecting_motor():
    motor = Motor("BLxxI-MO-TABLE-01:X", name="motor")
    await motor.connect(mock=VeloAndAcclRespectingMotorMock())
    yield motor


async def test_motor_moving_well(motor: Motor) -> None:
    set_mock_put_proceeds(motor.user_setpoint, False)
    s = motor.set(0.55)
    watcher = StatusWatcher(s)
    await watcher.wait_for_call(
        name="motor",
        current=0.0,
        initial=0.0,
        target=0.55,
        unit="mm",
        precision=3,
        time_elapsed=pytest.approx(0.0, abs=0.2),
    )
    await wait_for_pending_wakeups()
    assert 0.55 == await motor.user_setpoint.get_value()
    assert not s.done
    await asyncio.sleep(0.2)
    set_mock_value(motor.user_readback, 0.1)
    await watcher.wait_for_call(
        name="motor",
        current=0.1,
        initial=0.0,
        target=0.55,
        unit="mm",
        precision=3,
        time_elapsed=pytest.approx(0.2, abs=0.2),
    )
    set_mock_put_proceeds(motor.user_setpoint, True)
    await wait_for_pending_wakeups()
    assert s.done


@pytest.mark.parametrize(
    "severity, expected_error",
    [
        (0, None),
        (1, "severity 1"),
        (2, "severity 2"),
        (-1, "severity -1"),
    ],
)
async def test_motor_move_checks_readback_alarm(
    motor: Motor, severity: int, expected_error: str | None
):
    set_mock_value(motor.user_readback, 0.55, alarm_severity=severity)
    if expected_error is None:
        await motor.set(0.55)
    else:
        with pytest.raises(MotorAlarmError, match=expected_error):
            await motor.set(0.55)


async def test_motor_move_timeout(motor: Motor):
    class MyError(Exception):
        pass

    def do_timeout(value):
        # Raise custom exception to be clear it bubbles up
        raise MyError()

    callback_on_mock_put(motor.user_setpoint, do_timeout)
    s = motor.set(0.3)
    watcher = Mock()
    s.watch(watcher)
    with pytest.raises(MyError):
        await s
    watcher.assert_called_once_with(
        name="motor",
        current=0.0,
        initial=0.0,
        target=0.3,
        unit="mm",
        precision=3,
        time_elapsed=pytest.approx(0.0, abs=0.2),
    )


async def test_motor_moving_stopped(motor: Motor):
    set_mock_value(motor.motor_done_move, False)
    set_mock_put_proceeds(motor.user_setpoint, False)
    move_status = motor.set(1.5)
    move_status.add_callback(Mock())
    await asyncio.sleep(0.001)

    assert not move_status.done
    await motor.stop()

    # Note: needs to explicitly be called with 1, not just processed.
    # See https://epics.anl.gov/bcda/synApps/motor/motorRecord.html#Fields_command
    get_mock_put(motor.motor_stop).assert_called_once_with(1)

    set_mock_put_proceeds(motor.user_setpoint, True)
    await wait_for_pending_wakeups(max_yields=25)

    assert not move_status.success
    with pytest.raises(StoppedError, match=f"Device {motor.name} was stopped"):
        await move_status
    assert move_status.done


async def test_stage_and_unstage_each_send_stop_even_when_not_moving(motor: Motor):
    set_mock_value(motor.motor_done_move, 1)
    await motor.stage()
    get_mock_put(motor.motor_stop).assert_called_once_with(1)

    await motor.unstage()
    assert get_mock_put(motor.motor_stop).call_count == 2


async def test_read_motor(motor: Motor):
    await motor.stage()
    assert (await motor.read())["motor"]["value"] == 0.0
    assert (await motor.read_configuration())["motor-velocity"]["value"] == 1
    assert (await motor.describe_configuration())["motor-motor_egu"]["shape"] == []
    set_mock_value(motor.user_readback, 0.5)
    assert (await motor.read())["motor"]["value"] == 0.5
    await motor.unstage()
    # Check we can still read and describe when not staged
    set_mock_value(motor.user_readback, 0.1)
    assert (await motor.read())["motor"]["value"] == 0.1
    assert await motor.describe()


async def test_set_velocity(motor: Motor) -> None:
    v = motor.velocity
    q: asyncio.Queue[dict[str, Reading]] = asyncio.Queue()
    v.subscribe_reading(q.put_nowait)
    assert (await q.get())["motor-velocity"]["value"] == 1.0
    await v.set(-2.0)
    assert (await q.get())["motor-velocity"]["value"] == -2.0
    v.clear_sub(q.put_nowait)
    await v.set(3.0)
    assert (await v.read())["motor-velocity"]["value"] == 3.0
    assert q.empty()


async def test_set_with_zero_velocity(motor: Motor) -> None:
    await motor.velocity.set(0)
    with pytest.raises(ValueError, match=f"Motor {motor.name} has zero velocity"):
        await motor.set(3.14)


@pytest.mark.parametrize("units", ["mm", None])
@pytest.mark.parametrize(
    "position, upper_limit, lower_limit",
    [
        (-10, 9.99, -9.99),  # Goes below lower_limit
        (10, 9.99, -9.99),  # Goes above upper_limit
    ],
)
async def test_move_outside_motor_limits_causes_error(
    motor: Motor,
    position,
    upper_limit,
    lower_limit,
    units,
):
    set_mock_value(motor.velocity, 10)
    set_mock_value(motor.dial_low_limit_travel, lower_limit)
    set_mock_value(motor.dial_high_limit_travel, upper_limit)
    set_mock_value(motor.low_limit_travel, lower_limit)
    set_mock_value(motor.high_limit_travel, upper_limit)
    set_mock_units(motor.user_readback, units)
    u = units or ""
    limits = f"{lower_limit}{u} <= x <= {upper_limit}{u}"
    message = (
        f"from 0.0{u} to {position}{u} but motor limits are {limits} "
        f"dial limits are {limits}."
    )
    with pytest.raises(MotorLimitsError, match=re.escape(message)):
        await motor.set(position)


async def test_given_limits_of_0_0_then_move_causes_no_error(
    motor: Motor,
):
    set_mock_value(motor.velocity, 10)
    set_mock_value(motor.dial_low_limit_travel, 0)
    set_mock_value(motor.dial_high_limit_travel, 0)
    set_mock_value(motor.low_limit_travel, -0.001)
    set_mock_value(motor.high_limit_travel, 0.001)
    await motor.set(100)
    assert (await motor.user_setpoint.get_value()) == 100


@pytest.mark.parametrize(
    "setpoint, velocity, timeout",
    [
        (1, 1, CALCULATE_TIMEOUT),
        (-1, -1, CALCULATE_TIMEOUT),
        (1, -1, CALCULATE_TIMEOUT),
        (-1, 1, CALCULATE_TIMEOUT),
        (1, 1, 1),
        (-1, -1, 1),
        (1, -1, 1),
        (-1, 1, 1),
    ],
)
async def test_set(motor: Motor, setpoint, velocity, timeout) -> None:
    await motor.velocity.set(velocity)
    await motor.set(setpoint, timeout=timeout)
    assert (await motor.locate()).get("setpoint") == setpoint


async def test_prepare_velocity_limit_error(motor: Motor):
    await motor.stage()
    set_mock_value(motor.max_velocity, 10)
    with pytest.raises(MotorLimitsError):
        fly_info = FlyMotorInfo(start_position=-10, end_position=0, time_for_move=0.9)
        await motor.prepare(fly_info)


async def test_valid_prepare_velocity(motor: Motor):
    await motor.stage()
    # Widen user limits to accommodate ramp distances (trajectory goes to -10.5)
    set_mock_value(motor.low_limit_travel, -11)
    set_mock_value(motor.high_limit_travel, 21)
    set_mock_value(motor.max_velocity, 10)
    fly_info = FlyMotorInfo(start_position=-10, end_position=0, time_for_move=1)
    await motor.prepare(fly_info)
    assert await motor.velocity.get_value() == await motor.max_velocity.get_value()


@pytest.mark.parametrize(
    "acceleration_time, velocity, start_position, end_position, upper_limit,\
    lower_limit",
    [
        (1, 10, 0, 10, 30, -4.999),  # Goes below lower_limit, +ve direction
        (1, 10, 0, 10, 14.99, -10),  # Goes above upper_limit, +ve direction
        (1, 10, 10, 0, -30, -9.999),  # Goes below lower_limit, -ve direction
        (1, 10, 10, 0, 14.99, -10),  # Goes above upper_limit, -ve direction
    ],
)
async def test_prepare_motor_limits_error(
    motor: Motor,
    acceleration_time,
    velocity,
    start_position,
    end_position,
    upper_limit,
    lower_limit,
):
    await motor.stage()
    set_mock_value(motor.acceleration_time, acceleration_time)
    set_mock_value(motor.low_limit_travel, lower_limit)
    set_mock_value(motor.high_limit_travel, upper_limit)
    time_for_move = abs(end_position - start_position) / velocity
    fly_info = FlyMotorInfo(
        start_position=start_position,
        end_position=end_position,
        time_for_move=time_for_move,
    )
    with pytest.raises(MotorLimitsError):
        await motor.prepare(fly_info)


@pytest.mark.parametrize(
    "start_position, end_position, expected_setpoint, expected_end",
    [(0, 10, -5, 15), (12, 2, 17, -3)],
)
async def test_prepare_valid_limits(
    motor: Motor,
    start_position: float,
    end_position: float,
    expected_setpoint: float,
    expected_end: float,
):
    await motor.stage()
    set_mock_value(motor.acceleration_time, 1)
    set_mock_value(motor.low_limit_travel, -10.01)
    set_mock_value(motor.high_limit_travel, 20.01)
    set_mock_value(motor.max_velocity, 10)
    fly_info = FlyMotorInfo(
        start_position=start_position,
        end_position=end_position,
        time_for_move=1,
    )
    await motor.prepare(fly_info)
    assert await motor.user_setpoint.get_value() == expected_setpoint
    assert (
        fly_info.ramp_down_end_pos(await motor.acceleration_time.get_value())
        == expected_end
    )


@pytest.mark.parametrize(
    "end_position, expected_speed, expected_run_up, expected_end",
    [
        (-10, 10, 1, -11),  # -ve direction
        (15, 5, -0.5, 15.5),  # +ve direction
    ],
)
async def test_fly_scan(
    motor: Motor,
    end_position: float,
    expected_speed: float,
    expected_run_up: float,
    expected_end: float,
):
    """Happy-path prepare -> kickoff -> complete through the public interface."""
    await motor.stage()
    # A small acceleration time keeps the up-to-speed wait in kickoff() negligible
    set_mock_value(motor.acceleration_time, 0.2)
    set_mock_value(motor.low_limit_travel, -15)
    set_mock_value(motor.high_limit_travel, 20)
    set_mock_value(motor.max_velocity, 100)
    time_for_move = abs(end_position) / expected_speed
    fly_info = FlyMotorInfo(
        start_position=0, end_position=end_position, time_for_move=time_for_move
    )
    # prepare only resolves once the run-up move has completed, so the setpoint
    # has reached the run-up start position and the fly-scan speed (not the max
    # velocity) has been applied
    await motor.prepare(fly_info)
    assert await motor.user_setpoint.get_value() == pytest.approx(expected_run_up)
    assert await motor.velocity.get_value() == expected_speed
    # kickoff then complete drive the motor to the ramp-down end position
    await motor.kickoff()
    status = motor.complete()
    await status
    assert status.done
    assert await motor.user_setpoint.get_value() == pytest.approx(expected_end)


async def test_stop_during_a_fly_halts_the_motor_but_does_not_end_complete(
    velo_and_accl_respecting_motor: Motor,
):
    motor = velo_and_accl_respecting_motor
    await motor.stage()
    await motor.prepare(FlyMotorInfo(start_position=0, end_position=2, time_for_move=1))
    await motor.kickoff()
    status = motor.complete()
    await asyncio.sleep(0.2)

    await motor.stop()

    # stop() halts the hardware, but only unstage() ends the fly
    assert await motor.motor_done_move.get_value() == 1
    await motor.unstage()
    with contextlib.suppress(asyncio.CancelledError):
        await status


async def test_unstage_during_kickoff_run_up_cancels_the_move(motor: Motor):
    await motor.stage()
    get_mock_put(motor.motor_stop).reset_mock()
    set_mock_value(motor.acceleration_time, 10)
    set_mock_value(motor.max_velocity, 10)
    await motor.prepare(FlyMotorInfo(start_position=0, end_position=1, time_for_move=1))
    # The fly move never finishes, and the motor is moving
    set_mock_put_proceeds(motor.user_setpoint, False)
    kickoff = motor.kickoff()
    await wait_for_pending_wakeups()
    set_mock_value(motor.motor_done_move, 0)
    assert not kickoff.done

    await motor.unstage()
    with pytest.raises(asyncio.CancelledError):
        await kickoff
    get_mock_put(motor.motor_stop).assert_called_once_with(1)
    assert await motor.motor_done_move.get_value() == 1


@pytest.mark.parametrize("done_move", [0, 1])
async def test_stop_is_sent_whether_or_not_the_motor_looks_moving(
    motor: Motor, done_move: int
):
    # DMOV can flicker at standstill on some motors, so it does not decide
    set_mock_value(motor.motor_done_move, done_move)
    await motor.stop()
    get_mock_put(motor.motor_stop).assert_called_once_with(1)


def test_core_notconnected_emits_deprecation_warning():
    with pytest.deprecated_call():
        from ophyd_async.epics.motor import MotorLimitsException  # noqa: F401


async def test_instant_motor_mock_auto_injection():
    """Test that InstantMotorMock is automatically used for Motor devices.

    This test verifies that the @default_device_mock_for_class decorator
    works correctly, automatically injecting the InstantMotorMock behavior
    when a Motor is connected in mock mode.
    """
    # Create a motor without manually setting up mock callbacks
    async with init_devices(mock=True):
        test_motor = Motor("TEST:MOTOR")

    # The InstantMotorMock should have been automatically applied
    # Verify that setting the setpoint automatically updates the readback
    await test_motor.user_setpoint.set(42.0)
    readback = await test_motor.user_readback.get_value()
    assert readback == 42.0

    # Test with a different value to ensure it continues to work
    await test_motor.user_setpoint.set(100.5)
    readback = await test_motor.user_readback.get_value()
    assert readback == 100.5


async def test_instant_motor_mock_sets_done_flag():
    """Test that InstantMotorMock sets up motor_done_move flag correctly."""
    async with init_devices(mock=True):
        test_motor = Motor("TEST:MOTOR")

    # Verify motor starts in "done" state
    assert await test_motor.motor_done_move.get_value() == 1

    # Verify motor_done_move toggles during movement (even if instant)
    await test_motor.user_setpoint.set(50.0)
    # After instant move, motor should be done again
    assert await test_motor.motor_done_move.get_value() == 1
    # And readback should have updated
    assert await test_motor.user_readback.get_value() == 50.0


async def test_motor_set_with_instant_mock():
    """Integration test: use motor.set() with InstantMotorMock.

    This verifies that InstantMotorMock provides all necessary default values
    (velocity, limits, etc.) so motor.set() works without errors.
    """
    async with init_devices(mock=True):
        test_motor = Motor("BL01I-MO-TABLE-01:X")

    # Verify sensible defaults are set
    assert await test_motor.velocity.get_value() == 1000.0

    # Use motor.set() to move the motor - should work without errors
    status = test_motor.set(100.0)
    await status

    # Verify the move completed successfully
    assert status.done
    assert status.success
    assert await test_motor.user_readback.get_value() == 100.0

    # Test another move to ensure it continues to work
    status = test_motor.set(-50.0)
    await status
    assert status.success
    assert await test_motor.user_readback.get_value() == -50.0


async def test_device_mock_with_registered_subclass():
    """Test automatic mock with registered subclass using decorator."""
    # Motor has InstantMotorMock registered via @default_device_mock_for_class
    async with init_devices(mock=True):
        test_motor = Motor("TEST:MOTOR")

    # Should use InstantMotorMock automatically
    await test_motor.user_setpoint.set(50.0)
    assert await test_motor.user_readback.get_value() == 50.0


async def test_device_mock_with_base_device():
    """Test automatic mock with base Device class (no registered mock)."""

    class CustomDevice(Device):
        """A device with no registered DeviceMock."""

        pass

    async with init_devices(mock=True):
        test_device = CustomDevice()

    # Should use plain DeviceMock as fallback
    assert isinstance(test_device._mock, DeviceMock)
    assert type(test_device._mock) is DeviceMock


async def test_device_mock_explicit_instance():
    """Test passing an explicit DeviceMock instance."""
    # Note: This test doesn't actually register a custom mock to avoid
    # polluting the global registry for other tests. Instead, it just
    # verifies that an explicitly passed DeviceMock is used.

    # Use explicit mock instance (should be used as-is)
    explicit_mock = DeviceMock()  # Plain mock, no custom behavior
    test_motor = Motor("TEST:MOTOR")
    await test_motor.connect(mock=explicit_mock)

    # Verify the explicit mock was used (not InstantMotorMock)
    # The explicit mock has no callback, so readback won't update automatically
    await test_motor.user_setpoint.set(10.0)
    # Readback should still be at default (0) because explicit mock has no behavior
    assert await test_motor.user_readback.get_value() == 0.0

    # Verify that InstantMotorMock would have worked if we hadn't passed explicit mock
    test_motor2 = Motor("TEST:MOTOR2")
    await test_motor2.connect(mock=True)  # Use default InstantMotorMock
    await test_motor2.user_setpoint.set(20.0)
    assert await test_motor2.user_readback.get_value() == 20.0


async def test_device_mock_inheritance():
    """Test that subclass can inherit parent's registered mock."""

    class BaseTestDeviceMock(DeviceMock["BaseTestDevice"]):
        async def connect(self, device: "BaseTestDevice") -> None:
            device.mock_was_called = True

    @default_mock_class(BaseTestDeviceMock)
    class BaseTestDevice(Device):
        """Base device for testing."""

    class DerivedTestDevice(BaseTestDevice):
        """Derived device with no explicit mock."""

    # DerivedTestDevice should inherit BaseTestDevice's mock
    async with init_devices(mock=True):
        test_device = DerivedTestDevice()

    # Verify the BaseTestDeviceMock was used
    assert getattr(test_device, "mock_was_called", False)


async def test_instant_motor_mock_recursive_in_composite_device():
    """Test that InstantMotorMock is applied recursively to child motors.

    This addresses DominicOram's feedback that child motors in composite
    devices should automatically get InstantMotorMock behavior when the
    parent is connected in mock mode.
    """

    class XYStage(Device):
        """A composite device containing two motors."""

        def __init__(self, prefix: str, name: str = ""):
            self.x = Motor(prefix + "X")
            self.y = Motor(prefix + "Y")
            super().__init__(name=name)

    # Connect composite device in mock mode
    async with init_devices(mock=True):
        stage = XYStage("BL01I-MO-STAGE-01:")

    # Verify child motors have InstantMotorMock behavior
    # X motor should instantly update readback when setpoint is written
    await stage.x.user_setpoint.set(100.0)
    assert await stage.x.user_readback.get_value() == 100.0

    # Y motor should also have the behavior
    await stage.y.user_setpoint.set(-50.0)
    assert await stage.y.user_readback.get_value() == -50.0

    # Verify motor.set() works on child motors
    status = stage.x.set(200.0)
    await status
    assert status.success
    assert await stage.x.user_readback.get_value() == 200.0


async def test_instant_motor_mock_preserves_parent_mock_tracking():
    """Test that parent mock call tracking works with InstantMotorMock."""

    class XYStage(Device):
        def __init__(self, prefix: str, name: str = ""):
            self.x = Motor(prefix + "X")
            self.y = Motor(prefix + "Y")
            super().__init__(name=name)

    stage = XYStage("BL01I-MO-STAGE-01:")
    parent_mock = DeviceMock()
    await stage.connect(mock=parent_mock)

    # Make some operations on child motors
    await stage.x.user_setpoint.set(100.0)
    await stage.y.user_setpoint.set(-50.0)

    # Verify we can track calls on the parent mock
    parent_mock_obj = parent_mock()
    assert parent_mock_obj.x.user_setpoint.put.called
    assert parent_mock_obj.y.user_setpoint.put.called

    # Verify the mock calls include the child operations
    assert any("x" in str(call) for call in parent_mock_obj.mock_calls)
    assert any("y" in str(call) for call in parent_mock_obj.mock_calls)


async def test_velo_and_accl_respecting_motor_mock_behavior(
    velo_and_accl_respecting_motor: Motor,
):
    """Test the move follows a trapezoidal profile at velocity, taking at least
    distance / velocity + acceleration_time.

    Positions are checked rather than how long the move took, as a busy machine
    can stall the event loop and make the move take longer than requested.
    """
    motor = velo_and_accl_respecting_motor
    await motor.velocity.set(50.0)
    await motor.acceleration_time.set(0.05)

    async def move(position: float) -> tuple[list[float], float]:
        positions: list[float] = []
        start = asyncio.get_event_loop().time()
        status = motor.set(position)
        status.watch(lambda *_, **kwargs: positions.append(kwargs["current"]))
        await status
        assert status.success
        return positions, asyncio.get_event_loop().time() - start

    # Moves 1.25 while accelerating and decelerating, and 50 per second between
    # Expected: abs(10 - 0) / 50 + 0.05 = 0.25s, with updates at 10Hz
    positions, elapsed = await move(10.0)
    assert positions == pytest.approx([0.0, 3.75, 8.75, 10.0])
    assert elapsed >= 0.25 - 0.05

    # Expected: abs(-5 - 10) / 50 + 0.05 = 0.35s
    positions, elapsed = await move(-5.0)
    assert positions == pytest.approx([10.0, 6.25, 1.25, -3.75, -5.0])
    assert elapsed >= 0.35 - 0.05
    assert await motor.user_readback.get_value() == -5.0


@pytest.mark.parametrize(
    "interrupt, expected_error",
    [
        # RunEngine path: Motor.stop() puts to STOP, then cancels the set() status
        ("motor_stop", RuntimeError),
        # RunEngine pause path: stop(success=True) lets the set() finish normally
        ("motor_stop_success", None),
        # Someone else writes to STOP; the motor record finishes the move normally
        ("stop_signal", None),
        # set() timeout cancels the simulated move without any stop
        ("timeout", TimeoutError),
    ],
)
async def test_velo_and_accl_respecting_motor_mock_interrupted_move(
    velo_and_accl_respecting_motor: Motor, interrupt: str, expected_error
):
    motor = velo_and_accl_respecting_motor
    # velocity 10 over 10 units, so the full move takes about 1.1s
    status = motor.set(10.0, timeout=0.3 if interrupt == "timeout" else 5)
    if interrupt in ("motor_stop", "motor_stop_success"):
        await wait_for_value(motor.user_readback, lambda v: v > 0, timeout=1)
        await motor.stop(success=interrupt == "motor_stop_success")
    elif interrupt == "stop_signal":
        await wait_for_value(motor.user_readback, lambda v: v > 0, timeout=1)
        await motor.motor_stop.set(1)
    if expected_error:
        with pytest.raises(expected_error):
            await status
    else:
        await status
    # DMOV is only set back to 1 when the simulated move exits, so stopping short of
    # the target means the move ended early rather than finishing
    assert await motor.motor_done_move.get_value() == 1
    assert await motor.user_readback.get_value() < 10.0


class Stage(Device):
    def __init__(self, name: str = "") -> None:
        self.mtr = Motor("PREFIX:MTR")
        self.flag = soft_signal_rw(int)
        super().__init__(name)


@pytest.mark.parametrize(
    "mock, expected_velocity",
    [
        # Real except motors, which are mocked with their default
        ({Motor: True}, 1000),
        # Real except motors, which are mocked with a given class
        ({Motor: VeloAndAcclRespectingMotorMock}, 10),
    ],
)
async def test_init_devices_mock_by_motor_type(mock, expected_velocity):
    async with init_devices(mock=mock):
        stage = Stage()

    assert await stage.mtr.velocity.get_value() == expected_velocity
    await stage.mtr.set(1.0)
    assert await stage.mtr.user_readback.get_value() == pytest.approx(1.0)
    # The Stage and its flag were connected for real
    with pytest.raises(RuntimeError, match="not connected in mock mode"):
        set_mock_value(stage.flag, 1)
    # The mock of the motor is nested under the mock of its real parent
    get_mock(stage).mtr.user_setpoint.put.assert_called_with(1.0)


@pytest.mark.parametrize("moving", [False, True], ids=["before_motion", "moving"])
async def test_a_set_stopped_before_or_during_motion_fails_and_stays_still(
    velo_and_accl_respecting_motor: Motor, moving: bool
):
    motor = velo_and_accl_respecting_motor
    status = motor.set(10.0)
    if moving:
        await wait_for_value(motor.user_readback, lambda v: v > 0, timeout=1)

    await motor.stop()

    # stop() does not wait for the set to finish failing
    with pytest.raises(StoppedError, match=f"Device {motor.name} was stopped"):
        await status
    assert await motor.motor_done_move.get_value() == 1
    stopped_at = await motor.user_readback.get_value()
    assert (0 < stopped_at < 10) if moving else stopped_at == 0
    await asyncio.sleep(0.2)
    assert await motor.user_readback.get_value() == stopped_at


async def test_stage_stops_a_move_in_progress(
    velo_and_accl_respecting_motor: Motor,
):
    motor = velo_and_accl_respecting_motor
    status = motor.set(0.5)
    await wait_for_value(motor.user_readback, lambda v: v > 0, timeout=1)

    await motor.stage()

    get_mock_put(motor.motor_stop).assert_called_once_with(1)
    stopped_at = await motor.user_readback.get_value()
    assert 0 < stopped_at < 0.5
    await status
    assert await motor.user_readback.get_value() == stopped_at
    await motor.unstage()


# Stopping the motor during the run-up does not end prepare, which finishes short
async def test_stop_during_prepare_run_up_halts_the_motor_and_prepare_finishes_short(
    velo_and_accl_respecting_motor: Motor,
):
    motor = velo_and_accl_respecting_motor
    await motor.stage()
    preparing = motor.prepare(
        FlyMotorInfo(start_position=100, end_position=200, time_for_move=1)
    )
    await wait_for_value(motor.user_readback, lambda v: v > 1, timeout=1)
    await motor.stop()
    await preparing
    assert await motor.user_readback.get_value() < 100
    await motor.unstage()


async def test_default_mock_motor_stop_finishes_a_move_in_progress():
    async with init_devices(mock=True):
        motor = Motor("BLxxI-MO-TABLE-01:X", name="motor")
    # A test simulating a move that has not finished
    set_mock_value(motor.motor_done_move, 0)

    await motor.stop()

    get_mock_put(motor.motor_stop).assert_called_once_with(1)
    assert await motor.motor_done_move.get_value() == 1


async def test_motor_stop_allows_the_acceleration_time_to_decelerate(motor: Motor):
    await motor.acceleration_time.set(30)

    with patch("ophyd_async.epics.motor.wait_for_value") as wait_for_value:
        await motor.stop()

    assert wait_for_value.call_args.kwargs["timeout"] == 30 + DEFAULT_TIMEOUT
