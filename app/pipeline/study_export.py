"""Study export: every recording combined into one analysis workbook (+ one CSV per sheet).

    README         what every sheet and column means, app version, export time
    Participants   one row per recording (wide, like the earlier study's main table): intake answers,
                   Time_<r>, Rel_<r> (time / first repetition), shares per repetition (text, image,
                   video, away, buttons, instructions without buttons), errors, back presses,
                   step times D<r>_<s>, questionnaire scores and items, first adaptation per source
    Steps          one row per recording x repetition x step (long format for statistics)
    Runs           one row per recording x repetition
    Adaptations    participant requests / applied changes and every shadow advice (rules, LLM)
    Summary        mean / SD / median per decider (study group), condition and repetition (from Runs)
    Data quality   per recording: completeness, valid gaze share, loader problems, duplicates

All values are computed from the raw session logs by the app, so the workbook is reproducible:
re-run the export after excluding or adding recordings. Shares are percent of all gaze samples of
a repetition, weighted by step duration (app.advice.features.run_point_from_summary), so they are
time-based and do not depend on a frame rate.
"""
from __future__ import annotations

import statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import pandas as pd

from app.advice.features import run_point_from_summary
from app.models import ALL_AOIS
from app.pipeline.archive import ArchivedSession, load_session

SHARES = ("text", "image", "video", "away", "buttons", "gamification", "progress")
SHEETS = ("README", "Participants", "Steps", "Runs", "Adaptations", "Summary", "Data quality")


def _instr_no_buttons(sh: Optional[dict[str, float]]) -> Optional[float]:
    """text + image + video as percent of all non-button samples (the earlier study's 'Ohne_BT')."""
    if not sh:
        return None
    rest = 100.0 - (sh.get("buttons") or 0.0)
    return round(100.0 * ((sh.get("text") or 0) + (sh.get("image") or 0) + (sh.get("video") or 0)) / rest, 2) if rest > 0 else None


def _first_adaptation(s: ArchivedSession) -> dict[str, Any]:
    out: dict[str, Any] = {}
    applied = next((d for d in s.decisions if d.decision == "applied"), None)
    out["first_applied_run"] = applied.run if applied else None
    for eng in ("rules", "llm"):
        rec = next((a for a in s.advice if a.engine == eng and a.result and a.result.adapt_now), None)
        out[f"{eng}_first_run"] = rec.run if rec else None
        out[f"{eng}_first_action"] = rec.result.action if rec else None
    return out


def _runs(s: ArchivedSession, pid: str, cond: str) -> list[dict[str, Any]]:
    rows, first = [], None
    auto = {d.run: d for d in s.decisions if d.decision in ("auto_change", "auto_keep")}   # level path
    for summ in s.history.all():
        p = run_point_from_summary(summ)
        first = first or p.total_s or None
        sh = p.shares or {}
        dec = auto.get(summ.run)
        rows.append({
            "participant": pid, "condition": cond, "run": summ.run, "repetition": summ.repetition,
            "version_level": summ.version_level, "merge_level": summ.settings.merge_level,
            "split_steps": "|".join(str(i + 1) for i in summ.settings.split_steps),
            "error_steps": "|".join(str(m.step_index + 1) for m in summ.steps if m.observer_errors),
            "decision": dec.decision if dec else None,
            "decision_action": (dec.detail or {}).get("action") if dec else None,
            "hidden": "|".join(summ.settings.hidden_elements), "n_steps": len(summ.steps),
            "time_s": round(p.total_s, 3), "rel_to_first": round(p.total_s / first, 4) if first else None,
            "expected_s": summ.totals.total_expected_s,
            "mtm_ratio": round(p.total_s / summ.totals.total_expected_s, 3) if summ.totals.total_expected_s else None,
            "errors": summ.totals.total_observer_errors, "back_presses": summ.totals.total_back_presses,
            **{f"share_{k}": sh.get(k) for k in SHARES},
            "share_instructions_no_buttons": _instr_no_buttons(p.shares),
            "transitions_per_step": p.transitions_per_step,
        })
    return rows


def _steps(s: ArchivedSession, pid: str, cond: str) -> list[dict[str, Any]]:
    by_level = {v.version_level: v for v in s.versions}
    rows = []
    for summ in s.history.all():
        version = by_level.get(summ.version_level)
        for m in summ.steps:
            step = version.steps[m.step_index] if version and m.step_index < len(version.steps) else None
            rows.append({
                "participant": pid, "condition": cond, "run": summ.run, "repetition": summ.repetition,
                "version_level": summ.version_level, "step": m.step_index + 1,
                "step_type": step.type if step else None, "part_id": step.part_id if step else None,
                "covers_base_steps": "|".join(str(c + 1) for c in step.covered()) if step else None,
                "duration_s": m.duration_s, "ratio_to_expected": m.duration_vs_expected_ratio,
                "back_presses": m.back_presses, "errors": m.observer_errors, "verified_correct": m.observer_correct,
                **{f"dwell_{a}": m.dwell_pct.get(a) for a in ALL_AOIS},
                "first_aoi": m.first_aoi, "transitions": " > ".join(m.transitions),
                "n_transitions": max(0, len(m.transitions) - 1), "revisits": m.revisit_count,
                "n_valid_samples": m.n_valid_samples,
            })
    return rows


