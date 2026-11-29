"""Dry run of the LLM on a recorded session - no participant, no UI.

For every repetition of the recording it sends
    advice     the shadow-advice call (would you adapt now, and how?)
    analysis   the layout-analysis call, for repetitions after which the participant asked for a change
to the chosen LLM and reports: valid answer yes/no, decision, reason and response time.
Use it to check a model / prompt before a real session.

Usage (project root):
    .venv\\Scripts\\python -m tools.llm_dryrun sessions\\<folder> --llm ollama [--call advice|analysis|both]
    .venv\\Scripts\\python -m tools.llm_dryrun --latest --llm gemini
The report is written to exports/llm_dryrun_<stamp>.json. API keys come from the environment only.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.advice.features import build_features, run_point_from_summary
from app.advice.llm_advice import advice_job, load_reference
from app.advice.rules import decide, load_rule_config
from app.config import load_config
from app.llm.factory import make_llm_client
from app.llm.prompts import PromptTemplates
from app.models import ParticipantRequest
from app.pipeline.archive import list_sessions, load_session


def _request_after(session, run: int) -> Optional[ParticipantRequest]:
    for d in session.decisions:
        if d.decision == "request" and d.run == run and d.detail:
            try:
                return ParticipantRequest.model_validate(d.detail)
            except ValueError:
                return None
    return None


def dry_run(folder: Path, llm_name: str, call: str = "advice") -> dict[str, Any]:
    from app.loop.controller import analysis_job       # pure job function, no UI needed
    cfg = load_config()
    s = load_session(folder)
    runs = s.history.all()
    if not runs:
        raise SystemExit(f"{folder.name}: no completed repetitions")
    condition = str(s.meta.get("condition", "gaze"))
    llm = make_llm_client(llm_name, cfg)
    templates = PromptTemplates(cfg.resolve(cfg.paths.prompts))
    rule_cfg = load_rule_config(cfg.resolve(cfg.paths.rule_engine))
    ref = load_reference(cfg.resolve(cfg.paths.reference))
    versions = {v.version_level: v for v in s.versions}
    base = versions.get(0)
    rules_text = None
    report: dict[str, Any] = {"session": folder.name, "condition": condition, "llm": llm.name, "runs": []}
    print(f"{folder.name}: {len(runs)} repetition(s), condition {condition}, LLM {llm.name}\n")
    for k, summary in enumerate(runs, start=1):
        entry: dict[str, Any] = {"run": summary.run, "repetition": summary.repetition}
        if call in ("advice", "both"):
            feats = build_features([run_point_from_summary(x) for x in runs[:k]], condition, rule_cfg.features)
            rules = decide(feats, rule_cfg)
            out = advice_job(llm, templates, feats, ref, cfg.advice.reference_group, rule_cfg, summary.run)
            rec = out["record"]
            entry["advice"] = {"valid": rec.valid, "errors": rec.errors, "latency_s": rec.latency_s,
                               "llm": rec.result.model_dump() if rec.result else None, "rules": rules.model_dump(),
                               "raw": out["call"].raw_response}
            llm_txt = f"{rec.result.action} ({rec.result.confidence:.2f})" if rec.result else "INVALID"
            print(f"rep {summary.repetition}: advice  llm={llm_txt:22} rules={rules.action:11} {rec.latency_s:6.1f}s"
                  + (f"  errors: {'; '.join(rec.errors)}" if rec.errors else f"  {rec.result.reason[:90]}"))
        req = _request_after(s, summary.run)
        if call in ("analysis", "both") and req is not None and base is not None:
            current = versions.get(summary.version_level, base)
            if rules_text is None:
                from app.core.repository import ContentRepository
                rules_text = ContentRepository(cfg).rules().render()
            res = analysis_job(llm, templates, rules_text, condition, base, current,
                               runs[max(0, k - cfg.loop.history_k):k], req, [], summary.run)
            rec = res["record"]
            entry["analysis"] = {"request": req.model_dump(), "valid": rec.validation.ok,
                                 "errors": rec.validation.errors, "latency_s": rec.latency_s,
                                 "fallback_used": res["fallback"], "result": res["result"].model_dump()}
            print(f"rep {summary.repetition}: analysis valid={rec.validation.ok} level={res['result'].target_merge_level} "
                  f"{rec.latency_s:6.1f}s  {res['result'].participant_message[:80]}")
        report["runs"].append(entry)
    adv = [r["advice"] for r in report["runs"] if "advice" in r]
    if adv:
        valid = sum(a["valid"] for a in adv)
        agree = sum(1 for a in adv if a["llm"] and a["llm"]["action"] == a["rules"]["action"])
        lat = [a["latency_s"] for a in adv if a["latency_s"] is not None]
        report["summary"] = {"advice_valid": valid, "advice_total": len(adv), "agreement_with_rules": agree,
                             "mean_latency_s": round(sum(lat) / len(lat), 2) if lat else None}
        print(f"\nadvice: {valid}/{len(adv)} valid, {agree} agree with the rule engine, "
              f"mean {report['summary']['mean_latency_s']} s per call")
    return report


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", nargs="?", type=Path, help="session folder (or use --latest)")
    ap.add_argument("--latest", action="store_true", help="use the newest recording")
    ap.add_argument("--llm", choices=("mock", "ollama", "gemini"), default="mock")
    ap.add_argument("--call", choices=("advice", "analysis", "both"), default="advice")
    a = ap.parse_args(argv)
    cfg = load_config()
    folder = a.folder
    if a.latest or folder is None:
        sessions = [x for x in list_sessions(cfg.resolve(cfg.paths.sessions)) if x.runs]
        if not sessions:
            print("no recording with completed repetitions found")
            return 1
        folder = sessions[0].folder
    report = dry_run(folder, a.llm, a.call)
    out = cfg.resolve(cfg.paths.exports) / f"llm_dryrun_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), "utf-8")
    print(f"written: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
