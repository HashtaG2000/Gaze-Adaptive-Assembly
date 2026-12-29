"""Level-ladder features: where the errors are, step by step (decider rules / llm).

Errors are counted per BASE step (Step.covers), so they keep their meaning across level changes:
an error at level-1 step 3 is an error at base steps 5-6, wherever those steps are shown later.
An error is a step verdict "error" from the observer, from a confident camera check, or from the
observer's review of a camera check (the same verdicts as in the run summaries).

Which steps a "repair" would split is computed here, in code, from the stored errors. Both deciders
only choose the action; the same errors always give the same repaired version in both groups.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from gaze_app.entities import InstructionSet, RunSummary
from gaze_app.nodes.features import trailing
from gaze_app.nodes.ladder import split_candidates


class RepairConfig(BaseModel):
    """data/rules/rule_engine.json -> repair (thresholds of the rule engine; the LLM gets them as facts)."""
    model_config = ConfigDict(extra="forbid")

    error_runs_needed: int = Field(default=2, ge=1)       # repetitions in a row with errors before a repair
    window_runs: int = Field(default=2, ge=1)             # errors of the last N repetitions decide which steps
    clean_runs_to_remerge: int = Field(default=2, ge=1)   # error-free repetitions before a repair is undone
    clean_runs_after_down: int = Field(default=4, ge=1)   # error-free repetitions in a row before going up again
    recent_runs_shown: int = Field(default=3, ge=1)       # per-step table of the last repetitions in the features


def error_base_steps(summary: RunSummary) -> set[int]:
    return {b for m in summary.steps if m.observer_errors for b in (m.covers or [m.step_index])}


def _clean_runs_since_down(history: list[RunSummary], level: int, max_errors: int) -> Optional[int]:
    """Error-free repetitions in a row on this level, or None if the level was not reached by a "down"."""
    on_level = 0
    for s in reversed(history):
        if s.settings.merge_level != level:
            break
        on_level += 1
    before = history[:len(history) - on_level]
    if not on_level or not before or before[-1].settings.merge_level < level:
        return None
    return trailing([s.totals.total_observer_errors <= max_errors for s in history[-on_level:]])


def ladder_features(history: list[RunSummary], current: InstructionSet, level: int,
                    ladder: list[InstructionSet], rcfg: RepairConfig, max_errors: int = 0) -> dict[str, Any]:
    """Facts about the ladder position and the per-step errors (step numbers 1-based)."""
    on_current = []                       # trailing runs on the current version (oldest first)
    for s in reversed(history):
        if s.version_level != current.version_level:
            break
        on_current.insert(0, s)
    had_errors = [s.totals.total_observer_errors > max_errors for s in on_current]
    split = list(current.settings.split_steps)
    err_base: set[int] = set()
    for s in on_current[-rcfg.window_runs:]:
        err_base |= error_base_steps(s)
    candidates = split_candidates(ladder, level, err_base) if not split else []
    error_runs = trailing(had_errors)
    if not had_errors or not had_errors[-1]:
        situation = "no_errors_last_run"
    elif split:
        situation = "errors_in_repaired_version"
    elif level == 0:
        situation = "errors_on_most_detailed_level"
    elif error_runs >= rcfg.error_runs_needed:
        situation = "errors_repeated"
    else:
        situation = "first_errors_on_this_version"
    recent = []
    for s in history[-rcfg.recent_runs_shown:]:
        recent.append({
            "repetition": s.repetition, "version_level": s.version_level, "level": s.settings.merge_level,
            "split_steps": [i + 1 for i in s.settings.split_steps], "n_steps": len(s.steps),
            "error_steps": [m.step_index + 1 for m in s.steps if m.observer_errors],
            "back_steps": [m.step_index + 1 for m in s.steps if m.back_presses],
            "step_time_s": [round(m.duration_s, 1) for m in s.steps],
        })
    # only in a repaired version: without a repair the LLM took these numbers as the rule for moving up
    undo = {"clean_runs_on_current_version": trailing([not e for e in had_errors]),
            "clean_runs_needed_to_undo_repair": rcfg.clean_runs_to_remerge} if split else {}
    since_down = None if split else _clean_runs_since_down(history, level, max_errors)
    # only while the wait lasts: afterwards the LLM took a reached number as a reason to move up
    waiting = since_down is not None and since_down < rcfg.clean_runs_after_down
    after_down = {"clean_runs_since_down": since_down,
                  "clean_runs_needed_after_down": rcfg.clean_runs_after_down} if waiting else {}
    return {
        **undo,
        **after_down,
        "level": level,
        "ladder_max_level": len(ladder) - 1,
        "level_n_steps": [v.n_steps for v in ladder],
        "split_steps": [i + 1 for i in split],
        "error_situation": situation,
        "error_runs_on_current_version": error_runs,
        "error_runs_needed_for_repair": rcfg.error_runs_needed,
        "repair_candidates": [i + 1 for i in candidates],
        "down_target_n_steps": ladder[level - 1].n_steps if level > 0 else None,
        "recent_runs_steps": recent,
    }
