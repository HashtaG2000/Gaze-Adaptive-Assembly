"""Create an LLM client by name ('mock' | 'ollama'). Everything runs on the lab computer."""
from __future__ import annotations

from gaze_app.entities.ports import LLMClient
from gaze_app.entities.settings import AppConfig

CLIENT_NAMES = ("mock", "ollama")


def make_llm_client(name: str, cfg: AppConfig) -> LLMClient:
    if name == "mock":
        from gaze_app.engines.mock_engine import MockLLMClient
        return MockLLMClient()
    if name == "ollama":
        from gaze_app.engines.ollama_engine import OllamaClient
        return OllamaClient(cfg.llm.ollama)
    raise ValueError(f"unknown LLM client {name!r}")
