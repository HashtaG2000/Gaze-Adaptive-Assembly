"""LLM client interface.

Every client returns the RAW response text; parsing and validation happen in
app/advice/llm_advice.py, so invalid output is handled (and logged) the same way for all of them.

`payload` is the structured input the prompt was built from. Real models ignore it and use
`prompt`; the mock client uses it to behave deterministically.
"""
from __future__ import annotations

from typing import Any, Protocol


class LLMError(RuntimeError):
    """The model call failed (not running, timeout, refused, unusable reply ...)."""


class LLMClient(Protocol):
    name: str

    def prepare(self) -> None:
        """Load the model and make one test call before the session. Raise LLMError if it cannot be used."""
        ...

    def complete_json(self, prompt: str, schema: dict[str, Any], payload: dict[str, Any]) -> str:
        """Return the model's raw text (expected to be JSON matching `schema`). Raise LLMError."""
        ...
