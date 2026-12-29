"""Result of checking one LLM answer (logged with every call)."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ValidationOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)  # accepted but noteworthy
