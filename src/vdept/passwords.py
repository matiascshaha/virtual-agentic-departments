"""The passwords of the database and the bus (R48): VD's own process has them, the agents it starts do not.

Agents have a shell in the same container and run as the same user. So before the first one starts, the passwords leave the environment
that it would inherit, and Linux is told to let nobody look into this process: not its first environment in /proc, nor its memory.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys

VARIABLES = ("VD_DATABASE", "VD_NATS")
PR_SET_DUMPABLE = 4  # from linux/prctl.h


def keep_from_agents() -> None:
    for name in VARIABLES:
        os.environ.pop(name, None)
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(PR_SET_DUMPABLE, *[ctypes.c_ulong(0)] * 4) != 0:
            raise OSError(ctypes.get_errno(), "could not hide the passwords from the agents")


def without_password(url: str) -> str:
    """For logs and messages."""
    return re.sub(r"//[^/@]*@", "//", url)
