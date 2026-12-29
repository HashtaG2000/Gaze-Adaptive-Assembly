"""Error repair on the level ladder (decider rules / llm).

Errors in two repetitions in a row on a level -> only the steps with errors are shown one level more
detailed (repair); errors again in that repaired version -> the whole level one step down; two
error-free repetitions in the repaired version -> back to the full level. The steps are whatever
steps the participant got wrong (the scenario tests draw them at random), never fixed numbers.
"""
import random
from pathlib import Path

import pandas as pd
import pytest

from gaze_app.bootstrap import make_controller
from gaze_app.entities import InstructionSet, RunSummary
from gaze_app.entities.ladder import LadderFile
from gaze_app.entities.metrics import RunTotals, StepMetrics
from gaze_app.entities.session import SetupChoice
from gaze_app.memory.archive import participant_exists
from gaze_app.memory.ladder_store import load_premade
from gaze_app.memory.study_export import export_study
from gaze_app.nodes.features import FeatureConfig, RunPoint, build_features
from gaze_app.nodes.ladder import children, ladder_errors, level_version, split_candidates
from gaze_app.nodes.levels import RepairConfig, ladder_features
from gaze_app.nodes.rules import RuleConfig, allowed_actions, decide
from gaze_app.ui.participant_window import ParticipantWindow
from gaze_app.workflows.session import State
from tests.test_full_loop import ScriptedLLM, ScriptedSource, finish_survey, make_cfg, notice, wait_until

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
TASK_PATH = FIX / "duplo_task_a.json"
TASK = InstructionSet.model_validate_json(TASK_PATH.read_text(encoding="utf-8"))
LADDER = load_premade(TASK, FIX / "ladders")


# --- ladder --------------------------------------------------------------------------------------

def test_premade_ladder_levels_nest():
    assert [v.n_steps for v in LADDER] == [24, 12, 3]
    assert [v.settings.merge_level for v in LADDER] == [0, 1, 2] and not ladder_errors(LADDER)
    assert [s.text for s in children(LADDER, 1, 0)] == ["Take 1 red 2x2 brick from the lit box.",
                                                        "Place the brick on rows 3-4 and columns 3-4."]
    assert len(children(LADDER, 2, 0)) == 6          # layer 1 of task A = bricks 1-6 (layer photo)


@pytest.mark.parametrize("sid", ["duplo_task_a", "duplo_task_b"])
def test_study_ladders_in_data_are_valid(sid):
    base_path = ROOT / "data/instruction_sets" / f"{sid}.json"
    if not base_path.exists():
        pytest.skip("study set not present")
    base = InstructionSet.model_validate_json(base_path.read_text(encoding="utf-8"))
    levels = load_premade(base, ROOT / "data/ladders")
    assert [v.n_steps for v in levels] == [24, 12, 3]
    media = ROOT / "data/media"
    if not (media / "study").is_dir():      # supervisor media are not in the public repo (.gitignore)
        return
    for v in levels:
        for s in v.steps:
            assert all((media / m.path).is_file() for m in s.media), s.text
            assert s.reference_image is None or (media / s.reference_image).is_file()


def test_broken_ladder_file_is_refused(tmp_path):
    lf = LadderFile.model_validate_json((FIX / "ladders/duplo_task_a.json").read_text(encoding="utf-8"))
    bad = lf.levels[0].model_copy(deep=True)
    bad.steps[0].covers = [0, 1, 2]                   # overlaps the next step
    (tmp_path / "duplo_task_a.json").write_text(lf.model_copy(update={"levels": [bad]}).model_dump_json(),
                                                encoding="utf-8")
    with pytest.raises(ValueError):
        load_premade(TASK, tmp_path)


def test_repaired_version_splits_only_the_given_steps():
    v = level_version(LADDER, 1, [2, 6], version_level=7)
    assert v.n_steps == 14 and v.settings.split_steps == [2, 6] and v.settings.merge_level == 1
    assert [s.index for s in v.steps] == list(range(14))
    assert [s.type for s in v.steps[2:4]] == ["pick", "place"]                 # level-1 step 3 -> its 2 steps
    assert v.steps[2].covered() == [4] and v.steps[3].covered() == [5]
    assert v.steps[4].type == "pick_place" and v.steps[4].covered() == [6, 7]
    assert [b for s in v.steps for b in s.covered()] == list(range(24))      # still every base step once
    layer = level_version(LADDER, 2, [1], version_level=8)                     # layer 2 -> its level-1 steps
    assert [s.type for s in layer.steps] == ["group", "pick_place", "pick_place", "pick_place", "group"]


