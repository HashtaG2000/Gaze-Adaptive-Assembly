"""Plugs the real engines, storage and devices into a session. The only place that knows them all."""
from __future__ import annotations

from typing import Any, Callable, Optional

from gaze_app.common.paths import DEFAULT_CONFIG_PATH
from gaze_app.devices.camera import make_camera
from gaze_app.engines.factory import make_llm_client
from gaze_app.engines.images import load_jpeg
from gaze_app.engines.vision_engine import make_vision_client
from gaze_app.entities.ports import LLMClient, SessionServices, VisionClient
from gaze_app.entities.settings import AppConfig
from gaze_app.memory.ladder_store import make_ladder
from gaze_app.memory.prompt_store import PromptTemplates
from gaze_app.memory.repository import ContentRepository
from gaze_app.memory.rule_store import load_rule_config
from gaze_app.memory.session_logger import SessionLogger
from gaze_app.workflows.session import SessionController


def make_controller(cfg: AppConfig, window: Any, make_llm: Optional[Callable[[str], LLMClient]] = None,
                    repo: Optional[ContentRepository] = None,
                    vision_factory: Optional[Callable[[str], Optional[VisionClient]]] = None) -> SessionController:
    rules_path = cfg.resolve(cfg.paths.rule_engine)
    return SessionController(cfg, window, SessionServices(
        make_llm=make_llm or (lambda name: make_llm_client(name, cfg)),
        make_checker=vision_factory or (lambda name: make_vision_client(name, cfg)),
        make_camera=make_camera,
        load_image=load_jpeg,
        content=repo or ContentRepository(cfg),
        prompts=PromptTemplates(cfg.resolve(cfg.paths.prompts)),
        load_rules=lambda: load_rule_config(rules_path),
        load_ladder=lambda base: make_ladder(base, cfg.resolve(cfg.paths.ladders)),
        open_log=lambda meta, on_error: SessionLogger(
            cfg.resolve(cfg.paths.sessions), meta, (DEFAULT_CONFIG_PATH, rules_path), on_error),
    ))
