"""Study export from the command line (same as Workspace -> Recordings -> "Study export").

Usage (project root):
    .venv\\Scripts\\python -m tools.study_export [--sessions sessions] [--out exports]
Writes exports/study_<stamp>/study_<stamp>.xlsx plus one CSV per sheet (see app/pipeline/study_export.py).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from app.config import load_config
from app.pipeline.archive import list_sessions
from app.pipeline.study_export import export_study


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sessions", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    cfg = load_config()
    root = a.sessions or cfg.resolve(cfg.paths.sessions)
    folders = [s.folder for s in list_sessions(root) if s.status != "broken"]
    if not folders:
        print(f"no recordings in {root}")
        return 1
    xlsx, n, skipped = export_study(folders, a.out or cfg.resolve(cfg.paths.exports))
    print(f"{n} recording(s) exported: {xlsx}")
    for s in skipped:
        print("  skipped:", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
