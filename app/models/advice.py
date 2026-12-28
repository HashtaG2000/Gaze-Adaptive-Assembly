"""One decision after one repetition: the common answer of both deciders, the LLM's raw answer and
the log record. The rule engine and the LLM always both answer; the study group says which counts."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# merge  = one step more compact (next ladder level, or a repaired version back to its full level)
# repair = only the steps with recent errors are shown one level more detailed
# down   = the whole level one step more detailed
AdviceAction = Literal["none", "merge", "repair", "down"]
Check = Literal["not_available", "improving", "stable", "slower"]
GazeCheck = Literal["not_available", "settled", "changing"]


class AdviceResult(BaseModel):
    """A decision, in the same form for both deciders."""
    model_config = ConfigDict(extra="forbid")

    adapt_now: bool
    action: AdviceAction
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=600)


class LLMAnswer(BaseModel):
    """What the LLM writes, IN THIS ORDER: first the facts it read, then the reason, then the action.
    The model generates the fields one after another, so it cannot decide before it has looked at the
    data; the facts are compared with the features (validate_advice), so a decision based on wrong
    facts is refused."""
    model_config = ConfigDict(extra="forbid")

    time_check: Check
    gaze_check: GazeCheck
    errors_last_run: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=600)
    action: AdviceAction
    confidence: float = Field(ge=0, le=1)


class AdviceRecord(BaseModel):
    """advice.jsonl - one decision of one engine after one repetition."""
    model_config = ConfigDict(extra="forbid")

    t: float
    wall_time: datetime
    run: int
    engine: Literal["rules", "llm"]
    client: str                                   # "rules" or the LLM client name
    result: Optional[AdviceResult] = None         # None = invalid / failed (counts as "no advice")
    valid: bool = True
    errors: list[str] = Field(default_factory=list)
    latency_s: Optional[float] = None
    features: dict[str, Any] = Field(default_factory=dict)
