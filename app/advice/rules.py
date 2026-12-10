"""Rule engine: explicit thresholds (data/rules/rule_engine.json) -> AdviceResult.

Order of the checks (first match wins):
    1. too early        repetition < min_repetition
    2. cooldown         fewer than cooldown_runs repetitions on the current version (after a change;
                        cooldown_runs = 2: the earliest next change is after the 2nd repetition)
    3. errors           errors_last_run > max_errors_last_run
    4. hide content     gaze only: a visible content element below its share threshold for
                        low_runs_needed repetitions in a row (hide_priority order), never the last one
    5. merge            time stable for stable_runs_needed repetitions in a row (+ at most
                        complexity.max_extra_runs extra for participants far above the MTM reference),
                        merge level below max
    6. otherwise        no adaptation
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.advice.features import FeatureConfig
from app.core.files import FileCache, read_json
from app.models.advice import AdviceResult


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

    version: int = 1
    draft: bool = True
    note: str = ""
    features: FeatureConfig = Field(default_factory=FeatureConfig)
    min_repetition: int = Field(default=3, ge=1)
    cooldown_runs: int = Field(default=2, ge=0)
    max_errors_last_run: int = Field(default=0, ge=0)
    stable_runs_needed: int = Field(default=2, ge=1)
    low_runs_needed: int = Field(default=2, ge=1)
    hide_priority: list[str] = Field(default_factory=lambda: ["video", "text", "image"])
    max_merge_level: int = Field(default=2, ge=0, le=2)
    complexity: ComplexityConfig = Field(default_factory=ComplexityConfig)


_configs: FileCache[RuleConfig] = FileCache(lambda p: RuleConfig.model_validate(read_json(p)), max_entries=4)


def load_rule_config(path: Path) -> RuleConfig:
    """Rule config from file (re-read when edited); defaults if the file does not exist."""
    p = Path(path)
    return _configs.get(p) if p.is_file() else RuleConfig()


def allowed_actions(features: dict[str, Any], max_merge_level: int = 2) -> list[str]:
    top = features.get("ladder_max_level")
    if top is not None:    # level ladder (decider rules / llm): only "stay" or "one level up"
        return ["none", "merge"] if features.get("merge_level", 0) < top else ["none"]
    visible = list(features.get("visible_content") or [])
    out = ["none"]
    if features.get("merge_level", 0) < max_merge_level:
        out.append("merge")
    if len(visible) > 1:                                   # never hide the last content element
        out += [f"hide_{el}" for el in ("text", "image", "video") if el in visible]
    return out


def _no(reason: str) -> AdviceResult:
    return AdviceResult(adapt_now=False, action="none", confidence=1.0, reason=reason)


def needed_stable_runs(features: dict[str, Any], cfg: RuleConfig) -> int:
    ratio = features.get("mtm_ratio_last_run")
    extra = 0
    if ratio is not None and ratio > cfg.complexity.ratio_ok:
        c = cfg.complexity
        extra = min(c.max_extra_runs, math.ceil((ratio - c.ratio_ok) / c.ratio_step) * c.extra_runs_per_step)
    return cfg.stable_runs_needed + extra


def decide(features: dict[str, Any], cfg: RuleConfig) -> AdviceResult:
    rep = features["repetition"]
    if rep < cfg.min_repetition:
        return _no(f"too early: repetition {rep} < {cfg.min_repetition}")
    if features["runs_on_current_version"] < cfg.cooldown_runs and rep > features["runs_on_current_version"]:
        return _no(f"cooldown: only {features['runs_on_current_version']} repetition(s) on the current version")
    if features["errors_last_run"] > cfg.max_errors_last_run:
        return _no(f"{features['errors_last_run']} error(s) in the last repetition")
    allowed = allowed_actions(features, cfg.max_merge_level)
    low = features.get("low_share_runs") or {}
    for el in cfg.hide_priority:
        if f"hide_{el}" in allowed and low.get(el, 0) >= cfg.low_runs_needed:
            thr = features["low_share_threshold_pct"].get(el)
            return AdviceResult(adapt_now=True, action=f"hide_{el}", confidence=1.0,
                                reason=f"{el} share below {thr}% for {low[el]} repetitions in a row")
    need = needed_stable_runs(features, cfg)
    if "merge" in allowed and features["time_stable_runs"] >= need:
        return AdviceResult(adapt_now=True, action="merge", confidence=1.0,
                            reason=f"time stable (±{features['time_tolerance_pct']}%) for "
                                   f"{features['time_stable_runs']} repetitions (needed {need})")
    return _no(f"no rule met (time stable {features['time_stable_runs']}/{need} repetitions)")
