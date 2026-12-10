"""Features both deciders see: one RunPoint per repetition -> one plain dict (computed in code, so
the LLM never has to do arithmetic such as "is 65 s close to 60 s?").

A RunPoint is run-level on purpose: it can be built from a live RunSummary (per-step data
aggregated) or from the earlier study's spreadsheet (run-level frame counts), so the same rules
and the same LLM prompt can be replayed on old data.

Shares are percentages of ALL gaze samples of the run, weighted by step duration; steps without
any gaze sample are left out, and a run without any gaze sample has no shares (None, not 0 %):
    text, image, video, gamification, progress   element AOIs
    buttons   btn_back + btn_next + interaction (the "Next" hint)
    away      off_screen (looking at the bricks), other, invalid as reported
In the time_only condition every gaze value is removed before anything is decided.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models import CONTENT_ELEMENTS, RunSummary

SHARE_GROUPS: dict[str, tuple[str, ...]] = {
    "text": ("text",), "image": ("image",), "video": ("video",), "gamification": ("gamification",),
    "progress": ("progress",), "buttons": ("btn_back", "btn_next", "interaction"), "away": ("off_screen",),
    "other": ("other",), "invalid": ("invalid",),
}


class FeatureConfig(BaseModel):
    """Thresholds used to turn numbers into labelled facts (data/rules/rule_engine.json -> features)."""
    model_config = ConfigDict(extra="forbid")

    time_tolerance: float = Field(default=0.10, ge=0, le=1)       # |change vs previous run| <= this = stable
    low_share_pct: dict[str, float] = Field(default_factory=lambda: {"text": 5.0, "image": 5.0, "video": 10.0})


@dataclass
class RunPoint:
    repetition: int
    total_s: float
    n_steps: int
    version_level: int = 0
    merge_level: int = 0
    hidden: list[str] = field(default_factory=list)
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
        version_level=s.version_level, merge_level=s.settings.merge_level, hidden=list(s.settings.hidden_elements),
        expected_s=s.totals.total_expected_s or None, errors=s.totals.total_observer_errors,
        back_presses=s.totals.total_back_presses, shares=shares,
        transitions_per_step=round(sum(trans) / len(trans), 2) if trans and shares is not None else None)


def _trailing(flags: list[bool]) -> int:
    n = 0
    for f in reversed(flags):
        if not f:
            break
        n += 1
    return n


def build_features(points: list[RunPoint], condition: str, fcfg: FeatureConfig) -> dict[str, Any]:
    """Labelled facts about the latest repetition and its history (oldest first)."""
    if not points:
        raise ValueError("no runs")
    if condition not in ("gaze", "time_only"):
        raise ValueError(f"unknown condition {condition!r}")
    gaze = condition == "gaze"
    last = points[-1]
    first_total = points[0].total_s or 1.0
    history, stable, same_version = [], [], []
    for i, p in enumerate(points):
        prev = points[i - 1] if i else None
        change = (p.total_s / prev.total_s - 1.0) if prev and prev.total_s > 0 else None
        # a version change makes times jump: stability is only judged within one version
        is_stable = (change is not None and prev.version_level == p.version_level
                     and abs(change) <= fcfg.time_tolerance)
        stable.append(is_stable)
        same_version.append(p.version_level == last.version_level)
        row: dict[str, Any] = {
            "repetition": p.repetition, "version_level": p.version_level, "merge_level": p.merge_level,
            "hidden": p.hidden, "n_steps": p.n_steps, "total_s": round(p.total_s, 1),
            "rel_to_first_run": round(p.total_s / first_total, 3),
            "change_vs_previous_pct": None if change is None else round(100 * change, 1),
            "time_stable": is_stable,
            "mtm_ratio": round(p.total_s / p.expected_s, 2) if p.expected_s else None,
            "errors": p.errors, "back_presses": p.back_presses,
        }
        if gaze and p.shares is not None:
            row["share_pct"] = {k: p.shares.get(k) for k in ("text", "image", "video", "away", "buttons")}
            row["transitions_per_step"] = p.transitions_per_step
        history.append(row)

    visible = [el for el in CONTENT_ELEMENTS if el not in last.hidden]
    features: dict[str, Any] = {
        "condition": condition,
        "repetition": last.repetition,
        "merge_level": last.merge_level,
        "hidden": last.hidden,
        "visible_content": visible,
        "runs_on_current_version": _trailing(same_version),
        "time_stable_runs": _trailing(stable),
        "time_tolerance_pct": round(100 * fcfg.time_tolerance, 1),
        "errors_last_run": last.errors,
        "back_presses_last_run": last.back_presses,
        "mtm_ratio_last_run": history[-1]["mtm_ratio"],
        "history": history,
    }
    if gaze:
        low: dict[str, int] = {}
        for el in ("text", "image", "video"):
            thr = fcfg.low_share_pct.get(el)
            flags = [p.shares is not None and thr is not None and el not in p.hidden
                     and (p.shares.get(el) or 0.0) < thr for p in points]
            low[el] = _trailing(flags)
        features["low_share_threshold_pct"] = dict(fcfg.low_share_pct)
        features["low_share_runs"] = low
    return features