def _adaptations(s: ArchivedSession, pid: str, cond: str) -> list[dict[str, Any]]:
    rows = []
    for d in s.decisions:
        det = d.detail or {}
        auto = d.decision in ("auto_change", "auto_keep")      # applied decision of the rules / llm decider
        rows.append({"participant": pid, "condition": cond, "run": d.run,
                     "source": f"decider_{det.get('decider')}" if auto else "participant",
                     "event": d.decision, "action": det.get("action") if auto else det.get("direction"),
                     "hide": "|".join(det.get("hide") or []),
                     "show": "|".join(det.get("show") or []), "difficulty": det.get("difficulty"),
                     "from_version": d.from_version, "to_version": d.to_version,
                     "confidence": det.get("confidence") if auto else None,
                     "valid": det.get("valid") if auto else None,
                     "reason": det.get("reason") if auto else None, "latency_s": None})
    for a in s.advice:
        r = a.result
        rows.append({"participant": pid, "condition": cond, "run": a.run, "source": f"advice_{a.engine}",
                     "event": "propose" if r and r.adapt_now else "no_change", "action": r.action if r else None,
                     "hide": None, "show": None, "difficulty": None, "from_version": None, "to_version": None,
                     "confidence": r.confidence if r else None, "valid": a.valid,
                     "reason": r.reason if r else "; ".join(a.errors), "latency_s": a.latency_s})
    return rows


