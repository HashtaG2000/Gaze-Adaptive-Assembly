"""Shadow advice (rule engine vs. LLM), study export, prior-study replay and the LLM dry run."""
import json

import openpyxl
import pandas as pd
import pytest

from gaze_app.memory.archive import load_session
from gaze_app.memory.config_store import load_config
from gaze_app.memory.prompt_store import PromptTemplates
from gaze_app.memory.rule_store import load_rule_config
from gaze_app.memory.study_export import SHEETS, export_study
from gaze_app.nodes.features import FeatureConfig, RunPoint, build_features, run_point_from_summary
from gaze_app.nodes.llm_advice import build_advice_prompt, validate_advice
from gaze_app.nodes.rules import RuleConfig, decide, needed_stable_runs
from gaze_app.workflows.session import State
from tests.test_full_loop import (  # noqa: F401
    ScriptedLLM, finish_survey, llm_answer, make_cfg, next_run, play, session, wait_until,
)


LADDER = {"level": 0, "ladder_max_level": 2, "split_steps": [], "repair_candidates": [], "recent_runs_steps": [],
          "error_runs_on_current_version": 0}


def pts(times, shares=None, levels=None, errors=None, expected=None):
    n = len(times)
    return [RunPoint(repetition=i + 1, total_s=s, n_steps=8, version_level=(levels or [0] * n)[i],
                     merge_level=(levels or [0] * n)[i], errors=(errors or [0] * n)[i], expected_s=expected,
                     shares=(shares[i] if shares else None)) for i, s in enumerate(times)]


def sh(text=10.0, image=40.0, video=20.0, away=25.0, buttons=5.0, invalid=0.0):
    return {"text": text, "image": image, "video": video, "away": away, "buttons": buttons, "invalid": invalid}


def feats(points, **ladder):
    f = {**build_features(points, FeatureConfig()), **LADDER, "level": points[-1].merge_level}
    bad = points[-1].errors > 0
    f["error_situation"] = "errors_on_most_detailed_level" if bad else "no_errors_last_run"
    f["recent_runs_steps"] = [{"error_steps": [1] if bad else []}]
    f["error_runs_on_current_version"] = int(bad)
    return {**f, **ladder}


TIMES = [300, 180, 150, 145, 143]                            # stable at repetition 5
CFG = RuleConfig()


# --- features -------------------------------------------------------------------------------------

def test_time_is_labelled_and_only_compared_within_one_version():
    f = build_features(pts([300, 180, 178, 220, 90, 88], levels=[0, 0, 0, 0, 1, 1]), FeatureConfig())
    assert [h["time_check"] for h in f["history"]] == [
        "not_available", "improving", "stable", "slower", "not_available", "stable"]
    assert f["time_check"] == "stable" and f["time_stable_runs"] == 1 and f["runs_on_current_version"] == 2
    assert f["history"][1]["change_vs_previous_pct"] == -40.0 and f["history"][1]["rel_to_first_run"] == 0.6


def test_gaze_is_not_compared_across_versions_or_with_a_lost_tracker():
    shares = [sh(image=50.0), sh(image=20.0), sh(image=20.0, invalid=95.0), sh(image=20.0)]
    f = build_features(pts([100, 60, 60, 60], shares, levels=[0, 1, 1, 1]), FeatureConfig())
    assert [h["gaze_check"] for h in f["history"]] == ["not_available"] * 4
    assert "share_pct" not in f["history"][2] and "share_pct" in f["history"][3]


def test_zero_second_runs_do_not_crash():
    f = build_features(pts([0, 0, 0]), FeatureConfig())
    assert f["time_check"] == "not_available" and f["history"][2]["rel_to_first_run"] is None


# --- rules ----------------------------------------------------------------------------------------

def test_rules_wait_for_a_stable_time_and_no_errors():
    assert decide(feats(pts([300, 180])), CFG).action == "none"
    assert decide(feats(pts(TIMES, errors=[0, 0, 0, 0, 1])), CFG).action == "none"
    res = decide(feats(pts(TIMES)), CFG)
    assert res.adapt_now and res.action == "merge" and res.confidence == 1.0
    assert "most compact" in decide(feats(pts(TIMES), level=2), CFG).reason


