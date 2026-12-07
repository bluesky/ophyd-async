"""Top level API."""

import logging

from . import core
from ._version import version

logging.getLogger("ophyd_async").addHandler(logging.NullHandler())

__version__ = version
"""Version number as calculated by https://github.com/pypa/setuptools_scm"""

__all__ = ["__version__", "core"]
