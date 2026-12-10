"""LLM advice: the same features as the rule engine, soft guidance instead of thresholds, plus the
learning curve of an earlier study as a reference. Prompt wording: data/prompts/advice.txt.

advice_job() is pure (runs in a worker thread): build prompt -> call -> validate. Invalid output
counts as "no advice" and is logged with its errors, exactly like the other LLM calls.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from app import clock
from app.advice.rules import RuleConfig, allowed_actions, decide
from app.core.files import FileCache, read_json
from app.llm.client import LLMClient, LLMError
from app.llm.prompts import PromptTemplates
from app.llm.validate import _parse_json, _pydantic_errors
from app.models import LLMCallRecord, ValidationOutcome
from app.models.advice import AdviceRecord, AdviceResult
from app.pipeline.logger import wall_now

_refs: FileCache[dict] = FileCache(read_json, max_entries=4)


def load_reference(path: Path) -> Optional[dict]:
    p = Path(path)
    try:
        return _refs.get(p) if p.is_file() else None
    except (OSError, ValueError):
        return None


def reference_rows(ref: Optional[dict], group: str, condition: str) -> list[dict[str, Any]]:
    """Typical learning curve per repetition from the earlier study (gaze shares only for `gaze`)."""
    g = (ref or {}).get("groups", {}).get(group)
    if not g:
        return []
    rows = []
    for r in g.get("runs", []):
        row: dict[str, Any] = {"repetition": r["run"], "rel_to_first_run_median": r.get("rel_time_median")}
        if condition == "gaze":
            row["share_pct_mean"] = {k: v.get("mean") for k, v in (r.get("share_pct") or {}).items()}
        rows.append(row)
    return rows


def build_advice_prompt(templates: PromptTemplates, features: dict[str, Any], ref: Optional[dict], group: str,
                        rule_cfg: RuleConfig) -> tuple[str, dict[str, Any], dict[str, Any]]:
    allowed = allowed_actions(features, rule_cfg.max_merge_level)
    rows = reference_rows(ref, group, features["condition"])
    payload = {"features": features, "allowed_actions": allowed, "reference": rows}
    schema = AdviceResult.model_json_schema()
    # only the allowed actions can be generated (structured output); validate_advice checks again
    schema["properties"]["action"]["enum"] = list(allowed)
    ref_doc = (f"{(ref or {}).get('groups', {}).get(group, {}).get('label', group)} group of an earlier study "
               f"({(ref or {}).get('task', 'different task')}); typical, not a target") if rows else "none available"
    prompt = templates.render(
        "advice", condition=features["condition"], repetition=features["repetition"],
        allowed=", ".join(allowed), reference_doc=ref_doc,
        reference=json.dumps(rows, ensure_ascii=False, indent=1),
        features=json.dumps(features, ensure_ascii=False, indent=1), schema=json.dumps(schema, ensure_ascii=False))
    return prompt, schema, payload


def validate_advice(raw: Optional[str], features: dict[str, Any], max_merge_level: int = 2
                    ) -> tuple[Optional[AdviceResult], ValidationOutcome]:
    try:
        data = _parse_json(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        return None, ValidationOutcome(ok=False, errors=[f"not valid JSON: {exc}"])
    try:
        res = AdviceResult.model_validate_json(json.dumps(data), strict=True)
    except ValidationError as exc:
        return None, ValidationOutcome(ok=False, errors=_pydantic_errors(exc))
    errors = []
    allowed = allowed_actions(features, max_merge_level)
    if res.action not in allowed:
        errors.append(f"action {res.action!r} not allowed now (allowed: {allowed})")
    if res.adapt_now != (res.action != "none"):
        errors.append("adapt_now must be true exactly when action is not 'none'")
    if errors:
        return None, ValidationOutcome(ok=False, errors=errors)
    return res, ValidationOutcome(ok=True)


def mock_advice(payload: dict[str, Any]) -> dict[str, Any]:
    """Deterministic stand-in: the default rules, reported with lower confidence."""
    res = decide(payload["features"], RuleConfig())
    return {"adapt_now": res.adapt_now, "action": res.action, "confidence": 0.7, "reason": f"[mock] {res.reason}"}


def rules_record(run: int, features: dict[str, Any], cfg: RuleConfig) -> AdviceRecord:
    t0 = time.perf_counter()
    res = decide(features, cfg)
    return AdviceRecord(t=clock.now(), wall_time=wall_now(), run=run, engine="rules", client="rules", result=res,
                        latency_s=round(time.perf_counter() - t0, 4), features=features)


def advice_job(client: LLMClient, templates: PromptTemplates, features: dict[str, Any], ref: Optional[dict],
               group: str, rule_cfg: RuleConfig, run: int) -> dict[str, Any]:
    """LLM advice for one repetition -> {"record": AdviceRecord, "call": LLMCallRecord}."""
    prompt, schema, payload = build_advice_prompt(templates, features, ref, group, rule_cfg)
    t0 = time.perf_counter()
    raw, err = None, None
    try:
        raw = client.complete_json("advice", prompt, schema, payload)  # type: ignore[arg-type]
    except LLMError as exc:
        err = str(exc)
    except Exception as exc:  # noqa: BLE001 - provider SDK bugs: never kill the worker
        err = f"{exc.__class__.__name__}: {exc}"
    latency = round(time.perf_counter() - t0, 3)
    if err is None:
        result, outcome = validate_advice(raw, features, rule_cfg.max_merge_level)
    else:
        result, outcome = None, ValidationOutcome(ok=False, errors=[f"LLM call failed: {err}"])
    call = LLMCallRecord(t=clock.now(), wall_time=wall_now(), call="advice", client=client.name, prompt=prompt,
                         raw_response=raw, validation=outcome, error=err, latency_s=latency, run=run)
    record = AdviceRecord(t=clock.now(), wall_time=wall_now(), run=run, engine="llm", client=client.name,
                          result=result, valid=outcome.ok, errors=outcome.errors, latency_s=latency, features=features)
    return {"record": record, "call": call}