def test_rules_wait_longer_far_above_mtm():
    f = feats(pts(TIMES, expected=60.0))                              # ratio 2.4: no extra
    assert needed_stable_runs(f, CFG) == 2 and decide(f, CFG).action == "merge"
    f = feats(pts(TIMES, expected=40.0))                              # ratio 3.6: +1
    assert needed_stable_runs(f, CFG) == 3 and decide(f, CFG).action == "none"
    f = feats(pts([*TIMES, 142], expected=16.0))                      # ratio 8.9: capped
    assert needed_stable_runs(f, CFG) == 3 and decide(f, CFG).action == "merge"


@pytest.mark.parametrize("image, invalid, action, words", [
    ([50, 45, 40, 38, 37], 0, "merge", "settled"),            # levelled off
    ([50, 50, 50, 50, 30], 0, "none", "still changing"),      # still dropping: still learning
    ([50, 40, 30, 30, 50], 0, "none", "still changing"),      # looks at the instructions again
    ([50, 50, 50, 50, 30], 90, "merge", "no usable gaze"),    # tracker lost: time + errors decide
    (None, 0, "merge", "no usable gaze"),                     # no gaze at all
])
def test_rules_use_gaze_to_move_up(image, invalid, action, words):
    shares = image and [sh(image=float(v), invalid=float(invalid)) for v in image]
    res = decide(feats(pts(TIMES, shares)), CFG)
    assert res.action == action and words in res.reason


def _summary(steps):
    from gaze_app.entities import InstructionSettings
    from gaze_app.entities.metrics import RunSummary, RunTotals, StepMetrics
    metrics = [StepMetrics(step_index=i, duration_s=d, duration_vs_expected_ratio=1.0, dwell_pct=dw,
                           transitions=list(dw)[:2], n_valid_samples=100 if dw else 0)
               for i, (d, dw) in enumerate(steps)]
    return RunSummary(run=1, repetition=1, instruction_set_id="x", version_level=0, settings=InstructionSettings(),
                      steps=metrics, totals=RunTotals(total_duration_s=sum(d for d, _ in steps),
                                                      total_expected_s=0, total_back_presses=0))


def test_no_gaze_samples_means_no_shares_not_zero_percent():
    zero = {a: 0.0 for a in ("text", "image", "video", "off_screen", "invalid")}   # step without any sample
    p = run_point_from_summary(_summary([(10.0, zero), (10.0, zero)]))
    assert p.shares is None and p.transitions_per_step is None
    # a step without samples does not dilute the steps that have them
    seen = {"text": 20.0, "image": 30.0, "video": 40.0, "off_screen": 10.0}
    p = run_point_from_summary(_summary([(10.0, seen), (30.0, zero)]))
    assert p.shares["video"] == 40.0 and p.shares["away"] == 10.0


def test_rule_file_matches_the_code_defaults():
    cfg = load_config()
    loaded = load_rule_config(cfg.resolve(cfg.paths.rule_engine))
    assert loaded.model_dump(exclude={"note"}) == RuleConfig().model_dump(exclude={"note"})


# --- LLM prompt and answer --------------------------------------------------------------------------

def test_both_engines_get_the_same_data():
    cfg = load_config()
    f = feats(pts(TIMES, [sh()] * 5))
    prompt, schema, payload = build_advice_prompt(PromptTemplates(cfg.resolve(cfg.paths.prompts)), f, CFG)
    assert payload == {"features": f, "allowed_actions": ["none", "merge"]}
    assert json.dumps(f, ensure_ascii=False, indent=1) in prompt and "$" not in prompt.replace("$defs", "")
    # the model writes the facts and the reason before the action
    assert list(schema["properties"]) == ["time_check", "gaze_check", "errors_last_run", "reason", "action", "confidence"]


