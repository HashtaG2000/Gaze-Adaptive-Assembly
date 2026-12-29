"""Failures during a session (LLM, tracker, camera check, disk, late verdicts): the participant can
always go on, the version is kept when there is no valid decision, and everything is logged."""
import json
import random
import sys
import threading
import time

import pytest

from gaze_app.common import clock
from gaze_app.entities import GazeSample
from gaze_app.entities.ports import LLMError
from gaze_app.memory.archive import load_session
from gaze_app.nodes.ladder import ladder_errors
from gaze_app.workflows.session import State
from tests.test_decider import auto_session, finish_run  # noqa: F401
from tests.test_full_loop import (  # noqa: F401
    BASE, CONFIG, ScriptedLLM, fill_intake, finish_survey, llm_answer, make_cfg, play, session, wait_until,
)


def crash(_features):
    raise LLMError("Ollama HTTP 500: CUDA error")


def bug(_features):
    raise RuntimeError("unexpected bug in the client")


def wrong_facts(f):
    return llm_answer(f, "merge", time_check="improving" if f["time_check"] != "improving" else "stable")


def forbidden(f):
    return llm_answer(f, "down")


BAD = [crash, bug, wrong_facts, forbidden, "invalid", lambda f: "", lambda f: "[1, 2]", lambda f: '{"action": "merge"}']


def playing(ctl, rep):
    return lambda: ctl.state == State.PLAYING and ctl.repetition == rep


@pytest.mark.parametrize("bad", BAD)
def test_bad_llm_answers_keep_the_version_after_one_retry(auto_session, bad):
    ctl, win, src = auto_session("llm", llm=ScriptedLLM([bad, bad]))
    finish_run(ctl, win, src)
    wait_until(playing(ctl, 2))
    assert ctl.current_set.version_level == 0 and ctl.decisions[-1].decision == "auto_keep"
    assert ctl.decisions[-1].detail["valid"] is False and ctl.problem
    assert [c.attempt for c in ctl.llm_calls] == [1, 2]


def test_the_retry_names_the_mistakes_and_can_succeed(auto_session):
    llm = ScriptedLLM(["none", wrong_facts, "merge"])
    ctl, win, src = auto_session("llm", llm=llm)
    finish_run(ctl, win, src)
    wait_until(playing(ctl, 2))
    finish_run(ctl, win, src)
    wait_until(lambda: ctl.state == State.CHANGE_NOTICE)
    assert "refused" in llm.calls[-1][0] and "time_check is" in llm.calls[-1][0]
    assert ctl.decisions[-1].detail["valid"] is True and ctl.level_index == 1


class HangingLLM(ScriptedLLM):
    """Answers only after release()."""
    def __init__(self):
        super().__init__()
        self.released = threading.Event()

    def complete_json(self, prompt, schema, payload):
        self.released.wait(30)
        return super().complete_json(prompt, schema, payload)


