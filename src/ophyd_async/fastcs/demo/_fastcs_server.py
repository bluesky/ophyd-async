"""Run the FastCS server backing the `ophyd_async.fastcs.demo` tutorial.

Standalone: nothing in this file imports anything from `ophyd_async`, so it can
be run from any venv with `fastcs[epicspva]` installed.

Serves an X/Y sample stage plus a multi-channel point detector over PVA. Launch
it with `ophyd_async.fastcs.testing.start_fastcs_server`, or run it directly:

    python /path/to/ophyd_async/fastcs/demo/_fastcs_server.py <prefix> <num_channels>

It prints a readiness marker once serving, then exits on stdin EOF.
"""

import argparse
import asyncio
import enum
import math
import os
import sys
import time

from fastcs.attributes import AttrR, AttrRW
from fastcs.control_system import FastCS
from fastcs.controllers import Controller, ControllerVector
from fastcs.datatypes import Bool, Enum, Float, Int
from fastcs.methods import command, scan
from fastcs.transports import EpicsPVATransport
from p4p.client.asyncio import Context

_READY_MARKER = "FASTCS_SERVER_READY"
UPDATE_PERIOD = 0.1
STARTUP_TIMEOUT = 10.0

EnergyMode = enum.Enum("EnergyMode", {"Low Energy": 10, "High Energy": 100})


class DemoMotorController(Controller):
    readback = AttrR(Float(units="mm", prec=3))
    setpoint = AttrRW(Float(units="mm", prec=3), initial_value=0.0)
    velocity = AttrRW(Float(units="mm/s", prec=3), initial_value=1.0)

    @scan(UPDATE_PERIOD)
    async def update_readback(self):
        readback, setpoint = self.readback.get(), self.setpoint.get()
        step = self.velocity.get() * UPDATE_PERIOD
        if abs(setpoint - readback) < step:
            readback = setpoint
        elif setpoint > readback:
            readback += step
        else:
            readback -= step
        await self.readback.update(readback)

    @command()
    async def stop(self):
        await self.setpoint.put(self.readback.get(), sync_setpoint=True)


class DemoStageController(Controller):
    def __init__(self):
        super().__init__()
        self.x = DemoMotorController()
        self.y = DemoMotorController()


class DemoPointDetectorChannelController(Controller):
    value = AttrR(Int(units="cts"))
    mode = AttrRW(Enum(EnergyMode))


class DemoPointDetectorController(Controller):
    acquire_time = AttrRW(Float(units="s", prec=3), initial_value=0.1)
    acquiring = AttrR(Bool())

    def __init__(self, stage: DemoStageController, num_channels: int):
        super().__init__()
        # A tuple, as assigning an Attribute would add it to this Controller
        self._motor_readbacks = (stage.x.readback, stage.y.readback)
        self.channel = ControllerVector(
            {
                i: DemoPointDetectorChannelController()
                for i in range(1, num_channels + 1)
            }
        )

    async def _update_channels(self, elapsed: float):
        x, y = (readback.get() for readback in self._motor_readbacks)
        for i, channel in self.channel.items():
            mode = channel.mode.get().value
            value = (math.sin(x) ** i + math.cos(x * y + mode) + 2) * 2500 * elapsed
            await channel.value.update(math.floor(value))

    @command()
    async def start(self):
        start_time = time.monotonic()
        await self.acquiring.update(True)
        while (elapsed := time.monotonic() - start_time) < self.acquire_time.get():
            await self._update_channels(elapsed)
            await asyncio.sleep(UPDATE_PERIOD)
        await self._update_channels(self.acquire_time.get())
        await self.acquiring.update(False)

    @command()
    async def reset(self):
        await self._update_channels(0.0)


async def _serve(prefix: str, num_channels: int):
    stage = DemoStageController()
    stage.set_path([f"{prefix}STAGE"])
    det = DemoPointDetectorController(stage, num_channels)
    det.set_path([f"{prefix}DET"])
    fastcs = FastCS([stage, det], [EpicsPVATransport()], asyncio.get_running_loop())
    serve = asyncio.create_task(fastcs.serve(interactive=False))
    with Context("pva") as ctxt:
        # Wait until the last PVI is served, but stop early if serving fails
        probe = asyncio.create_task(ctxt.get(f"{prefix}DET:PVI"))
        done, _ = await asyncio.wait(
            {serve, probe}, timeout=STARTUP_TIMEOUT, return_when=asyncio.FIRST_COMPLETED
        )
        probe.cancel()
    if serve in done:
        serve.result()  # raises the error that stopped it
        raise RuntimeError("FastCS stopped serving during startup")
    if probe not in done:
        serve.cancel()
        raise TimeoutError(f"{prefix}DET:PVI not served in {STARTUP_TIMEOUT}s")
    print(_READY_MARKER, flush=True)
    # Nothing reads our output after this, so discard it rather than fill the pipe
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, sys.stdout.fileno())
    os.dup2(devnull, sys.stderr.fileno())
    # Block until our parent closes our stdin
    await asyncio.to_thread(sys.stdin.read)
    serve.cancel()
    await asyncio.gather(serve, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Serve a FastCS sample stage and point detector."
    )
    parser.add_argument("prefix", help="Prefix for all served PVs")
    parser.add_argument(
        "num_channels", type=int, help="Number of point detector channels to serve"
    )
    args = parser.parse_args()
    asyncio.run(_serve(args.prefix, args.num_channels))
