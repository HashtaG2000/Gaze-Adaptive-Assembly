"""Shadow advice (rule engine vs. LLM), study export, prior-study replay and the LLM dry run."""
import json

import openpyxl
import pandas as pd
import pytest

from app.advice.features import FeatureConfig, RunPoint, build_features
from app.advice.llm_advice import validate_advice
from app.advice.rules import RuleConfig, allowed_actions, decide, needed_stable_runs
from app.loop.controller import State
from app.pipeline.archive import load_session
from app.pipeline.study_export import SHEETS, export_study
from tests.test_full_loop import ScriptedLLM, assess, finish_survey, make_cfg, notice, play, session  # noqa: F401


def pts(times, shares=None, levels=None, hidden=None, errors=None, expected=None):
    out = []
    for i, t in enumerate(times):
        out.append(RunPoint(repetition=i + 1, total_s=t, n_steps=8,
                            version_level=(levels or [0] * len(times))[i],
                            merge_level=(levels or [0] * len(times))[i],
                            hidden=(hidden or [[]] * len(times))[i],
                            errors=(errors or [0] * len(times))[i],
                            expected_s=expected,
                            shares=(shares[i] if shares else None)))
    return out


def sh(text=10.0, image=40.0, video=20.0, away=25.0, buttons=5.0):
    return {"text": text, "image": image, "video": video, "away": away, "buttons": buttons}


FC = FeatureConfig()


# --- features -------------------------------------------------------------------------------------

def test_features_label_stability_and_low_shares():
    f = build_features(pts([300, 180, 150, 145, 140], [sh(video=25), sh(video=15), sh(video=9), sh(video=8), sh(video=7)]),
                       "gaze", FC)
    assert [h["time_stable"] for h in f["history"]] == [False, False, False, True, True]
    assert f["time_stable_runs"] == 2 and f["low_share_runs"] == {"text": 0, "image": 0, "video": 3}
    assert f["history"][1]["change_vs_previous_pct"] == -40.0 and f["history"][4]["rel_to_first_run"] == 0.467


def test_time_only_strips_every_gaze_value():
    f = build_features(pts([300, 180, 170], [sh(), sh(), sh()]), "time_only", FC)
    dumped = json.dumps(f)
    for key in ("share_pct", "transitions_per_step", "low_share_runs", "low_share_threshold_pct"):
        assert key not in dumped


def test_version_change_resets_stability():
    f = build_features(pts([200, 150, 148, 90, 88], levels=[0, 0, 0, 1, 1]), "gaze", FC)
    assert f["history"][3]["time_stable"] is False          # big jump after the merge is not instability
    assert f["runs_on_current_version"] == 2 and f["time_stable_runs"] == 1


# --- rules ----------------------------------------------------------------------------------------

def test_rules_order_too_early_errors_hide_merge():
    cfg = RuleConfig()
    early = build_features(pts([300, 180]), "gaze", FC)
    assert decide(early, cfg).action == "none" and "too early" in decide(early, cfg).reason
    errs = build_features(pts([300, 180, 150, 148, 147], errors=[0, 0, 0, 0, 1]), "gaze", FC)
    assert "error" in decide(errs, cfg).reason
    low_video = build_features(pts([300, 200, 150], [sh(video=20), sh(video=8), sh(video=6)]), "gaze", FC)
    assert decide(low_video, cfg).action == "hide_video"
    stable = build_features(pts([300, 180, 150, 145, 143]), "time_only", FC)
    res = decide(stable, cfg)
    assert res.adapt_now and res.action == "merge" and res.confidence == 1.0


