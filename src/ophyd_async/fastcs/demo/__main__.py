"""Used for tutorial `Implementing Devices`."""

import atexit

# Import bluesky and ophyd
import bluesky.plan_stubs as bps  # noqa: F401
import bluesky.plans as bp  # noqa: F401
from bluesky.callbacks.best_effort import BestEffortCallback
from bluesky.run_engine import RunEngine, autoawait_in_bluesky_event_loop

from ophyd_async.core import init_devices
from ophyd_async.epics.testing import generate_random_pv_prefix
from ophyd_async.fastcs import demo, testing

# Create a run engine and make ipython use it for `await` commands
RE = RunEngine(call_returns_result=True)
autoawait_in_bluesky_event_loop()

# Add a callback for plotting
bec = BestEffortCallback()
RE.subscribe(bec)

# Start FastCS server with demo pvs in subprocess
NUM_CHANNELS = 3
prefix = generate_random_pv_prefix()
server = testing.start_fastcs_server(demo.SERVER, prefix, str(NUM_CHANNELS))
atexit.register(server.stop)

# All Devices created within this block will be
# connected and named at the end of the with block
with init_devices():
    # Create a sample stage with X and Y motors
    stage = demo.DemoStage(f"{prefix}STAGE:")
    # Create a multi channel counter, the number of
    # channels is discovered from the server
    pdet = demo.DemoPointDetector(f"{prefix}DET:")
