"""Rule engine: explicit thresholds (data/rules/rule_engine.json) -> AdviceResult.

First match wins:
    1. errors in a repaired version              -> down   (whole level one step more detailed)
    2. errors in error_runs_needed repetitions in a row on the current version
                                                 -> repair (only the steps with errors are split;
                                                    down if none of them can be split)
    3. errors, but not yet often enough          -> none   (one more chance)
    4. repaired version, clean_runs_to_remerge error-free repetitions -> merge (back to the full level)
    5. time stable AND gaze on the instructions settled               -> merge (next level)
    6. otherwise                                 -> none

allowed_actions() is the safety limit for BOTH deciders: an action that makes no sense in the
situation is never offered, and nobody moves up before min_runs_before_up repetitions on the
current version (after fewer there is nothing to compare yet). After a "down" the next move up also
needs clean_runs_after_down error-free repetitions in a row.
"""
from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from gaze_app.entities.advice import AdviceResult
from gaze_app.nodes.features import FeatureConfig
from gaze_app.nodes.levels import RepairConfig


class ComplexityConfig(BaseModel):
    """Far above the MTM reference = the task is more complex for this person = wait longer.
    Capped, so a slow participant still gets adapted (MTM times are much faster than first-time
    assemblers; without a cap a participant at 4x MTM would need 8 stable repetitions)."""
    model_config = ConfigDict(extra="forbid")

    ratio_ok: float = Field(default=3.0, gt=0)          # MTM ratio up to this needs no extra repetitions
    ratio_step: float = Field(default=1.0, gt=0)        # every further step of this size ...
    extra_runs_per_step: int = Field(default=1, ge=0)   # ... adds this many stable repetitions
    max_extra_runs: int = Field(default=1, ge=0)        # ... but never more than this in total


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 2
    draft: bool = True
    note: str = ""
    features: FeatureConfig = Field(default_factory=FeatureConfig)
    min_runs_before_up: int = Field(default=2, ge=1)          # safety limit for both deciders
    max_errors_last_run: int = Field(default=0, ge=0)
    stable_runs_needed: int = Field(default=2, ge=1)
    gaze_settled_runs_needed: int = Field(default=1, ge=1)
    complexity: ComplexityConfig = Field(default_factory=ComplexityConfig)
    repair: RepairConfig = Field(default_factory=RepairConfig)


def allowed_actions(features: dict[str, Any], cfg: RuleConfig) -> list[str]:
    """The actions offered in this situation - the same for the rule engine and the LLM."""
    level, repaired = features["level"], bool(features["split_steps"])
    situation = features["error_situation"]
    out = ["none"]
    if ((repaired or level < features["ladder_max_level"]) and situation == "no_errors_last_run"
            and features["runs_on_current_version"] >= cfg.min_runs_before_up
            and "clean_runs_since_down" not in features):     # only there while the wait after a down lasts
        out.append("merge")                            # next level, or a repair undone; never after errors
    if level > 0 and situation == "errors_repeated" and features["repair_candidates"]:
        out.append("repair")
    if level > 0 and situation in ("errors_repeated", "errors_in_repaired_version"):
        out.append("down")
    return out


ACTIONS = ("none", "merge", "repair", "down")


def action_table(cfg: RuleConfig) -> list[tuple[str, list[str]]]:
    """(situation, actions offered in it) for the Workspace, asked from allowed_actions() itself."""
    base = {"level": 1, "ladder_max_level": 2, "split_steps": [], "repair_candidates": [],
            "error_situation": "no_errors_last_run", "runs_on_current_version": cfg.min_runs_before_up}
    cases = {
        "first": {"runs_on_current_version": 0},
        "clean": {},
        "top": {"level": 2},
        "error_once": {"error_situation": "first_errors_on_this_version"},
        "error_again": {"error_situation": "errors_repeated", "repair_candidates": [1]},
        "error_repaired": {"error_situation": "errors_in_repaired_version", "split_steps": [1]},
        "after_down": {"clean_runs_since_down": 0},
    }
    return [(name, allowed_actions({**base, **change}, cfg)) for name, change in cases.items()]


