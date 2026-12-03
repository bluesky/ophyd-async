import sys
from pathlib import Path

from ophyd_async.testing import ManagedSubprocess, start_subprocess

_READY_MARKER = "FASTCS_SERVER_READY"


def start_fastcs_server(script: Path, *args: str) -> ManagedSubprocess:
    """Start a FastCS server subprocess by running `script` with `args`.

    :param script: The script implementing the FastCS server, e.g.
        `ophyd_async.fastcs.demo.SERVER`.
    :param args: Positional args for that script's `__main__`.
    """
    return start_subprocess([sys.executable, str(script), *args], _READY_MARKER)
