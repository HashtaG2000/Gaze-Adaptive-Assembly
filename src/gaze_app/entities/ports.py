"""Interfaces the inner layers need from the outside world.

nodes and workflows only know these; engines, memory and devices implement them, and
gaze_app/bootstrap.py plugs the real ones in. That keeps every import pointing inwards.

Every model client returns the RAW response text; parsing and validation happen in nodes, so
invalid output is handled (and logged) the same way for all of them.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from gaze_app.entities.content import Survey
from gaze_app.entities.instruction import InstructionSet
from gaze_app.entities.logs import SessionMeta


class LLMError(RuntimeError):
    """The model call failed (not running, timeout, refused, unusable reply ...)."""


class LLMClient(Protocol):
    """`payload` is the structured input the prompt was built from. Real models ignore it and use
    `prompt`; the mock engine uses it to behave deterministically."""
    name: str

    def prepare(self) -> None:
        """Load the model and make one test call before the session. Raise LLMError if it cannot be used."""
        ...

    def complete_json(self, prompt: str, schema: dict[str, Any], payload: dict[str, Any]) -> str:
        """Return the model's raw text (expected to be JSON matching `schema`). Raise LLMError."""
        ...


class VisionClient(Protocol):
    name: str

    def compare(self, prompt: str, schema: dict[str, Any], reference: bytes, photo: bytes) -> str:
        ...


class Prompts(Protocol):
    def render(self, name: str, **values: Any) -> str:
        ...


ImageLoader = Callable[[Path, int], bytes]        # (file, longest side in px) -> JPEG bytes


class ContentStore(Protocol):
    def survey(self, survey_id: str) -> Optional[Survey]:
        ...

    def media_file(self, rel: str) -> Optional[Path]:
        ...


@dataclass
class SessionServices:
    """Everything a session needs from the outer layers (built in gaze_app/bootstrap.py)."""
    make_llm: Callable[[str], LLMClient]
    make_checker: Callable[[str], Optional[VisionClient]]
    make_camera: Callable[[str, Any], Any]                       # (name, camera config) -> camera device
    load_image: ImageLoader
    content: ContentStore
    prompts: Prompts
    load_rules: Callable[[], Any]                                # -> nodes.rules.RuleConfig
    load_ladder: Callable[[InstructionSet], tuple[list[InstructionSet], str]]
    open_log: Callable[[SessionMeta, Callable[[str], None]], Any]   # (meta, on_error) -> session log