def _no(reason: str) -> AdviceResult:
    return AdviceResult(adapt_now=False, action="none", confidence=1.0, reason=reason)


def _yes(action: str, reason: str) -> AdviceResult:
    return AdviceResult(adapt_now=True, action=action, confidence=1.0, reason=reason)


def needed_stable_runs(features: dict[str, Any], cfg: RuleConfig) -> int:
    ratio = features["mtm_ratio_last_run"]
    extra = 0
    if ratio is not None and ratio > cfg.complexity.ratio_ok:
        c = cfg.complexity
        extra = min(c.max_extra_runs, math.ceil((ratio - c.ratio_ok) / c.ratio_step) * c.extra_runs_per_step)
    return cfg.stable_runs_needed + extra


def _steps(nums: list[int]) -> str:
    return ", ".join(str(n) for n in nums) or "-"


def _after_errors(features: dict[str, Any], cfg: RuleConfig, allowed: list[str]) -> AdviceResult:
    errs, err_steps = features["errors_last_run"], _steps(features["recent_runs_steps"][-1]["error_steps"])
    split = features["split_steps"]
    if split and "down" in allowed:
        return _yes("down", f"{errs} error(s) (step(s) {err_steps}) although steps {_steps(split)} were already "
                            f"shown in detail: whole level one step more detailed")
    n = features["error_runs_on_current_version"]
    if "repair" in allowed:
        return _yes("repair", f"errors in {n} repetitions in a row (last: step(s) {err_steps}): "
                              f"step(s) {_steps(features['repair_candidates'])} shown in more detail")
    if "down" in allowed:
        return _yes("down", f"errors in {n} repetitions in a row and no step can be split: "
                            f"whole level one step more detailed")
    if features["level"] > 0:
        return _no(f"{errs} error(s) at step(s) {err_steps}: one more chance "
                   f"({n}/{cfg.repair.error_runs_needed} repetitions with errors)")
    return _no(f"{errs} error(s) in the last repetition, already on the most detailed level")


def decide(features: dict[str, Any], cfg: RuleConfig) -> AdviceResult:
    allowed = allowed_actions(features, cfg)
    if features["errors_last_run"] > cfg.max_errors_last_run:
        return _after_errors(features, cfg, allowed)
    if features["split_steps"]:
        clean, need = features["clean_runs_on_current_version"], cfg.repair.clean_runs_to_remerge
        if "merge" in allowed and clean >= need:
            return _yes("merge", f"{clean} error-free repetitions with steps {_steps(features['split_steps'])} "
                                 f"in detail: back to the full level")
        return _no(f"repaired version: {clean}/{need} error-free repetitions")
    if features["level"] >= features["ladder_max_level"]:
        return _no("already on the most compact level")
    if "clean_runs_since_down" in features:
        return _no(f"after a level down: {features['clean_runs_since_down']}/"
                   f"{features['clean_runs_needed_after_down']} error-free repetitions before going up again")
    need, runs = needed_stable_runs(features, cfg), features["time_stable_runs"]
    if "merge" not in allowed or runs < need:
        return _no(f"time stable {runs}/{need} repetitions "
                   f"({features['runs_on_current_version']} repetition(s) on this version)")
    # Without usable gaze (tracker lost) time and errors decide alone; the reason says so.
    gaze, settled, need_gaze = features["gaze_check"], features["gaze_settled_runs"], cfg.gaze_settled_runs_needed
    if gaze != "not_available" and settled < need_gaze:
        return _no(f"time stable, but gaze on the instructions still changing "
                   f"(settled {settled}/{need_gaze} repetitions, tolerance {features['gaze_tolerance_pts']} points)")
    gaze_txt = ("no usable gaze data, decided without it" if gaze == "not_available"
                else f"gaze on the instructions settled (±{features['gaze_tolerance_pts']} points)")
    return _yes("merge", f"time stable (±{features['time_tolerance_pct']}%) for {runs} repetitions "
                         f"(needed {need}); {gaze_txt}")
