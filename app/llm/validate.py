"""Parsing helpers for model output (strict: nothing is guessed or repaired)."""
from __future__ import annotations

import json
from typing import Any, Optional

from pydantic import ValidationError


def parse_json(raw: Optional[str]) -> Any:
    """Raises ValueError (json.JSONDecodeError is one) if there is no valid JSON."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("no response")
    if text.startswith("```"):  # tolerate a markdown code fence
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:]
    return json.loads(text)


def pydantic_errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
