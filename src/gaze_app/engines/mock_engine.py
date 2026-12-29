"""Deterministic stand-in for tests and dry runs without a model: it answers with the default rules
(src/gaze_app/nodes/rules.py), so it does NOT show how a real LLM decides. Use Ollama for that."""
from __future__ import annotations

import json
from typing import Any

from gaze_app.nodes.rules import RuleConfig, decide


class MockLLMClient:
    name = "mock"
    confidence = 0.7

    def prepare(self) -> None:
        pass

    def complete_json(self, prompt: str, schema: dict[str, Any], payload: dict[str, Any]) -> str:
        f = payload["features"]
        res = decide(f, RuleConfig())
        return json.dumps({"time_check": f["time_check"], "gaze_check": f["gaze_check"],
                           "errors_last_run": f["errors_last_run"], "reason": f"[mock] {res.reason}",
                           "action": res.action, "confidence": self.confidence})
