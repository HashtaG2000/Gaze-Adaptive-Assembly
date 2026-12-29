"""Load config/config.yaml ($GAZE_APP_CONFIG if set) into the typed settings."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from gaze_app.common.files import read_text
from gaze_app.common.paths import DEFAULT_CONFIG_PATH
from gaze_app.entities.settings import AppConfig


class ConfigError(ValueError):
    """config.yaml missing, unreadable or invalid (message lists every problem)."""


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
    path = Path(path)
    try:
        raw = yaml.safe_load(read_text(path, max_bytes=2 * 1024 * 1024))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: must contain a mapping at the top level")
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise ConfigError(f"{path}: {problems}") from exc