def test_split_candidates_follow_the_errors():
    assert split_candidates(LADDER, 1, {5, 14}) == [2, 7]      # base steps 6 and 15 -> level-1 steps 3 and 8
    assert split_candidates(LADDER, 2, {0}) == [0]
    assert split_candidates(LADDER, 0, {0}) == []              # nothing below level 0


# --- features + rules ----------------------------------------------------------------------------

def _summary(rep, version, errors=(), n=12, level=1, split=()):
    steps = [StepMetrics(step_index=i, covers=list(version.steps[i].covered()), duration_s=5.0,
                         duration_vs_expected_ratio=0.5, observer_errors=int(i in errors))
             for i in range(version.n_steps)]
    return RunSummary(run=rep, repetition=rep, instruction_set_id=version.id, version_level=version.version_level,
                      settings=version.settings, steps=steps,
                      totals=RunTotals(total_duration_s=5.0 * len(steps), total_expected_s=100.0,
                                       total_back_presses=0, total_observer_errors=len(errors)))


def _features(history, current, level):
    points = [RunPoint(repetition=s.repetition, total_s=s.totals.total_duration_s, n_steps=len(s.steps),
                       version_level=s.version_level, merge_level=s.settings.merge_level,
                       expected_s=s.totals.total_expected_s, errors=s.totals.total_observer_errors)
              for s in history]
    f = build_features(points, FeatureConfig())
    f.update(ladder_features(history, current, level, LADDER, RepairConfig()))
    return f


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_rules_scenario_chance_repair_down(seed):
    rnd = random.Random(seed)
    first, second = rnd.sample(range(12), 2), rnd.sample(range(12), 2)
    lv1 = LADDER[1]
    hist = [_summary(1, LADDER[0], n=24, level=0), _summary(2, lv1), _summary(3, lv1, first)]
    res = decide(_features(hist, lv1, 1), RuleConfig())
    assert res.action == "none" and "one more chance" in res.reason          # first time: another chance
    hist.append(_summary(4, lv1, second))
    f = _features(hist, lv1, 1)
    res = decide(f, RuleConfig())
    assert res.action == "repair"
    assert f["repair_candidates"] == sorted({i + 1 for i in first + second})  # both attempts' errors
    repaired = level_version(LADDER, 1, [i - 1 for i in f["repair_candidates"]], version_level=3)
    hist.append(_summary(5, repaired, [rnd.randrange(repaired.n_steps)]))
    res = decide(_features(hist, repaired, 1), RuleConfig())
    assert res.action == "down"                                                # errors again -> level down


def test_rules_undo_a_repair_after_two_clean_repetitions():
    lv1 = LADDER[1]
    repaired = level_version(LADDER, 1, [4], version_level=3)
    hist = [_summary(1, lv1, [4]), _summary(2, lv1, [4]), _summary(3, repaired)]
    assert decide(_features(hist, repaired, 1), RuleConfig()).action == "none"      # 1 of 2 clean
    hist.append(_summary(4, repaired))
    assert decide(_features(hist, repaired, 1), RuleConfig()).action == "merge"     # back to full level 1


def test_after_a_down_both_deciders_wait_for_four_clean_repetitions():
    lv0, lv1 = LADDER[0], LADDER[1]
    hist = [_summary(1, lv0), _summary(2, lv1, [4]), _summary(3, lv0)]
    for rep in range(4, 7):
        f = _features(hist, lv0, 0)
        assert f["clean_runs_since_down"] == rep - 3 and allowed_actions(f, RuleConfig()) == ["none"]
        assert "after a level down" in decide(f, RuleConfig()).reason
        hist.append(_summary(rep, lv0))
    f = _features(hist, lv0, 0)
    assert "clean_runs_since_down" not in f                             # the wait is over
    assert allowed_actions(f, RuleConfig()) == ["none", "merge"] and decide(f, RuleConfig()).action == "merge"
    hist.append(_summary(7, lv0, [2]))                                  # an error starts the count again
    hist.append(_summary(8, lv0))
    assert _features(hist, lv0, 0)["clean_runs_since_down"] == 1
    up = _features([_summary(1, lv0), _summary(2, lv1)], lv1, 1)       # reached by moving up: no extra wait
    assert "clean_runs_since_down" not in up


