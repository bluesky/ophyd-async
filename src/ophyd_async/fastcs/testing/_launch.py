"""Launch this repo's FastCS server subprocesses.

Kept separate from `ophyd_async.fastcs.demo`'s `_fastcs_server.py`
deliberately: that file is genuinely standalone (zero `ophyd_async` imports -
can be copied into or run from a bare FastCS venv), and importing
`ophyd_async.testing` here would break that if this lived in the same file.

`start_fastcs_server` mirrors `ophyd_async.epics.testing.start_ioc`'s shape
exactly - generic, doesn't know or care which server it's launching.
"""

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
    return start_subprocess(
        [sys.executable, str(script), *args],
        _READY_MARKER,
        stop_input=None,  # the server's __main__ block exits on stdin EOF
    )
