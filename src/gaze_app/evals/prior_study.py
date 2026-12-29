"""Use the earlier study (Results_Combined.xlsx) without copying it.

    summarize  -> data/reference/prior_study.json: learning curve per group and repetition
                  (aggregates only: medians / means / SDs, no participant rows, no initials)
    replay     -> exports/prior_replay_<stamp>/: run the rule engine (and optionally the LLM advice)
                  over every participant, repetition by repetition, and report when each engine
                  would first have adapted, and how

Usage (project root):
    .venv\\Scripts\\python scripts\\prior_study.py summarize ..\\Results_Combined.xlsx
    .venv\\Scripts\\python scripts\\prior_study.py replay ..\\Results_Combined.xlsx [--llm mock|ollama]
        [--group BUB] [--max-participants 5]

Reading the workbook (sheet Gesamt_Kurz, one row per participant, header in row 2):
    D{run}_{step}             step time in s (7 runs x 26 steps)
    Frames_<AOI>_{run}        frames per AOI and run: Text, Bild (image), Video, Nichts (looking
                              away), Fortschritt (progress bar), Weiter (next button), Komplett (total)
    back-button frames        = Komplett - all other AOIs (their headers are mislabelled in the file)
Known problems handled here: identical data blocks (a copied row) are kept once; the group label
"BUB/BLB???" is counted as BUB, as in the original analysis; frame rates differ between
recordings, so only shares (percent of a run's frames) are used, never absolute frames.
The old study had no adaptation, no MTM reference and no error data - replay treats those as
absent. It used a different task (FischerTechnik, 26 steps), so use the shape of the curves.
"""
from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from gaze_app.memory.config_store import load_config
from gaze_app.memory.rule_store import load_rule_config
from gaze_app.nodes.features import RunPoint, build_features
from gaze_app.entities.ladder import MAX_LEVEL
from gaze_app.nodes.rules import RuleConfig, decide

SHEET = "Gesamt_Kurz"
GROUP_LABELS = {"BLB": "gaze interaction", "BUB": "buttons", "SPB": "speech"}
AOI_PREFIX = {"text": "Frames_Text", "image": "Frames_Bild", "video": "Frames_Video", "away": "Frames_Nichts",
              "progress": "Frames_Fortschritt", "next": "Frames_Weiter", "total": "Frames_Komplett"}
N_RUNS, N_STEPS = 7, 26
# everybody in the old study stayed on the most detailed level and errors were not recorded
BASE_LEVEL = {"level": 0, "ladder_max_level": MAX_LEVEL, "split_steps": [], "repair_candidates": [],
              "error_situation": "no_errors_last_run"}


@dataclass
class Participant:
    code: str                       # anonymous: <group>_<nn>
    group: str
    step_times: list[list[float]]   # [run][step]
    frames: list[dict[str, float]]  # [run] -> aoi -> frames
    notes: list[str] = field(default_factory=list)


def read_prior(path: Path) -> tuple[list[Participant], list[str]]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    if SHEET not in wb.sheetnames:
        raise ValueError(f"sheet {SHEET!r} not found in {path.name}")
    rows = list(wb[SHEET].iter_rows(values_only=True))
    header = [str(h).strip() if h is not None else "" for h in rows[1]]

    def first(name: str) -> int:
        try:
            return header.index(name)
        except ValueError as exc:
            raise ValueError(f"column {name!r} not found") from exc

    group_col = first("Interaktionsform")
    d_cols = {r: first(f"D{r}_1") for r in range(1, N_RUNS + 1)}
    f_cols = {k: first(f"{p}_1") for k, p in AOI_PREFIX.items()}
    issues: list[str] = []
    out: list[Participant] = []
    seen: dict[tuple, str] = {}
    counters: dict[str, int] = {}
    for i, row in enumerate(rows[2:], start=3):
        label = row[group_col]
        if not label:
            continue
        group = next((g for g in ("BLB", "BUB", "SPB") if str(label).startswith(g)), None)
        if group is None:
            issues.append(f"row {i}: unknown group {label!r} - skipped")
            continue
        notes = [] if str(label) == group else [f"group label {label!r} counted as {group}"]
        try:
            times = [[float(row[d_cols[r] + s]) for s in range(N_STEPS)] for r in range(1, N_RUNS + 1)]
            frames = []
            for r in range(N_RUNS):
                f = {k: float(row[c + r] or 0) for k, c in f_cols.items()}
                f["back"] = f["total"] - sum(v for k, v in f.items() if k != "total")
                frames.append(f)
        except (TypeError, ValueError):
            issues.append(f"row {i}: incomplete data - skipped")
            continue
        key = tuple(tuple(t) for t in times) + tuple(tuple(sorted(f.items())) for f in frames)
        counters[group] = counters.get(group, 0) + 1
        code = f"{group}_{counters[group]:02d}"
        if key in seen:
            issues.append(f"row {i} ({code}): identical step times and frames as {seen[key]} - duplicate dropped")
            counters[group] -= 1
            continue
        seen[key] = code
        out.append(Participant(code, group, times, frames, notes))
        issues += [f"{code}: {n}" for n in notes]
    return out, issues