def test_rules_wait_longer_far_above_mtm_and_never_hide_last_content():
    cfg = RuleConfig()
    f = build_features(pts([300, 180, 150, 145, 143], expected=60.0), "time_only", FC)   # ratio 2.4: no extra
    assert needed_stable_runs(f, cfg) == 2 and decide(f, cfg).action == "merge"
    f = build_features(pts([300, 180, 150, 145, 143], expected=40.0), "time_only", FC)   # ratio 3.6: +1
    assert needed_stable_runs(f, cfg) == 3 and decide(f, cfg).action == "none"
    f = build_features(pts([300, 180, 150, 145, 143, 142], expected=16.0), "time_only", FC)   # ratio 8.9: capped
    assert needed_stable_runs(f, cfg) == 3 and decide(f, cfg).action == "merge"
    only_video = build_features(pts([300, 200, 150], [sh(video=5)] * 3, hidden=[["text", "image"]] * 3), "gaze", FC)
    assert allowed_actions(only_video) == ["none", "merge"]
    assert decide(only_video, cfg).action != "hide_video"


def test_cooldown_after_a_change():
    cfg = RuleConfig()                                       # cooldown_runs = 2
    f = build_features(pts([300, 180, 150, 145, 143, 80], levels=[0, 0, 0, 0, 0, 1]), "time_only", FC)
    assert "cooldown" in decide(f, cfg).reason               # 1st repetition on the new version
    f = build_features(pts([300, 180, 150, 145, 143, 80, 79], levels=[0, 0, 0, 0, 0, 1, 1]), "time_only", FC)
    assert "cooldown" not in decide(f, cfg).reason           # 2nd repetition: cooldown is over


def _summary(steps):
    from app.models import InstructionSettings
    from app.models.metrics import RunSummary, RunTotals, StepMetrics
    metrics = [StepMetrics(step_index=i, duration_s=d, duration_vs_expected_ratio=1.0, dwell_pct=dw,
                           transitions=list(dw)[:2], n_valid_samples=100 if dw else 0)
               for i, (d, dw) in enumerate(steps)]
    return RunSummary(run=1, repetition=1, instruction_set_id="x", version_level=0, settings=InstructionSettings(),
                      steps=metrics, totals=RunTotals(total_duration_s=sum(d for d, _ in steps),
                                                      total_expected_s=0, total_back_presses=0))


def test_no_gaze_samples_means_no_shares_not_zero_percent():
    from app.advice.features import run_point_from_summary
    zero = {a: 0.0 for a in ("text", "image", "video", "off_screen", "invalid")}   # step without any sample
    p = run_point_from_summary(_summary([(10.0, zero), (10.0, zero)]))
    assert p.shares is None and p.transitions_per_step is None
    f = build_features([p, p, p], "gaze", FC)
    assert f["low_share_runs"]["video"] == 0 and decide(f, RuleConfig()).action != "hide_video"
    # a step without samples does not dilute the steps that have them
    seen = {"text": 20.0, "image": 30.0, "video": 40.0, "off_screen": 10.0}
    p = run_point_from_summary(_summary([(10.0, seen), (30.0, zero)]))
    assert p.shares["video"] == 40.0 and p.shares["away"] == 10.0


# --- LLM answer validation ------------------------------------------------------------------------

@pytest.mark.parametrize("raw, ok", [
    ('{"adapt_now": true, "action": "merge", "confidence": 0.8, "reason": "stable"}', True),
    ('```json\n{"adapt_now": false, "action": "none", "confidence": 0.9, "reason": "early"}\n```', True),
    ("not json", False),
    ('{"adapt_now": true, "action": "merge", "confidence": "high", "reason": "x"}', False),     # strict types
    ('{"adapt_now": true, "action": "hide_text", "confidence": 0.8, "reason": "x"}', False),    # text hidden
    ('{"adapt_now": false, "action": "merge", "confidence": 0.8, "reason": "x"}', False),       # inconsistent
    ('{"adapt_now": true, "action": "merge", "confidence": 0.8, "reason": "x", "extra": 1}', False),
])
def test_validate_advice(raw, ok):
    f = build_features(pts([300, 180, 150], hidden=[["text"]] * 3), "gaze", FC)
    res, outcome = validate_advice(raw, f)
    assert outcome.ok is ok and (res is not None) is ok


