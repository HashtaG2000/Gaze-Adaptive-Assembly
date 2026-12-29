"""Dry run of the decision LLM on a recorded session - no participant, no UI.

Every repetition of the recording is sent to the LLM exactly as during the session (same features,
same retry) and compared with the rule engine: valid answer yes/no, action, reason, response time.
Use it to check a model or a changed prompt before a real session.

Usage (project root):
    .venv\\Scripts\\python scripts\\llm_dryrun.py sessions\\<folder> --llm ollama
    .venv\\Scripts\\python scripts\\llm_dryrun.py --latest --llm ollama
The report is written to exports/llm_dryrun_<stamp>.json.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from gaze_app.engines.factory import CLIENT_NAMES, make_llm_client
from gaze_app.memory.archive import list_sessions, load_session
from gaze_app.memory.config_store import load_config
from gaze_app.memory.ladder_store import make_ladder
from gaze_app.memory.prompt_store import PromptTemplates
from gaze_app.memory.rule_store import load_rule_config
from gaze_app.nodes.features import build_features, run_point_from_summary
from gaze_app.nodes.levels import ladder_features
from gaze_app.nodes.llm_advice import advice_job
from gaze_app.nodes.rules import decide


def dry_run(folder: Path, llm_name: str) -> dict[str, Any]:
    cfg = load_config()
    s = load_session(folder)
    runs = s.history.all()
    versions = {v.version_level: v for v in s.versions}
    if not runs or 0 not in versions:
        raise SystemExit(f"{folder.name}: no completed repetitions")
    llm = make_llm_client(llm_name, cfg)
    templates = PromptTemplates(cfg.resolve(cfg.paths.prompts))
    rule_cfg = load_rule_config(cfg.resolve(cfg.paths.rule_engine))
    ladder, _ = make_ladder(versions[0], cfg.resolve(cfg.paths.ladders))
    rows = []
    print(f"{folder.name}: {len(runs)} repetition(s), LLM {llm.name}\n")
    for k, summary in enumerate(runs, start=1):
        feats = build_features([run_point_from_summary(x) for x in runs[:k]], rule_cfg.features)
        feats.update(ladder_features(runs[:k], versions[summary.version_level], summary.settings.merge_level, ladder,
                                     rule_cfg.repair, rule_cfg.max_errors_last_run))
        rules = decide(feats, rule_cfg)
        rec = advice_job(llm, templates, feats, rule_cfg, summary.run, cfg.llm.advice_max_retries)["record"]
        rows.append({"repetition": summary.repetition, "valid": rec.valid, "errors": rec.errors,
                     "latency_s": rec.latency_s, "llm": rec.result.model_dump() if rec.result else None,
                     "rules": rules.model_dump()})
        print(f"rep {summary.repetition}: llm={rec.result.action if rec.result else 'INVALID':8} rules={rules.action:8} "
              f"{rec.latency_s:6.1f}s  {rec.result.reason[:90] if rec.result else '; '.join(rec.errors)}")
    report = {"session": folder.name, "llm": llm.name, "runs": rows, "valid": sum(r["valid"] for r in rows),
              "agreement_with_rules": sum(bool(r["llm"]) and r["llm"]["action"] == r["rules"]["action"] for r in rows)}
    print(f"\n{report['valid']}/{len(rows)} valid, {report['agreement_with_rules']} agree with the rule engine")
    return report


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", nargs="?", type=Path, help="session folder (or use --latest)")
    ap.add_argument("--latest", action="store_true", help="use the newest recording")
    ap.add_argument("--llm", choices=CLIENT_NAMES, default="mock")
    a = ap.parse_args(argv)
    cfg = load_config()
    folder = a.folder
    if a.latest or folder is None:
        sessions = [x for x in list_sessions(cfg.resolve(cfg.paths.sessions)) if x.runs]
        if not sessions:
            print("no recording with completed repetitions found")
            return 1
        folder = sessions[0].folder
    report = dry_run(folder, a.llm)
    out = cfg.resolve(cfg.paths.exports) / f"llm_dryrun_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), "utf-8")
    print(f"written: {out}")
    return 0
