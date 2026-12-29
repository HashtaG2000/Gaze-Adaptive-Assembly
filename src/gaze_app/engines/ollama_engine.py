"""Local models via Ollama (https://ollama.com) - no API key, data stays on the lab computer.

Setup: install Ollama, then `ollama pull <model>` (model names in config.yaml: llm.ollama.model for
the decisions, verification.ollama_model for the step checker). Uses /api/chat with `format` = JSON
schema (structured output). Only connects to the configured host (default 127.0.0.1).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Optional

from gaze_app.entities.ports import LLMError
from gaze_app.entities.settings import OllamaConfig

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
TEST_SCHEMA = {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"]}


def ollama_chat(cfg: OllamaConfig, model: str, prompt: str, schema: dict[str, Any], timeout_s: float,
                images: Optional[list[str]] = None) -> str:
    """One chat call -> the reply text. images: base64 strings. Every failure is an LLMError."""
    message: dict[str, Any] = {"role": "user", "content": prompt}
    if images:
        message["images"] = images
    options: dict[str, Any] = {"temperature": cfg.temperature, "num_predict": cfg.num_predict}
    if cfg.num_ctx:
        options["num_ctx"] = cfg.num_ctx
    body: dict[str, Any] = {"model": model, "messages": [message], "format": schema, "stream": False,
                            "options": options, "keep_alive": cfg.keep_alive}
    if cfg.think is not None:
        body["think"] = cfg.think
    req = urllib.request.Request(f"http://{cfg.host}:{cfg.port}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 (configured local host)
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise LLMError(f"Ollama HTTP {exc.code}: {exc.read(2000).decode('utf-8', 'replace')}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if isinstance(getattr(exc, "reason", exc), ConnectionRefusedError):
            raise LLMError("Ollama is not running. Start the Ollama app on this PC.") from exc
        raise LLMError(f"Ollama not reachable at {cfg.host}:{cfg.port} ({exc})") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise LLMError("Ollama response too large")
    try:
        text = json.loads(raw.decode("utf-8"))["message"]["content"]
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError(f"unexpected Ollama response: {raw[:300]!r}") from exc
    if not isinstance(text, str) or not text.strip():
        raise LLMError("empty response from Ollama")
    return text


class OllamaClient:
    name = "ollama"

    def __init__(self, cfg: OllamaConfig) -> None:
        self.cfg = cfg

    def prepare(self) -> None:
        """Loads the model (slow the first time) and checks that it answers with valid JSON."""
        text = ollama_chat(self.cfg, self.cfg.model, 'Reply with {"ready": true}.', TEST_SCHEMA,
                           self.cfg.load_timeout_s)
        try:
            json.loads(text)
        except ValueError as exc:
            raise LLMError(f"the model '{self.cfg.model}' does not answer with JSON: {text[:200]!r}") from exc

    def complete_json(self, prompt: str, schema: dict[str, Any], payload: dict[str, Any]) -> str:
        return ollama_chat(self.cfg, self.cfg.model, prompt, schema, self.cfg.timeout_s)
