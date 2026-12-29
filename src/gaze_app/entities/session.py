"""What was chosen for one session (pre-flight settings and the participant's intake)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gaze_app.entities.instruction import InstructionSet


@dataclass
class SetupChoice:
    participant_id: str
    instruction_set_path: Path
    instruction_set: InstructionSet
    condition: str              # always "gaze" (recorded in session.json and the export)
    gaze_source_name: str
    llm_client: str
    questionnaire: dict[str, Any] = field(default_factory=dict)
    gamification: bool = True   # gamification elements shown at session start
    decider: str = "rules"      # rules | llm (belongs to the task, config.yaml -> tasks)
