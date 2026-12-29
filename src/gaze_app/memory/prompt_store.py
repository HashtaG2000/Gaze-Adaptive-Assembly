"""Prompt templates: data/prompts/<name>.txt with $placeholders (string.Template). Editable without
touching code and re-read when changed."""
from __future__ import annotations

from pathlib import Path
from string import Template
from typing import Any

from gaze_app.common.files import FileCache, read_text, write_text_atomic

_templates: FileCache[str] = FileCache(lambda p: read_text(p, max_bytes=512 * 1024), max_entries=16)


# without these the model would not see the data, or the app could not read its answer
REQUIRED = {"advice": ("repetition", "allowed", "features", "schema")}


class PromptTemplates:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)

    def get(self, name: str) -> str:
        try:
            return _templates.get(self.dir / f"{name}.txt")
        except OSError as exc:
            raise FileNotFoundError(f"prompt template '{name}.txt' missing in {self.dir}") from exc

    def save(self, name: str, text: str) -> None:
        found = set(Template(text).get_identifiers())
        missing = [f"${k}" for k in REQUIRED.get(name, ()) if k not in found]
        if missing:
            raise ValueError(f"missing in the prompt: {', '.join(missing)}")
        path = self.dir / f"{name}.txt"
        write_text_atomic(path, text)
        _templates.invalidate(path)

    def render(self, name: str, **values: Any) -> str:
        return Template(self.get(name)).safe_substitute({k: str(v) for k, v in values.items()})
