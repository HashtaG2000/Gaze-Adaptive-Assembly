"""Shadow advice: after every repetition a rule engine and the LLM each say whether (and how) they
would adapt the instructions now. Same input features, same answer schema, so the two can be
compared. Advice is only logged; it never changes what the participant sees."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# merge  = one step more compact (next ladder level, or a repaired version back to its full level)
# repair = only the steps with recent errors are shown one level more detailed (level ladder only)
# down   = the whole level one step more detailed (level ladder only)
AdviceAction = Literal["none", "merge", "repair", "down", "hide_text", "hide_image", "hide_video"]
ADVICE_ACTIONS: tuple[str, ...] = ("none", "merge", "repair", "down", "hide_text", "hide_image", "hide_video")


class AdviceResult(BaseModel):
    """Strict answer schema of both deciders (rule engine and LLM)."""
    model_config = ConfigDict(extra="forbid")

    adapt_now: bool
    action: AdviceAction
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=600)


class AdviceRecord(BaseModel):
    """advice.jsonl - one shadow decision of one engine after one repetition."""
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
