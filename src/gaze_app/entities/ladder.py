"""Pre-made instruction levels of one base set (data/ladders/<base_id>.json)."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from gaze_app.entities.instruction import InstructionSet

MAX_LEVEL = 2          # InstructionSettings.merge_level is 0..2


class LadderFile(BaseModel):
    """The levels above the base set (level 1 first)."""
    model_config = ConfigDict(extra="forbid")

    base_id: str
    source: str = ""                              # where the levels come from (documentation only)
    levels: list[InstructionSet] = Field(min_length=1, max_length=MAX_LEVEL)