def _participant(s: ArchivedSession, pid: str, cond: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    m = s.meta
    row: dict[str, Any] = {"participant": pid, "folder": s.dir.name,
                           "decider": str(m.get("decider", "participant")), "condition": cond,
                           "started": m.get("started_at"), "gaze_source": m.get("gaze_source"),
                           "llm_client": m.get("llm_client"), "gamification_at_start": m.get("gamification_at_start"),
                           "instruction_set": m.get("instruction_set_file"), "n_repetitions": len(runs)}
    for k, v in (m.get("questionnaire") or {}).items():
        row[f"intake_{k}"] = v
    for r in runs:
        n = r["repetition"]
        row[f"Time_{n}"] = r["time_s"]
        row[f"Rel_{n}"] = r["rel_to_first"]
        for k in ("text", "image", "video", "away", "buttons"):
            row[f"Share_{k}_{n}"] = r[f"share_{k}"]
        row[f"Instr_no_buttons_{n}"] = r["share_instructions_no_buttons"]
        row[f"Errors_{n}"] = r["errors"]
        row[f"Back_{n}"] = r["back_presses"]
        row[f"Version_{n}"] = r["version_level"]
    for summ in s.history.all():
        for st in summ.steps:
            row[f"D{summ.repetition}_{st.step_index + 1}"] = st.duration_s
    for rec in s.surveys:
        row[f"{rec.survey_id}_score"] = rec.score
        for k, v in rec.answers.items():
            row[f"{rec.survey_id}.{k}"] = v
    row.update(_first_adaptation(s))
    return row


def _quality(s: ArchivedSession, pid: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    invalid = [st["dwell_invalid"] for st in steps if st.get("dwell_invalid") is not None]
    return {"participant": pid, "folder": s.dir.name, "repetitions": len(s.history),
            "questionnaires": "|".join(r.survey_id for r in s.surveys) or None,
            "complete": bool(len(s.history)) and bool(s.surveys),
            "valid_gaze_pct_mean": round(100 - statistics.fmean(invalid), 2) if invalid else None,
            "valid_gaze_pct_min_step": round(100 - max(invalid), 2) if invalid else None,
            "camera_checks": len(s.verifications), "llm_calls": len(s.llm_calls),
            "invalid_llm_calls": sum(1 for c in s.llm_calls if not c.validation.ok),
            "loader_problems": "; ".join(s.problems) or None, "duplicate_of": None}


def _summary(runs: pd.DataFrame) -> pd.DataFrame:
    if runs.empty:
        return pd.DataFrame()
    cols = ["time_s", "rel_to_first", "errors", "back_presses", *[f"share_{k}" for k in SHARES],
            "share_instructions_no_buttons", "transitions_per_step"]
    rows = []
    for (decider, cond, rep), g in runs.groupby(["decider", "condition", "repetition"]):
        row: dict[str, Any] = {"decider": decider, "condition": cond, "repetition": rep, "n": len(g)}
        for c in cols:
            vals = pd.to_numeric(g[c], errors="coerce").dropna()
            row[f"{c}_mean"] = round(vals.mean(), 3) if len(vals) else None
            row[f"{c}_sd"] = round(vals.std(ddof=1), 3) if len(vals) > 1 else None
            row[f"{c}_median"] = round(vals.median(), 3) if len(vals) else None
        rows.append(row)
    return pd.DataFrame(rows)


README_ROWS = [
    ("Participants", "one row per recording; Time_<r> seconds, Rel_<r> = time / first repetition, Share_<aoi>_<r> = % of "
                     "all gaze samples (away = off screen, buttons = Back/Next/hint), Instr_no_buttons_<r> = text+image+video "
                     "as % of non-button samples, D<r>_<s> = step time, <survey>_score and <survey>.<item> answers, "
                     "first_applied_run / rules_first_run / llm_first_run = first adaptation per source"),
    ("Steps", "one row per recording x repetition x step; dwell_<aoi> = % of the step's samples, transitions = AOI visit "
              "order (repeats collapsed), revisits = returns to an AOI, errors = final verified errors"),
    ("Runs", "one row per recording x repetition, including version, merge level (= ladder level), hidden elements, "
             "MTM ratio; level path: split_steps = steps of the level shown in more detail after errors (repair), "
             "error_steps = steps with a verified error, decision / decision_action = what the decider did after "
             "this repetition (auto_keep, or auto_change with merge / repair / down)"),
    ("Adaptations", "participant requests and applied changes (source participant) and every shadow advice "
                    "(source advice_rules / advice_llm) with action, confidence, validity, reason and latency"),
    ("Summary", "mean / sd / median per decider (study group), condition and repetition, computed from Runs"),
    ("Data quality", "repetitions, questionnaires, valid gaze share, LLM call validity, loader problems, duplicates "
                     "(identical step-time vectors in two recordings)"),
    ("Note", "values are computed from the raw logs (gaze.jsonl, events.jsonl, summaries.json, ...); re-export after "
             "changing the set of recordings. Participant IDs are the study IDs; no names are stored."),
]


def build_study_tables(folders: Iterable[Path]) -> tuple[dict[str, pd.DataFrame], list[str]]:
    parts, steps, runs, adapt, quality, skipped = [], [], [], [], [], []
    for folder in folders:
        try:
            s = load_session(Path(folder))
        except Exception as exc:  # noqa: BLE001 - one broken recording must not stop the export
            skipped.append(f"{Path(folder).name}: {exc}")
            continue
        pid, cond = s.participant_id, str(s.meta.get("condition", "?"))
        decider = str(s.meta.get("decider", "participant"))    # study group (older recordings: participant)
        r = [{"decider": decider, **row} for row in _runs(s, pid, cond)]
        st = [{"decider": decider, **row} for row in _steps(s, pid, cond)]
        runs += r
        steps += st
        adapt += [{"decider": decider, **row} for row in _adaptations(s, pid, cond)]
        parts.append(_participant(s, pid, cond, r))
        quality.append(_quality(s, pid, st))
    # duplicates: two recordings with the same step-time vector (a copied folder or a mix-up)
    sig: dict[tuple, str] = {}
    for p, q in zip(parts, quality):
        key = tuple(v for k, v in sorted(p.items()) if k.startswith("D"))
        if key and key in sig:
            q["duplicate_of"] = sig[key]
        elif key:
            sig[key] = p["folder"]
    ids = pd.Series([p["participant"] for p in parts])
    for q in quality:
        if (ids == q["participant"]).sum() > 1:
            q["loader_problems"] = "; ".join(filter(None, [q["loader_problems"], "participant ID used more than once"]))
    runs_df = pd.DataFrame(runs)
    tables = {
        "README": pd.DataFrame(README_ROWS + [("Exported", datetime.now().isoformat(timespec="seconds"))],
                               columns=["sheet", "content"]),
        "Participants": pd.DataFrame(parts), "Steps": pd.DataFrame(steps), "Runs": runs_df,
        "Adaptations": pd.DataFrame(adapt), "Summary": _summary(runs_df), "Data quality": pd.DataFrame(quality),
    }
    return tables, skipped


def _style(path: Path) -> None:
    """Readable workbook: Arial, bold header, frozen header row, sensible column widths."""
    from openpyxl import load_workbook
    from openpyxl.styles import Font
    wb = load_workbook(path)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                c.font = Font(name="Arial", size=10, bold=c.row == 1)
        ws.freeze_panes = "B2" if ws.title != "README" else "A2"
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col[:50] if c.value is not None), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(80 if ws.title == "README" else 28, max(8, width + 2))
    wb.save(path)


def export_study(folders: Iterable[Path], out_root: Path) -> tuple[Path, int, list[str]]:
    """Write study_<stamp>/study_<stamp>.xlsx and one CSV per sheet. Returns (xlsx, recordings, skipped)."""
    tables, skipped = build_study_tables(folders)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(out_root) / f"study_{stamp}"
    out.mkdir(parents=True, exist_ok=False)
    xlsx = out / f"study_{stamp}.xlsx"
    with pd.ExcelWriter(xlsx, engine="openpyxl") as writer:
        for name in SHEETS:
            tables[name].to_excel(writer, sheet_name=name, index=False)
    _style(xlsx)
    for name in SHEETS[1:]:
        tables[name].to_csv(out / f"{name.lower().replace(' ', '_')}.csv", index=False)
    return xlsx, len(tables["Participants"]), skipped
