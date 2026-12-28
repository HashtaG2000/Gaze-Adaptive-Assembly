"""Prompt templates: data/prompts/<name>.txt with $placeholders (string.Template). Editable without
touching code and re-read when changed."""
from __future__ import annotations

from pathlib import Path
from string import Template
from typing import Any

from app.core.files import FileCache, read_text

_templates: FileCache[str] = FileCache(lambda p: read_text(p, max_bytes=512 * 1024), max_entries=16)


class PromptTemplates:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)

    def get(self, name: str) -> str:
        try:
            return _templates.get(self.dir / f"{name}.txt")
        except OSError as exc:
            raise FileNotFoundError(f"prompt template '{name}.txt' missing in {self.dir}") from exc

    def render(self, name: str, **values: Any) -> str:
        return Template(self.get(name)).safe_substitute({k: str(v) for k, v in values.items()})
