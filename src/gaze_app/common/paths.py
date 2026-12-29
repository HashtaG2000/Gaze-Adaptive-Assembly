"""Where the app lives on disk, and the check for safe relative paths (no file is opened here).

When the app runs as a packaged executable (PyInstaller), PROJECT_ROOT is the folder of the
executable, so config, data and sessions stay next to it and are writable.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def _app_root() -> Path:
    if getattr(sys, "frozen", False):          # packaged build
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]  # <root>/src/gaze_app/common/paths.py


PROJECT_ROOT = _app_root()
DEFAULT_CONFIG_PATH = Path(os.environ.get("GAZE_APP_CONFIG", PROJECT_ROOT / "config" / "config.yaml"))
SAFE_REL_PATH_RE = re.compile(r"^(?!/)(?![A-Za-z]:)[A-Za-z0-9._\-/ ]{1,255}$")


def is_safe_rel_path(rel: str) -> bool:
    if not rel or not SAFE_REL_PATH_RE.match(rel):
        return False
    parts = rel.replace("\\", "/").split("/")
    return all(p not in ("", ".", "..") for p in parts)
