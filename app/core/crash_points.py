"""Places where the worker can be made to die, to test recovery (development only).

``python -m app.worker_main --crash-at after_draft`` arms one point; when the code
reaches it the process exits at once, as if the power had gone. Nothing is armed
unless that flag is given.
"""

import os
import sys
from typing import Literal, get_args

CrashPoint = Literal["after_llm", "after_draft", "after_sending", "after_accept"]
CRASH_POINTS: tuple[str, ...] = get_args(CrashPoint)
CRASH_EXIT_CODE = 70

_armed: str | None = None


def arm(point: str) -> None:
    if point not in CRASH_POINTS:
        raise ValueError(f"unknown crash point {point!r}")
    global _armed
    _armed = point


def reached(point: CrashPoint) -> None:
    """Die here if this point is armed."""
    if _armed == point:
        sys.stderr.write(f"crash point {point} reached: exiting\n")
        sys.stderr.flush()
        os._exit(CRASH_EXIT_CODE)