def test_a_hanging_llm_never_blocks_the_participant(auto_session, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.llm.decision_timeout_s = 1
    ctl, win, src = auto_session("llm", llm=(llm := HangingLLM()), cfg=cfg)
    finish_run(ctl, win, src)
    wait_until(playing(ctl, 2), 20000)                              # goes on while the LLM still hangs
    assert not llm.calls and ctl.decisions[-1].decision == "auto_keep" and "no decision in time" in ctl.problem
    llm.released.set()
    wait_until(lambda: len(ctl.llm_calls) == 1)                     # the late answer is logged ...
    assert not [a for a in ctl.advice if a.engine == "llm"]           # ... but decides nothing


def test_an_error_while_applying_a_decision_continues_with_the_same_version(auto_session, monkeypatch):
    ctl, win, src = auto_session("rules")
    monkeypatch.setattr(ctl, "_apply_auto", lambda *_: 1 / 0)
    finish_run(ctl, win, src)
    wait_until(playing(ctl, 2))
    assert ctl.current_set.version_level == 0


def test_broken_rule_file_is_reported_before_the_session(session, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.paths.rule_engine = tmp_path / "rules.json"
    cfg.paths.rule_engine.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):                      # main.py shows it to the researcher
        session(ScriptedLLM(), via_form=True, cfg=cfg)
    assert not list(tmp_path.glob("*_*/session.json"))


def test_disk_failure_does_not_stop_the_session(auto_session, monkeypatch):
    ctl, win, src = auto_session("rules")

    def full(*_a, **_k):
        raise OSError("No space left on device")
    monkeypatch.setattr(ctl.logger, "_append", full)
    finish_run(ctl, win, src)
    wait_until(playing(ctl, 2))
    assert "NOT BEING SAVED" in ctl.problem


# --- the LLM is tested before the session -------------------------------------------------------------

class BrokenAtStart(ScriptedLLM):
    works = False

    def prepare(self):
        if not self.works:
            raise LLMError("Ollama not reachable")


def test_llm_group_does_not_start_without_a_working_llm(session, tmp_path):
    llm = BrokenAtStart()
    ctl, win, src = session(llm, via_form=True)
    ctl.config["decider"] = "llm"
    ctl._check_llm()
    wait_until(lambda: "not reachable" in ctl.problem)
    fill_intake(win, "LLM0001")
    win.intake.btn_start.click()
    assert ctl.state == State.SETUP and "getting ready" in win.intake.error.text()
    llm.works = True                                                 # the researcher starts Ollama
    wait_until(lambda: ctl.llm_ready and not ctl.problem, 15000)        # found without pressing anything
    win.intake.btn_start.click()
    assert ctl.state == State.PLAYING and ctl.problem == ""


# --- late verdicts ----------------------------------------------------------------------------------

def test_an_error_reported_before_continue_is_used_for_the_decision(auto_session):
    llm = ScriptedLLM()
    ctl, win, src = auto_session("llm", llm=llm)
    play(ctl, win, src)
    wait_until(lambda: "llm" in ctl._answers)
    assert llm.calls[-1][2]["features"]["errors_last_run"] == 0
    assert ctl.observe("error").step_index == BASE.n_steps - 1        # observer is slower than the participant
    win.saved.btn.click()
    wait_until(playing(ctl, 2))
    assert llm.calls[-1][2]["features"]["errors_last_run"] == 1        # both engines decided again
    assert [a.features["errors_last_run"] for a in ctl.advice if a.run == 1] == [1, 1]
    assert load_session(ctl.logger.dir).advice[0].features["errors_last_run"] == 1


def test_the_decision_waits_for_running_camera_checks(session, tmp_path):
    from gaze_app.devices.camera import MockCamera
    from gaze_app.engines.vision_engine import MockVision
    cfg = make_cfg(tmp_path)
    cfg.camera.settle_ms, cfg.camera.mock_error_every_n = 0, BASE.n_steps      # only the last photo is wrong

    class SlowVision(MockVision):
        def compare(self, *a):
            time.sleep(0.15)
            return super().compare(*a)
    ctl, win, src = session(ScriptedLLM(), camera=MockCamera(cfg.camera), checker=SlowVision(cfg), cfg=cfg)
    play(ctl, win, src)
    assert ctl.checks_pending > 0
    win.saved.btn.click()
    wait_until(playing(ctl, 2), 15000)
    assert "1 error(s)" in ctl.decisions[-1].detail["reason"]


# --- random sessions ----------------------------------------------------------------------------------

@pytest.mark.parametrize("decider", ["rules", "llm"])
@pytest.mark.parametrize("seed", range(5))
def test_random_sessions_never_get_stuck(auto_session, tmp_path, seed, decider):
    """Random errors, Back presses, tracker losses and LLM behaviour over 8 repetitions."""
    rnd = random.Random(f"{decider}{seed}")

    def anything(f):
        choice = rnd.choice([*BAD, *["none", "merge", "repair", "down"] * 3])
        if callable(choice):
            return choice(f)
        return "x" if choice == "invalid" else llm_answer(f, choice)
    cfg = make_cfg(tmp_path)
    cfg.advice.llm = True
    ctl, win, src = auto_session(decider, llm=ScriptedLLM([anything] * 200), cfg=cfg)
    for rep in range(1, 9):
        assert ctl.repetition == rep
        blind, wrong = rnd.random() < 0.3, rnd.random() < 0.4
        while ctl.state == State.PLAYING:
            for k in range(3):
                if blind:
                    src._emit_sample(GazeSample(t=clock.now(), x_norm=None, y_norm=None, valid=False))
                else:
                    src.push(rnd.randrange(4))
            if wrong and rnd.random() < 0.3:
                ctl.observe("error")
            if rnd.random() < 0.05:
                win.player.go_back()
            win.player.go_next()
        before, old = ctl.level_index, ctl.current_set
        win.saved.btn.click()
        wait_until(lambda: ctl.state in (State.PLAYING, State.CHANGE_NOTICE))
        d = ctl.decisions[-1]
        assert d.run == rep and len(ctl.decisions) == rep                 # exactly one decision per repetition
        assert abs(ctl.level_index - before) <= 1 and 0 <= ctl.level_index < len(ctl.ladder)
        assert [b for s in ctl.current_set.steps for b in s.covered()] == list(range(BASE.n_steps))
        if d.decision == "auto_keep":
            assert ctl.current_set is old
        else:
            assert d.detail["valid"] and old is not ctl.current_set
            if d.detail["action"] == "merge":
                errors = ctl.history.get(rep).totals.total_observer_errors
                same = [s for s in ctl.history.all() if s.version_level == old.version_level]
                assert errors == 0 and len(same) >= 2                     # the safety limit, for both deciders
            win.change_notice.btn_continue.click()
    assert not ladder_errors(ctl.ladder)
    ctl.end_session()
    finish_survey(win)
    wait_until(lambda: ctl.logger.closed)
    s = load_session(ctl.logger.dir)
    assert len(s.history) in (7, 8) and len(s.decisions) == 8 and not s.problems and len(s.surveys) == 2
    assert json.loads((ctl.logger.dir / "session.json").read_text(encoding="utf-8"))["decider"] == decider


def test_old_windows_are_never_destroyed_by_a_worker_thread(qapp, request):
    """Garbage of an earlier session + an allocating LLM worker crashed the whole program."""
    import gc
    destroyed_in = []

    class Cycle:
        def __init__(self):
            self.me = self

        def __del__(self):
            destroyed_in.append(threading.current_thread())

    for _ in range(5):
        Cycle()
    worker = threading.Thread(target=lambda: [[i] for i in range(200_000)])
    worker.start()
    worker.join()
    assert not gc.isenabled() and not destroyed_in
    request.addfinalizer(lambda old=gc.get_threshold(): gc.set_threshold(*old))
    gc.set_threshold(1, 0, 0)                 # everything is due at the next timer tick
    wait_until(lambda: len(destroyed_in) == 5, 5000)
    assert set(destroyed_in) == {threading.main_thread()}


def test_a_verdict_right_after_the_start_or_the_end_of_a_repetition_counts(auto_session, tmp_path):
    """The Workspace buttons were switched on by a timer: a quick observer lost the verdict."""
    from gaze_app.memory.repository import ContentRepository
    from gaze_app.ui.workspace import Workspace
    cfg = make_cfg(tmp_path)
    ws = Workspace(cfg, ContentRepository(cfg))
    assert not ws.live.btn_error.isEnabled()
    ctl, win, src = auto_session("rules")
    ws.attach(ctl)
    ws.live.btn_error.click()                          # no event loop between the start and the click
    play(ctl, win, src)
    ws.live.btn_error.click()                          # last step, participant already pressed "Next"
    assert [(o.step_index, o.verdict) for o in ctl.observations] == [(0, "error"), (BASE.n_steps - 1, "error")]
    ctl.force_end()
    assert not ws.live.btn_error.isEnabled()
    ws.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_accepts_the_request_to_stay_awake():
    from gaze_app.devices.awake import keep_awake
    assert keep_awake(True) and keep_awake(False)
