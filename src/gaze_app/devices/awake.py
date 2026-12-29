"""Keeps Windows awake while a session runs (sleep would stop the tracker and the LLM).
Closing the lid or pressing the power button still puts a laptop to sleep."""
from __future__ import annotations

import sys

ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED, ES_CONTINUOUS = 0x00000001, 0x00000002, 0x80000000


def keep_awake(on: bool) -> bool:
    """Call from the GUI thread (Windows remembers the request per thread). False = not possible."""
    if sys.platform != "win32":
        return False
    import ctypes
    flags = ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else 0)
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags)))