def run_points(p: Participant) -> list[RunPoint]:
    pts = []
    for r in range(N_RUNS):
        f = p.frames[r]
        tot = f["total"] or 1.0
        shares = {"text": f["text"], "image": f["image"], "video": f["video"], "away": f["away"],
                  "buttons": f["next"] + f["back"], "progress": f["progress"]}
        pts.append(RunPoint(repetition=r + 1, total_s=sum(p.step_times[r]), n_steps=N_STEPS,
                            shares={k: round(100 * v / tot, 2) for k, v in shares.items()}))
    return pts


def _stats(values: list[float]) -> dict[str, float]:
    return {"mean": round(statistics.fmean(values), 3), "sd": round(statistics.stdev(values), 3) if len(values) > 1 else 0.0,
            "median": round(statistics.median(values), 3)}


def summarize(parts: list[Participant], issues: list[str], source: Path) -> dict[str, Any]:
    groups: dict[str, Any] = {}
    for g in ("BUB", "BLB", "SPB"):
        members = [p for p in parts if p.group == g]
        if not members:
            continue
        pts = [run_points(p) for p in members]
        runs = []
        for r in range(N_RUNS):
            rel = [pp[r].total_s / pp[0].total_s for pp in pts]
            runs.append({
                "run": r + 1, "n": len(members),
                "time_s": _stats([pp[r].total_s for pp in pts]),
                "rel_time_median": round(statistics.median(rel), 3), "rel_time": _stats(rel),
                "share_pct": {k: _stats([pp[r].shares[k] for pp in pts]) for k in ("text", "image", "video", "away", "buttons")},
            })
        final = runs[-1]["rel_time_median"]
        plateau = next(r["run"] for r in runs if r["rel_time_median"] - final <= 0.10)
        groups[g] = {"label": GROUP_LABELS[g], "n": len(members), "plateau_run": plateau, "runs": runs}
    return {
        "source": f"{source.name}, sheet {SHEET} (earlier study, 2023)",
        "task": "FischerTechnik assembly, 26 steps, 7 repetitions",
        "generated": datetime.now().isoformat(timespec="seconds"),
        "definition": ("share_pct = percent of all frames of a repetition (text, image, video, away = looking "
                       "away from the screen, buttons = next + back). rel_time = repetition time / first "
                       "repetition time. plateau_run = first repetition whose median rel_time is at most 0.10 "
                       "(10% of the first repetition) above the final repetition."),
        "data_issues": issues,
        "groups": groups,
    }


def _first(decisions: list[dict], engine: str) -> tuple[Optional[int], str]:
    for d in decisions:
        if d["engine"] == engine and d["adapt_now"]:
            return d["repetition"], d["action"]
    return None, "none"