# --- controller: advice after every repetition, logged, flow unchanged ----------------------------

def test_shadow_advice_is_logged_after_every_repetition(session, tmp_path):
    from app.llm.mock_client import MockLLMClient
    cfg = make_cfg(tmp_path)
    cfg.advice.llm = True
    ctl, win, src = session(MockLLMClient(), cfg=cfg)
    for _ in range(3):
        play(ctl, win, src)
        assess(win, "keep")
    play(ctl, win, src)
    from tests.test_full_loop import wait_until
    wait_until(lambda: len([a for a in ctl.advice if a.engine == "llm"]) == 4)
    assert ctl.state == State.SAVED and ctl.current_set.version_level == 0      # advice never changes the flow
    engines = [(a.run, a.engine) for a in ctl.advice]
    assert sorted(engines) == sorted([(r, e) for r in (1, 2, 3, 4) for e in ("rules", "llm")])
    assert all(a.valid for a in ctl.advice) and all(a.result.action == "none" for a in ctl.advice if a.run < 3)
    assert [c.call for c in ctl.llm_calls].count("advice") == 4
    lines = (ctl.logger.dir / "advice.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 8 and json.loads(lines[0])["features"]["repetition"] == 1
    ctl.force_end()
    ctl.wait_for_tasks(5000)
    archived = load_session(ctl.logger.dir)
    assert len(archived.advice) == 8


def test_time_only_advice_sees_no_gaze(session, tmp_path):
    cfg = make_cfg(tmp_path)
    ctl, win, src = session(ScriptedLLM([]), condition="time_only", cfg=cfg)
    play(ctl, win, src)
    assert ctl.advice and "share_pct" not in json.dumps(ctl.advice[0].features)


# --- study export ---------------------------------------------------------------------------------

def test_study_export_workbook(session, tmp_path):
    ctl, win, src = session(ScriptedLLM([]), pid="STUDY01")
    play(ctl, win, src)
    assess(win, "keep")
    play(ctl, win, src)
    ctl.end_session()
    finish_survey(win)
    assert ctl.state == State.ENDED
    xlsx, n, skipped = export_study([ctl.logger.dir], tmp_path / "exports")
    assert n == 1 and not skipped and xlsx.exists()
    assert openpyxl.load_workbook(xlsx).sheetnames == list(SHEETS)
    p = pd.read_excel(xlsx, sheet_name="Participants")
    row = p.iloc[0]
    for col in ("Time_1", "Time_2", "Rel_2", "Share_text_1", "Instr_no_buttons_1", "D1_1", "D2_8",
                "sus_score", "nasa_tlx_score", "usage.usage_text_r1", "rules_first_run"):
        assert col in p.columns, col
    assert row["participant"] == "STUDY01" and row["sus_score"] == 50.0 and row["nasa_tlx_score"] == 4.0
    assert row["Rel_1"] == 1.0 if row["Time_1"] > 0 else pd.isna(row["Rel_1"])   # scripted runs take ~0 s
    steps = pd.read_excel(xlsx, sheet_name="Steps")
    assert len(steps) == 2 * 8 and {"dwell_text", "transitions", "step_type"} <= set(steps.columns)
    summary = pd.read_excel(xlsx, sheet_name="Summary")
    assert list(summary["repetition"]) == [1, 2] and (summary["n"] == 1).all()
    adapt = pd.read_excel(xlsx, sheet_name="Adaptations")
    assert set(adapt["source"]) == {"participant", "advice_rules"}
    for name in ("participants", "steps", "runs", "adaptations", "summary", "data_quality"):
        assert (xlsx.parent / f"{name}.csv").exists()


def test_study_export_flags_duplicates(session, tmp_path):
    import shutil
    ctl, win, src = session(ScriptedLLM([]), pid="DUP0001")
    play(ctl, win, src)
    ctl.force_end()
    copy = ctl.logger.dir.parent / "DUP0002_20260101_120000"
    shutil.copytree(ctl.logger.dir, copy)
    xlsx, n, _ = export_study([ctl.logger.dir, copy], tmp_path / "exports")
    q = pd.read_excel(xlsx, sheet_name="Data quality")
    assert n == 2 and q["duplicate_of"].notna().sum() == 1
    assert q["loader_problems"].fillna("").str.contains("more than once").all()      # same ID in both


# --- prior study: read, summarize, replay (synthetic workbook, never the real data) ---------------

def _prior_xlsx(path, rows):
    from tools.prior_study import AOI_PREFIX, N_RUNS, N_STEPS
    header = ["Datum", "Zeit", "Interaktionsform", "Initialen"]
    for r in range(1, N_RUNS + 1):
        header += [f"D{r}_{s}" for s in range(1, N_STEPS + 1)]
    for prefix in AOI_PREFIX.values():
        header += [f"{prefix}_{r}" for r in range(1, N_RUNS + 1)]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Gesamt_Kurz"
    ws.append(["Tabelle 1"])
    ws.append(header)
    for group, scale, video in rows:
        vals = [None, None, group, "XX"]
        for r in range(N_RUNS):
            vals += [round(scale * (1.0 / (r + 1) ** 0.5), 3)] * N_STEPS
        frames = {"text": [100] * N_RUNS, "image": [400] * N_RUNS, "video": video, "away": [300] * N_RUNS,
                  "progress": [10] * N_RUNS, "next": [50] * N_RUNS}
        frames["total"] = [sum(frames[k][r] for k in frames) + 5 for r in range(N_RUNS)]   # 5 back frames
        for k in AOI_PREFIX:
            vals += frames[k]
        ws.append(vals)
    wb.save(path)


def test_prior_study_read_summarize_replay(tmp_path):
    from tools.prior_study import read_prior, replay, summarize
    falling = [300, 200, 80, 60, 50, 40, 40]
    path = tmp_path / "prior.xlsx"
    _prior_xlsx(path, [("BUB", 10.0, falling), ("BUB", 10.0, falling), ("BLB/???", 8.0, [100] * 7),
                       ("SPB", 12.0, falling)])
    parts, issues = read_prior(path)
    assert [p.code for p in parts] == ["BUB_01", "BLB_01", "SPB_01"]                  # duplicate dropped
    assert any("duplicate" in i for i in issues) and any("counted as BLB" in i for i in issues)
    assert parts[0].frames[0]["back"] == 5
    data = summarize(parts, issues, path)
    assert set(data["groups"]) == {"BUB", "BLB", "SPB"} and data["groups"]["BUB"]["runs"][0]["rel_time_median"] == 1.0
    assert "XX" not in json.dumps(data)                                                 # no initials
    rows = replay(parts, "gaze", RuleConfig())
    assert len(rows) == 3 * 7 and all(r["engine"] == "rules" for r in rows)
    first_bub = next(r for r in rows if r["participant"] == "BUB_01" and r["adapt_now"])
    assert first_bub["action"] == "hide_video" and first_bub["repetition"] >= 3


# --- dry run --------------------------------------------------------------------------------------

def test_llm_dryrun_on_a_recording(session, tmp_path, monkeypatch):
    from tools import llm_dryrun
    ctl, win, src = session(ScriptedLLM([1]))
    play(ctl, win, src)
    assess(win, "compress")
    notice(ctl, win)
    play(ctl, win, src)
    ctl.force_end()
    report = llm_dryrun.dry_run(ctl.logger.dir, "mock", "both")
    assert [r["repetition"] for r in report["runs"]] == [1, 2]
    assert all(r["advice"]["valid"] for r in report["runs"]) and "analysis" in report["runs"][0]
    assert report["summary"]["advice_valid"] == 2 and report["summary"]["agreement_with_rules"] == 2
