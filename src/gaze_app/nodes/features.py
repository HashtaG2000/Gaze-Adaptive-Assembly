"""Features both deciders see: one RunPoint per repetition -> one plain dict (computed in code, so
the LLM never has to do arithmetic such as "is 65 s close to 60 s?").

A RunPoint is run-level on purpose: it can be built from a live RunSummary (per-step data
aggregated) or from the earlier study's spreadsheet (run-level frame counts), so the same rules
and the same LLM prompt can be replayed on old data. The ladder position and the per-step errors
are added by src/gaze_app/nodes/levels.py.

Shares are percentages of ALL gaze samples of the run, weighted by step duration; steps without
any gaze sample are left out, and a run without any gaze sample has no shares (None, not 0 %):
    text, image, video, gamification, progress   element AOIs
    buttons   btn_back + btn_next + interaction (the "Next" hint)
    away      off_screen (looking at the bricks), other, invalid as reported
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from gaze_app.entities import CONTENT_ELEMENTS, RunSummary

SHARE_GROUPS: dict[str, tuple[str, ...]] = {
    "text": ("text",), "image": ("image",), "video": ("video",), "gamification": ("gamification",),
    "progress": ("progress",), "buttons": ("btn_back", "btn_next", "interaction"), "away": ("off_screen",),
    "other": ("other",), "invalid": ("invalid",),
}
PROMPT_SHARES = ("text", "image", "video", "away", "buttons", "invalid")


class FeatureConfig(BaseModel):
    """Thresholds used to turn numbers into labelled facts (data/rules/rule_engine.json -> features)."""
    model_config = ConfigDict(extra="forbid")

    time_tolerance: float = Field(default=0.10, ge=0, le=1)       # |change vs previous run| <= this = stable
    # gaze share on the instructions (text + image + video): |change vs previous run| <= this many
    # percentage points = settled (the person no longer learns to do without the instructions)
    gaze_tolerance_pts: float = Field(default=9.0, ge=0, le=100)
    gaze_min_valid_pct: float = Field(default=30.0, ge=0, le=100)  # fewer valid samples = gaze not usable


@dataclass
class RunPoint:
    repetition: int
    total_s: float
    n_steps: int
    version_level: int = 0
    merge_level: int = 0
    expected_s: Optional[float] = None            # MTM reference of the run (None = unknown)
    errors: int = 0
    back_presses: int = 0
    shares: Optional[dict[str, float]] = None     # None = no gaze data
    transitions_per_step: Optional[float] = None


def run_point_from_summary(s: RunSummary) -> RunPoint:
    # only steps with gaze samples count: a step without any sample has all shares 0, which would
    # otherwise read as "the participant never looked at the video" (and dilute the other steps)
    gazed = [m for m in s.steps if sum(m.dwell_pct.values()) > 0]
    total = sum(m.duration_s for m in gazed)
    shares = None
    if total > 0:
        shares = {}
        for name, aois in SHARE_GROUPS.items():
            weighted = sum(m.duration_s * sum(m.dwell_pct.get(a, 0.0) for a in aois) for m in gazed)
            shares[name] = round(weighted / total, 2)
    trans = [max(0, len(m.transitions) - 1) for m in gazed]
    return RunPoint(
        repetition=s.repetition, total_s=round(s.totals.total_duration_s, 3), n_steps=len(s.steps),
        version_level=s.version_level, merge_level=s.settings.merge_level,
        expected_s=s.totals.total_expected_s or None, errors=s.totals.total_observer_errors,
        back_presses=s.totals.total_back_presses, shares=shares,
        transitions_per_step=round(sum(trans) / len(trans), 2) if trans and shares is not None else None)


def usable_shares(p: RunPoint, fcfg: FeatureConfig) -> Optional[dict[str, float]]:
    """The run's gaze shares, or None if there are none or too many samples were invalid."""
    if p.shares is None or 100.0 - p.shares.get("invalid", 0.0) < fcfg.gaze_min_valid_pct:
        return None
    return p.shares


def trailing(flags: list[bool]) -> int:
    """How many flags at the end of the list are true in a row."""
    n = 0
    for f in reversed(flags):
        if not f:
            break
        n += 1
    return n


def build_features(points: list[RunPoint], fcfg: FeatureConfig) -> dict[str, Any]:
    """Labelled facts about the latest repetition and its history (oldest first)."""
    if not points:
        raise ValueError("no runs")
    last = points[-1]
    first_total = points[0].total_s
    shares = [usable_shares(p, fcfg) for p in points]
    looking = [None if s is None else sum(s.get(el) or 0.0 for el in CONTENT_ELEMENTS) for s in shares]
    history: list[dict[str, Any]] = []
    for i, p in enumerate(points):
        prev = points[i - 1] if i else None
        # a version change makes times and gaze jump: both are only compared within one version
        same = prev is not None and prev.version_level == p.version_level
        change = p.total_s / prev.total_s - 1.0 if prev and prev.total_s > 0 else None
        gaze_change = looking[i] - looking[i - 1] if same and None not in (looking[i], looking[i - 1]) else None
        time_check = ("not_available" if change is None or not same else "stable" if abs(change) <= fcfg.time_tolerance
                      else "improving" if change < 0 else "slower")
        gaze_check = ("not_available" if gaze_change is None
                      else "settled" if abs(gaze_change) <= fcfg.gaze_tolerance_pts else "changing")
        row: dict[str, Any] = {
            "repetition": p.repetition, "version_level": p.version_level, "level": p.merge_level,
            "n_steps": p.n_steps, "total_s": round(p.total_s, 1),
            "rel_to_first_run": round(p.total_s / first_total, 3) if first_total > 0 else None,
            "change_vs_previous_pct": None if change is None else round(100 * change, 1), "time_check": time_check,
            "mtm_ratio": round(p.total_s / p.expected_s, 2) if p.expected_s else None,
            "errors": p.errors, "back_presses": p.back_presses, "gaze_check": gaze_check,
        }
        if shares[i] is not None:
            row["share_pct"] = {k: shares[i].get(k) for k in PROMPT_SHARES}
            row["instruction_share_pct"] = round(looking[i], 1)
            row["instruction_share_change_pts"] = None if gaze_change is None else round(gaze_change, 1)
            row["transitions_per_step"] = p.transitions_per_step
        history.append(row)
    return {
        "repetition": last.repetition,
        "runs_on_current_version": trailing([p.version_level == last.version_level for p in points]),
        "time_check": history[-1]["time_check"],
        "time_stable_runs": trailing([h["time_check"] == "stable" for h in history]),
        "time_tolerance_pct": round(100 * fcfg.time_tolerance, 1),
        "gaze_check": history[-1]["gaze_check"],
        "gaze_settled_runs": trailing([h["gaze_check"] == "settled" for h in history]),
        "gaze_tolerance_pts": fcfg.gaze_tolerance_pts,
        "errors_last_run": last.errors,
        "back_presses_last_run": last.back_presses,
        "mtm_ratio_last_run": history[-1]["mtm_ratio"],
        "history": history,
    }