@pytest.mark.parametrize("action, over, ok", [
    ("merge", {}, True),
    ("none", {}, True),
    ("repair", {}, False),                                   # not offered without errors
    ("hide_text", {}, False),                                # no such action
    ("merge", {"time_check": "improving"}, False),           # contradicts the data
    ("merge", {"gaze_check": "settled"}, False),
    ("none", {"errors_last_run": 3}, False),
    ("merge", {"confidence": "high"}, False),                # strict types
    ("merge", {"extra": 1}, False),
    ("merge", {"reason": ""}, False),
])
def test_validate_advice(action, over, ok):
    f = feats(pts(TIMES))
    res, outcome = validate_advice(llm_answer(f, action, **over), f, CFG)
    assert outcome.ok is ok and (res is not None) is ok
    if ok:
        assert res.adapt_now is (action != "none")


@pytest.mark.parametrize("raw", [None, "", "not json", "[]", "{}", '{"action": "merge"'])
def test_garbage_is_refused(raw):
    res, outcome = validate_advice(raw, feats(pts(TIMES)), CFG)
    assert res is None and not outcome.ok and outcome.errors


def test_code_fence_is_accepted():
    f = feats(pts(TIMES))
    assert validate_advice(f"```json\n{llm_answer(f, 'none')}\n```", f, CFG)[1].ok


# --- controller: both engines answer after every repetition -----------------------------------------

def test_both_answers_are_logged_after_every_repetition(session, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.advice.llm = True
    ctl, win, src = session(ScriptedLLM(), cfg=cfg)
    for _ in range(3):
        play(ctl, win, src)
        next_run(ctl, win)
    wait_until(lambda: len([a for a in ctl.advice if a.engine == "llm"]) == 3)
    assert sorted((a.run, a.engine) for a in ctl.advice) == sorted((r, e) for r in (1, 2, 3) for e in ("rules", "llm"))
    lines = (ctl.logger.dir / "advice.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6 and json.loads(lines[0])["features"]["repetition"] == 1
    ctl.force_end()
    ctl.wait_for_tasks(5000)
    assert len(load_session(ctl.logger.dir).advice) == 6


# --- study export ---------------------------------------------------------------------------------

def test_study_export_workbook(session, tmp_path):
    ctl, win, src = session(ScriptedLLM([]), pid="STUDY01")
    play(ctl, win, src)
    next_run(ctl, win)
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
                "sus_score", "nasa_tlx_score", "rules_first_run"):
        assert col in p.columns, col
    assert row["participant"] == "STUDY01" and row["sus_score"] == 50.0 and row["nasa_tlx_score"] == 4.0
    assert row["Rel_1"] == 1.0 if row["Time_1"] > 0 else pd.isna(row["Rel_1"])   # scripted runs take ~0 s
    steps = pd.read_excel(xlsx, sheet_name="Steps")
    assert len(steps) == 2 * 8 and {"dwell_text", "transitions", "step_type"} <= set(steps.columns)
    summary = pd.read_excel(xlsx, sheet_name="Summary")
    assert list(summary["repetition"]) == [1, 2] and (summary["n"] == 1).all()
    adapt = pd.read_excel(xlsx, sheet_name="Adaptations")
    assert set(adapt["source"]) == {"decider_rules", "advice_rules"}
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
    from gaze_app.evals.prior_study import AOI_PREFIX, N_RUNS, N_STEPS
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
    from gaze_app.evals.prior_study import read_prior, replay, summarize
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
    rows = replay(parts, RuleConfig())
    assert len(rows) == 3 * 7 and all(r["engine"] == "rules" for r in rows)
    first_bub = next(r for r in rows if r["participant"] == "BUB_01" and r["adapt_now"])
    assert first_bub["action"] == "merge" and first_bub["repetition"] >= 3


# --- dry run --------------------------------------------------------------------------------------

def test_llm_dryrun_on_a_recording(session, tmp_path):
    from gaze_app.evals import llm_dryrun
    ctl, win, src = session(ScriptedLLM())
    play(ctl, win, src)
    next_run(ctl, win)
    play(ctl, win, src)
    ctl.force_end()
    report = llm_dryrun.dry_run(ctl.logger.dir, "mock")
    assert [r["repetition"] for r in report["runs"]] == [1, 2]
    assert report["valid"] == report["agreement_with_rules"] == 2