def test_undo_numbers_are_only_given_in_a_repaired_version():
    lv1, repaired = LADDER[1], level_version(LADDER, 1, [4], version_level=3)
    assert not any(k.startswith("clean_runs") for k in _features([_summary(1, lv1)], lv1, 1))
    assert _features([_summary(1, repaired)], repaired, 1)["clean_runs_on_current_version"] == 1


def test_errors_at_level_0_never_repair():
    hist = [_summary(1, LADDER[0], [3]), _summary(2, LADDER[0], [7]), _summary(3, LADDER[0], [9])]
    f = _features(hist, LADDER[0], 0)
    assert f["repair_candidates"] == [] and decide(f, RuleConfig()).action == "none"
    assert allowed_actions(f, RuleConfig()) == ["none"]


def test_errors_on_an_earlier_level_do_not_count():
    """Only repetitions on the current version count: errors before moving up are not a 'second chance'."""
    hist = [_summary(1, LADDER[0], [3], n=24, level=0), _summary(2, LADDER[1], [5])]
    f = _features(hist, LADDER[1], 1)
    assert f["error_runs_on_current_version"] == 1 and f["repair_candidates"] == [6]
    assert decide(f, RuleConfig()).action == "none"


# --- full session (real controller, rule decider) -------------------------------------------------

def play_errors(ctl, win, src, error_steps=()):
    """One repetition; the observer marks the given steps (0-based) as errors."""
    for i in range(ctl.current_set.n_steps):
        for k in range(4):
            src.push(i + k)
        if i in error_steps:
            assert ctl.observe("error") is not None
        win.player.go_next()
    assert ctl.state == State.SAVED
    win.saved.btn.click()


@pytest.fixture
def task_session(qapp, tmp_path, monkeypatch):
    made = []

    def make(decider="rules", llm=None, first_merge=True):
        cfg = make_cfg(tmp_path)
        cfg.paths.ladders = FIX / "ladders"
        # repetition 1 moves up at once (rules: scripted, LLM: safety limit lowered), then everything is real
        monkeypatch.setattr("gaze_app.bootstrap.load_rule_config",
                            lambda _p: RuleConfig(min_runs_before_up=1 if decider == "llm" else 2))
        if decider == "rules" and first_merge:
            from gaze_app.nodes import llm_advice
            real, calls = llm_advice.decide, []

            def scripted(f, c):
                calls.append(1)
                if len(calls) == 1:
                    from gaze_app.entities.advice import AdviceResult
                    return AdviceResult(adapt_now=True, action="merge", confidence=1.0, reason="scripted: up")
                return real(f, c)
            monkeypatch.setattr("gaze_app.nodes.llm_advice.decide", scripted)
        win = ParticipantWindow(cfg, (TASK_PATH, TASK), lambda p: participant_exists(tmp_path, p))
        win.resize(1920, 1080)
        win.show()
        from gaze_app.engines.mock_engine import MockLLMClient
        client = llm or MockLLMClient()
        ctl = make_controller(cfg, win, lambda name: client)
        src = ScriptedSource()
        src.start()
        made.append((ctl, win))
        ctl.start_session(SetupChoice("REP0001", TASK_PATH, TASK, "gaze", "mouse", "mock", decider=decider), src)
        return ctl, win, src

    yield make
    for ctl, win in made:
        ctl.force_end()
        ctl.wait_for_tasks(5000)
        win.close()