def replay(parts: list[Participant], rule_cfg: RuleConfig, llm=None, templates=None, max_retries: int = 1) -> list[dict[str, Any]]:
    """Every participant, every repetition: what would each engine have done? (old study: no adaptation)"""
    from gaze_app.nodes.llm_advice import advice_job
    rows = []
    for p in parts:
        pts = run_points(p)
        for k in range(1, N_RUNS + 1):
            feats = {**build_features(pts[:k], rule_cfg.features), **BASE_LEVEL}
            res = decide(feats, rule_cfg)
            rows.append({"participant": p.code, "group": p.group, "repetition": k, "engine": "rules",
                         "adapt_now": res.adapt_now, "action": res.action, "confidence": res.confidence,
                         "reason": res.reason, "valid": True, "latency_s": 0.0})
            if llm is not None:
                out = advice_job(llm, templates, feats, rule_cfg, k, max_retries)
                rec = out["record"]
                r = rec.result
                rows.append({"participant": p.code, "group": p.group, "repetition": k, "engine": "llm",
                             "adapt_now": bool(r and r.adapt_now), "action": r.action if r else "none",
                             "confidence": r.confidence if r else None,
                             "reason": r.reason if r else "; ".join(rec.errors), "valid": rec.valid,
                             "latency_s": rec.latency_s})
                print(f"  {p.code} rep {k}: llm {rows[-1]['action']} ({'valid' if rec.valid else 'INVALID'}, "
                      f"{rec.latency_s}s)", flush=True)
    return rows


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("summarize", "replay"))
    ap.add_argument("xlsx", type=Path)
    ap.add_argument("--llm", choices=("none", "mock", "ollama"), default="none")
    ap.add_argument("--group", choices=("BLB", "BUB", "SPB"))
    ap.add_argument("--max-participants", type=int)
    ap.add_argument("--out", type=Path, help="output file / folder (default: config paths)")
    a = ap.parse_args(argv)
    cfg = load_config()
    parts, issues = read_prior(a.xlsx)
    print(f"{len(parts)} participants read; {len(issues)} note(s):")
    for n in issues:
        print("  -", n)

    if a.command == "summarize":
        out = a.out or cfg.resolve(cfg.paths.reference)
        out.parent.mkdir(parents=True, exist_ok=True)
        data = summarize(parts, issues, a.xlsx)
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
        for g, d in data["groups"].items():
            print(f"{g} ({d['label']}, n={d['n']}): plateau at repetition {d['plateau_run']}; rel. time "
                  + " ".join(f"{r['rel_time_median']:.2f}" for r in d["runs"]))
        print(f"written: {out}")
        return 0

    if a.group:
        parts = [p for p in parts if p.group == a.group]
    if a.max_participants:
        parts = parts[:a.max_participants]
    rule_cfg = load_rule_config(cfg.resolve(cfg.paths.rule_engine))
    llm = templates = None
    if a.llm != "none":
        from gaze_app.engines.factory import make_llm_client
        from gaze_app.memory.prompt_store import PromptTemplates
        llm = make_llm_client(a.llm, cfg)
        templates = PromptTemplates(cfg.resolve(cfg.paths.prompts))
    rows = replay(parts, rule_cfg, llm, templates, cfg.llm.advice_max_retries)
    out = a.out or cfg.resolve(cfg.paths.exports) / f"prior_replay_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    import pandas as pd
    df = pd.DataFrame(rows)
    df.to_csv(out / "replay_decisions.csv", index=False)
    firsts = []
    for p in parts:
        mine = [r for r in rows if r["participant"] == p.code]
        rr, ra = _first(mine, "rules")
        row = {"participant": p.code, "group": p.group, "rules_first_repetition": rr, "rules_action": ra}
        if llm is not None:
            lr, la = _first(mine, "llm")
            row.update({"llm_first_repetition": lr, "llm_action": la})
        firsts.append(row)
    fdf = pd.DataFrame(firsts)
    fdf.to_csv(out / "first_adaptation.csv", index=False)
    print("\nFirst adaptation per participant:")
    print(fdf.to_string(index=False))
    for eng in ("rules", "llm") if llm is not None else ("rules",):
        col = f"{eng}_first_repetition"
        print(f"\n{eng}: first adaptation at repetition (count per group):")
        print(fdf.groupby("group")[col].value_counts(dropna=False).sort_index().to_string())
    if llm is not None:
        both = df.pivot_table(index=["participant", "repetition"], columns="engine", values="action", aggfunc="first")
        agree = (both["rules"] == both["llm"]).mean()
        print(f"\nagreement rules vs. llm (same action, all repetitions): {agree:.0%}")
        print(f"invalid LLM answers: {(~df[df.engine == 'llm'].valid).sum()} of {(df.engine == 'llm').sum()}")
    print(f"\nwritten: {out}")
    return 0
