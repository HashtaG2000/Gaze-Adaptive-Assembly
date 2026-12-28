"""Level ladder for the rule-based vs. LLM-based study.

The ladder is an ordered list of instruction versions, most detailed first. The decider (rule engine
or LLM) only decides WHEN to change and in which direction; it never writes instruction text. Both
groups therefore see exactly the same instructions, and only the timing of the changes differs.

Source of the levels:
    pre-made   data/ladders/<base set id>.json (made from the supervisor's files, tools/supervisor_import.py):
               level 0 = the base set, level 1 = pick + place in one step, level 2 = one step per layer
    fallback   built from the base set in code (for sets without a ladder file):
               level 1 = each pick combined with its place, level 2 = identical parts in a row combined

Every level must nest in the level below it: each step stands for one or more whole steps of the
more detailed level (Step.covers = base steps). That is what makes "repair" possible: a version of
level k in which only some steps (the ones with errors) are replaced by their level k-1 steps.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.files import read_json
from app.i18n import t
from app.models import InstructionSet, Step
from app.models.instruction import MAX_STEP_TEXT

DECIDERS: tuple[str, ...] = ("rules", "llm")      # the study groups
MAX_LEVEL = 2          # InstructionSettings.merge_level is 0..2


class LadderFile(BaseModel):
    """data/ladders/<base_id>.json: the levels above the base set (level 1 first)."""
    model_config = ConfigDict(extra="forbid")

    base_id: str
    source: str = ""                              # where the levels come from (documentation only)
    levels: list[InstructionSet] = Field(min_length=1, max_length=MAX_LEVEL)


def ladder_errors(levels: list[InstructionSet]) -> list[str]:
    """Every level covers all base steps in order, and each level nests in the one below it."""
    if not levels:
        return ["empty ladder"]
    n = levels[0].n_steps
    errors = []
    prev_starts: Optional[set[int]] = None
    for k, lv in enumerate(levels):
        flat = [b for s in lv.steps for b in s.covered()]
        if flat != list(range(n)):
            errors.append(f"level {k}: the steps must cover base steps 1..{n} in order, once each")
            continue
        starts = {s.covered()[0] for s in lv.steps}
        if prev_starts is not None:
            if not starts <= prev_starts:
                errors.append(f"level {k}: a step splits a step of level {k - 1} (levels must nest)")
            if lv.n_steps >= levels[k - 1].n_steps:
                errors.append(f"level {k}: needs fewer steps than level {k - 1}")
        prev_starts = starts
    return errors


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


def _pairs(base: InstructionSet) -> list[list[Step]]:
    """The base set as [pick, place] pairs (checked by base_structure_errors)."""
    return [list(base.steps[i:i + 2]) for i in range(0, base.n_steps - 1, 2)]


def _combined(index: int, pairs: list[list[Step]]) -> Step:
    """One step for one or more pick + place pairs of the same part; text and media come from them."""
    pick, places = pairs[0][0], [place for _, place in pairs]
    steps = [s for pair in pairs for s in pair]
    lower = [s.text[:1].lower() + s.text[1:] for s in (pick, places[0])]
    text = (t("ladder.pair", pick=pick.text.rstrip("."), place=lower[1]) if len(pairs) == 1 else
            t("ladder.repeat", n=len(pairs), pick=lower[0].rstrip("."),
              places=" / ".join(p.text.rstrip(".") for p in places)))
    media = [m for kind in ("image", "video") for m in places[0].media_of(kind)[:1]]
    return Step(index=index, type="pick_place" if len(pairs) == 1 else "pick_place_multi", text=text[:MAX_STEP_TEXT],
                media=media, interaction=pick.interaction,
                expected_time_s=round(sum(s.expected_time_s for s in steps), 3), part_id=pick.part_id,
                quantity=len(pairs), position_ids=[p for s in steps for p in s.position_ids],
                covers=[s.index for s in steps], reference_image=steps[-1].reference_image)


def build_ladder(base: InstructionSet) -> list[InstructionSet]:
    """Fallback: base set plus its compact versions, built in code (deterministic, no model)."""
    pairs = _pairs(base)
    runs: list[list[list[Step]]] = []                 # pairs of the same part in a row
    for pair in pairs:
        if runs and runs[-1][0][0].part_id == pair[0].part_id:
            runs[-1].append(pair)
        else:
            runs.append([pair])
    levels = [base]
    for groups in ([[p] for p in pairs], runs):
        if len(groups) == levels[-1].n_steps:         # nothing (more) to combine: same level
            continue
        k = len(levels)
        levels.append(InstructionSet(id=base.id, title=base.title, version_level=k,
                                     settings=base.settings.model_copy(update={"merge_level": k}),
                                     steps=[_combined(i, g) for i, g in enumerate(groups)]))
    return levels


def make_ladder(base: InstructionSet, ladders_dir: Path) -> tuple[list[InstructionSet], str]:
    """(levels, "premade" | "built")."""
    premade = load_premade(base, ladders_dir)
    return (premade, "premade") if premade is not None else (build_ladder(base), "built")


def children(ladder: list[InstructionSet], level: int, step_index: int) -> list[Step]:
    """The steps of level-1 that one step of `level` stands for."""
    covered = set(ladder[level].steps[step_index].covered())
    return [s for s in ladder[level - 1].steps if set(s.covered()) <= covered]


def split_candidates(ladder: list[InstructionSet], level: int, error_base_steps: Iterable[int]) -> list[int]:
    """Steps of the full `level` (0-based) that contain a base step with an error and can be split."""
    if level <= 0:
        return []
    errs = set(error_base_steps)
    return [s.index for s in ladder[level].steps
            if errs & set(s.covered()) and len(children(ladder, level, s.index)) > 1]


def level_version(ladder: list[InstructionSet], level: int, split: Iterable[int], version_level: int) -> InstructionSet:
    """Level `level`, with the steps in `split` shown as their level-1 steps ("repair")."""
    split = sorted(set(split))
    full = ladder[level]
    if not split:
        return full
    if level <= 0:
        raise ValueError("level 0 has no more detailed level")
    steps: list[dict] = []
    for st in full.steps:
        for part in (children(ladder, level, st.index) if st.index in split else [st]):
            # covers set explicitly: the index changes, and an empty covers list means [index]
            steps.append(part.model_copy(update={"index": len(steps), "covers": part.covered()}).model_dump())
    settings = full.settings.model_copy(update={"split_steps": split})
    return InstructionSet.model_validate(dict(id=full.id, title=full.title, version_level=version_level,
                                              settings=settings.model_dump(), steps=steps))