@pytest.mark.parametrize("seed", [11, 12])
def test_session_repair_then_down(task_session, tmp_path, seed):
    rnd = random.Random(seed)
    ctl, win, src = task_session()
    assert ctl.ladder_source == "premade" and [v.n_steps for v in ctl.ladder] == [24, 12, 3]
    play_errors(ctl, win, src)                                   # rep 1, level 0 -> up
    notice(ctl, win)
    assert ctl.level_index == 1 and ctl.current_set.n_steps == 12
    first = rnd.sample(range(12), 2)
    play_errors(ctl, win, src, first)                            # rep 2: errors -> one more chance
    wait_until(lambda: ctl.state == State.PLAYING)
    assert ctl.decisions[-1].decision == "auto_keep" and ctl.current_set.n_steps == 12
    second = rnd.sample(range(12), 2)
    play_errors(ctl, win, src, second)                           # rep 3: errors again -> repair
    notice(ctl, win)
    split = sorted(set(first + second))
    assert ctl.current_set.settings.split_steps == split and ctl.level_index == 1
    assert ctl.current_set.n_steps == 12 + len(split)
    assert "tricky" in win.change_notice.message.text()
    detail = ctl.decisions[-1].detail
    assert detail["action"] == "repair" and detail["split_steps"] == [i + 1 for i in split]
    shown = [s.type for s in ctl.current_set.steps]
    assert shown.count("pick") == len(split) and shown.count("pick_place") == 12 - len(split)
    play_errors(ctl, win, src, [rnd.randrange(ctl.current_set.n_steps)])   # rep 4: errors in the repair -> down
    notice(ctl, win)
    assert ctl.level_index == 0 and ctl.current_set.n_steps == 24 and not ctl.current_set.settings.split_steps
    assert ctl.decisions[-1].detail["action"] == "down"
    assert [d.detail["action"] for d in ctl.decisions] == ["merge", "none", "repair", "down"]

    ctl.end_session()
    finish_survey(win)
    xlsx, n, _ = export_study([ctl.logger.dir], tmp_path / "exports")
    runs = pd.read_excel(xlsx, sheet_name="Runs")
    assert list(runs["decision_action"]) == ["merge", "none", "repair", "down"]
    assert str(runs.iloc[3]["split_steps"]) == "|".join(str(i + 1) for i in split)
    assert list(runs["n_steps"]) == [24, 12, 12, 12 + len(split)]
    versions = sorted(p.name for p in (ctl.logger.dir / "versions").iterdir())
    assert len(versions) == 3                                    # level 0, level 1, repaired level 1


def test_session_repair_undone_after_clean_repetitions(task_session):
    ctl, win, src = task_session()
    play_errors(ctl, win, src)
    notice(ctl, win)
    play_errors(ctl, win, src, [5])
    wait_until(lambda: ctl.state == State.PLAYING)
    play_errors(ctl, win, src, [5])                              # same step twice -> repair of step 6
    notice(ctl, win)
    assert ctl.current_set.settings.split_steps == [5] and ctl.current_set.n_steps == 13
    play_errors(ctl, win, src)
    wait_until(lambda: ctl.state == State.PLAYING)
    play_errors(ctl, win, src)                                   # 2 clean repetitions -> full level 1 again
    notice(ctl, win)
    assert ctl.current_set.n_steps == 12 and not ctl.current_set.settings.split_steps
    assert ctl.current_set is ctl.ladder[1]
    assert "combined again" in " ".join(lbl.text() for lbl in win.change_notice.findChildren(type(win.change_notice.message)))


def test_llm_decider_repair_uses_the_computed_steps(task_session):
    llm = ScriptedLLM(["merge", "none", "repair"])
    ctl, win, src = task_session("llm", llm=llm)
    play_errors(ctl, win, src)
    notice(ctl, win)
    play_errors(ctl, win, src, [1])                              # first errors: repair is not offered yet
    wait_until(lambda: ctl.state == State.PLAYING)
    assert llm.calls[-1][1]["properties"]["action"]["enum"] == ["none"]
    play_errors(ctl, win, src, [9])                              # errors again -> the LLM repairs
    notice(ctl, win)
    _, schema, payload = llm.calls[-1]
    assert schema["properties"]["action"]["enum"] == ["none", "repair", "down"]
    assert payload["features"]["error_situation"] == "errors_repeated"
    assert payload["features"]["repair_candidates"] == [2, 10]
    assert payload["features"]["recent_runs_steps"][-1]["error_steps"] == [10]
    assert ctl.current_set.settings.split_steps == [1, 9] and ctl.decisions[-1].detail["decider"] == "llm"


@pytest.mark.parametrize("errors", [(), (4,)])
def test_llm_repair_before_repeated_errors_is_invalid_and_keeps_the_level(task_session, errors):
    llm = ScriptedLLM(["merge", "repair", "repair"])
    ctl, win, src = task_session("llm", llm=llm)
    play_errors(ctl, win, src)
    notice(ctl, win)
    play_errors(ctl, win, src, errors)                           # no errors / first errors: no repair offered
    wait_until(lambda: ctl.state == State.PLAYING)
    assert ctl.decisions[-1].decision == "auto_keep" and ctl.decisions[-1].detail["valid"] is False
    assert ctl.current_set is ctl.ladder[1]
