"""Reads the pre-made levels of a base set (data/ladders); sets without a file get levels built in code."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from gaze_app.common.files import read_json
from gaze_app.entities import InstructionSet
from gaze_app.entities.ladder import LadderFile
from gaze_app.nodes.ladder import build_ladder, ladder_errors


def load_premade(base: InstructionSet, ladders_dir: Path) -> Optional[list[InstructionSet]]:
    """Base set + its pre-made levels, or None if there is no ladder file for this set."""
    path = Path(ladders_dir) / f"{base.id}.json"
    if not path.is_file():
        return None
    lf = LadderFile.model_validate(read_json(path))
    if lf.base_id != base.id:
        raise ValueError(f"{path.name}: ladder is for {lf.base_id!r}, not {base.id!r}")
    levels = [base]
    for k, lv in enumerate(lf.levels, start=1):
        settings = base.settings.model_copy(update={"merge_level": k, "split_steps": []})
        levels.append(lv.model_copy(update={"version_level": k, "settings": settings}))
    errors = ladder_errors(levels)
    if errors:
        raise ValueError(f"{path.name}: {'; '.join(errors)}")
    return levels


def make_ladder(base: InstructionSet, ladders_dir: Path) -> tuple[list[InstructionSet], str]:
    """(levels, "premade" | "built")."""
    premade = load_premade(base, ladders_dir)
    return (premade, "premade") if premade is not None else (build_ladder(base), "built")
