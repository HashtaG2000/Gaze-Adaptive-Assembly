"""LLM advice: the same features as the rule engine, soft guidance instead of thresholds.
Both engines get the same data, so only the way of deciding differs. Prompt: data/prompts/advice.txt.

advice_job() is pure (runs in a worker thread): build prompt -> call -> validate. An answer that is
not valid, not allowed or contradicts the data is sent back once with the list of mistakes
(llm.advice_max_retries); after that it counts as "no decision". Every attempt is logged.
"""
from __future__ import annotations

import json
import time
from typing import Any, Optional

from pydantic import ValidationError

from gaze_app.common import clock
from gaze_app.common.clock import wall_now
from gaze_app.entities import LLMCallRecord, ValidationOutcome
from gaze_app.entities.advice import AdviceRecord, AdviceResult, LLMAnswer
from gaze_app.entities.ports import LLMClient, LLMError
from gaze_app.entities.ports import Prompts
from gaze_app.nodes.rules import RuleConfig, allowed_actions, decide
from gaze_app.nodes.validate import parse_json, pydantic_errors

CHECKED_FACTS = ("time_check", "gaze_check", "errors_last_run")


def build_advice_prompt(templates: Prompts, features: dict[str, Any],
                        rule_cfg: RuleConfig) -> tuple[str, dict[str, Any], dict[str, Any]]:
    allowed = allowed_actions(features, rule_cfg)
    schema = LLMAnswer.model_json_schema()
    # only the allowed actions can be generated (structured output); validate_advice checks again
    schema["properties"]["action"]["enum"] = list(allowed)
    prompt = templates.render(
        "advice", repetition=features["repetition"], allowed=", ".join(allowed),
        features=json.dumps(features, ensure_ascii=False, indent=1), schema=json.dumps(schema, ensure_ascii=False))
    return prompt, schema, {"features": features, "allowed_actions": allowed}


def validate_advice(raw: Optional[str], features: dict[str, Any], rule_cfg: RuleConfig
                    ) -> tuple[Optional[AdviceResult], ValidationOutcome]:
    try:
        ans = LLMAnswer.model_validate_json(json.dumps(parse_json(raw)), strict=True)
    except ValidationError as exc:
        return None, ValidationOutcome(ok=False, errors=pydantic_errors(exc))
    except ValueError as exc:
        return None, ValidationOutcome(ok=False, errors=[f"not valid JSON: {exc}"])
    errors = [f"{k} is {features[k]!r} in the features, not {getattr(ans, k)!r}"
              for k in CHECKED_FACTS if getattr(ans, k) != features[k]]
    allowed = allowed_actions(features, rule_cfg)
    if ans.action not in allowed:
        errors.append(f"action {ans.action!r} not allowed now (allowed: {allowed})")
    if errors:
        return None, ValidationOutcome(ok=False, errors=errors)
    return (AdviceResult(adapt_now=ans.action != "none", action=ans.action, confidence=ans.confidence,
                         reason=ans.reason), ValidationOutcome(ok=True))


def rules_record(run: int, features: dict[str, Any], cfg: RuleConfig) -> AdviceRecord:
    t0 = time.perf_counter()
    res = decide(features, cfg)
    return AdviceRecord(t=clock.now(), wall_time=wall_now(), run=run, engine="rules", client="rules", result=res,
                        latency_s=round(time.perf_counter() - t0, 4), features=features)


def advice_job(client: LLMClient, templates: Prompts, features: dict[str, Any], rule_cfg: RuleConfig,
               run: int, max_retries: int) -> dict[str, Any]:
    """LLM advice for one repetition -> {"record": AdviceRecord, "calls": [LLMCallRecord, ...]}."""
    first_prompt, schema, payload = build_advice_prompt(templates, features, rule_cfg)
    prompt, calls, result, started = first_prompt, [], None, time.perf_counter()
    for attempt in range(1, max_retries + 2):
        t0 = time.perf_counter()
        raw, err = None, None
        try:
            raw = client.complete_json(prompt, schema, payload)
        except LLMError as exc:
            err = str(exc)
        except Exception as exc:  # noqa: BLE001 - client bugs: never kill the worker
            err = f"{exc.__class__.__name__}: {exc}"
        if err is None:
            result, outcome = validate_advice(raw, features, rule_cfg)
        else:
            outcome = ValidationOutcome(ok=False, errors=[f"LLM call failed: {err}"])
        calls.append(LLMCallRecord(t=clock.now(), wall_time=wall_now(), call="advice", client=client.name,
                                   attempt=attempt, prompt=prompt, raw_response=raw, validation=outcome, error=err,
                                   latency_s=round(time.perf_counter() - t0, 3), run=run))
        if result is not None:
            break
        if raw is not None:      # answered, but wrongly: say what was wrong
            prompt = first_prompt + "\n" + templates.render("advice_retry", errors="\n".join(
                f"- {e}" for e in outcome.errors), answer=raw)
    record = AdviceRecord(t=clock.now(), wall_time=wall_now(), run=run, engine="llm", client=client.name,
                          result=result, valid=result is not None, errors=calls[-1].validation.errors,
                          latency_s=round(time.perf_counter() - started, 3), features=features)
    return {"record": record, "calls": calls}
