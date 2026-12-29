"""The thresholds of both deciders on disk (data/rules/rule_engine.json)."""
from __future__ import annotations

from pathlib import Path

from gaze_app.common.files import FileCache, read_json, write_json_atomic
from gaze_app.nodes.rules import RuleConfig

_configs: FileCache[RuleConfig] = FileCache(lambda p: RuleConfig.model_validate(read_json(p)), max_entries=4)


def load_rule_config(path: Path) -> RuleConfig:
    """Rule config from file (re-read when edited); defaults if the file does not exist."""
    p = Path(path)
    return _configs.get(p) if p.is_file() else RuleConfig()


def save_rule_config(path: Path, cfg: RuleConfig) -> None:
    write_json_atomic(Path(path), cfg.model_dump(mode="json"))
    _configs.invalidate(path)
