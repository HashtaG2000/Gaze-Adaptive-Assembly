"""Preprocessing outputs: per-step metrics and per-run summaries.

Numbering: every run has a `run` number (1, 2, 3, ...) and the participant-facing `repetition`
number. Every run is a regular repetition, so both are equal.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.instruction import InstructionSettings


class StepMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_index: int = Field(ge=0)
    covers: list[int] = Field(default_factory=list)   # base steps this step stands for (empty = [step_index])
    duration_s: float = Field(ge=0)
    duration_vs_expected_ratio: float = Field(ge=0)
    back_presses: int = Field(default=0, ge=0)
    observer_errors: int = Field(default=0, ge=0)     # steps the observer marked "error"
    observer_correct: int = Field(default=0, ge=0)    # steps the observer marked "correct"
    # --- gaze fields (stripped in the time_only condition) ---
    dwell_pct: dict[str, float] = Field(default_factory=dict)  # AOI -> percent, incl. off_screen/invalid
    first_aoi: Optional[str] = None
    transitions: list[str] = Field(default_factory=list)       # AOI visit sequence, duplicates collapsed
    revisit_count: int = Field(default=0, ge=0)
    n_valid_samples: int = Field(default=0, ge=0)


# StepMetrics fields removed before sending to the LLM in the time_only condition.
GAZE_METRIC_FIELDS: tuple[str, ...] = (
    "dwell_pct", "first_aoi", "transitions", "revisit_count", "n_valid_samples",
)


class RunTotals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_duration_s: float = Field(ge=0)
    total_expected_s: float = Field(ge=0)
    total_back_presses: int = Field(ge=0)
    total_observer_errors: int = Field(default=0, ge=0)


class RunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: int = Field(ge=1)
    repetition: int = Field(ge=1)
    instruction_set_id: str
    version_level: int = Field(ge=0)
    settings: InstructionSettings
    steps: list[StepMetrics]
    totals: RunTotals

    @property
    def label(self) -> str:
        return f"repetition {self.repetition}"
