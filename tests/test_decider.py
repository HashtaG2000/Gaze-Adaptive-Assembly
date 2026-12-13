"""Decider switch (rule-based vs. LLM-based study): with decider "rules" or "llm" the chosen engine
moves the participant one level up the fixed ladder automatically (no feedback screens), the other
engine stays shadow advice, and both groups get exactly the same instruction versions."""
import json

import pandas as pd
import pytest

from app.advice.rules import allowed_actions
from app.config import load_config
from app.llm.mock_client import MockLLMClient
from app.llm.prompts import PromptTemplates
from app.loop.controller import SessionController, State
from app.loop.ladder import build_ladder
from app.models.advice import AdviceResult
from app.pipeline.archive import load_session, participant_exists
from app.pipeline.study_export import export_study
from app.ui.participant_window import ParticipantWindow
from app.ui.setup_screen import SetupChoice
from tests.test_full_loop import BASE, BASE_PATH, ScriptedSource, finish_survey, make_cfg, notice, play, wait_until

ADAPT = AdviceResult(adapt_now=True, action="merge", confidence=1.0, reason="scripted: adapt")
KEEP = AdviceResult(adapt_now=False, action="none", confidence=1.0, reason="scripted: keep")


class AdviceLLM:
    """advice: next scripted answer ('merge' | 'none' | 'invalid'); records every call."""
    name = "scripted-advice"

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.calls = []

    def complete_json(self, call, prompt, schema, payload):
        self.calls.append((call, schema, payload))
        a = self.answers.pop(0) if self.answers else "none"
        if a == "invalid":
            return "not json"
        return json.dumps({"adapt_now": a == "merge", "action": a, "confidence": 0.8, "reason": f"scripted {a}"})


@pytest.fixture
def auto_session(qapp, tmp_path):
    made = []

    def make(decider, llm=None, rules=None, cfg=None, pid="DEC0001", monkeypatch=None):
        cfg = cfg or make_cfg(tmp_path)
        if rules is not None:                       # scripted rule engine: list of AdviceResult per repetition
            seq = list(rules)
            monkeypatch.setattr("app.advice.llm_advice.decide", lambda f, c: seq.pop(0) if seq else KEEP)
        win = ParticipantWindow(cfg, [(BASE_PATH, BASE)], lambda p: participant_exists(tmp_path, p))
        win.resize(1920, 1080)
        win.show()
        client = llm or MockLLMClient()
        ctl = SessionController(cfg, win, lambda name: client)
        src = ScriptedSource()
        src.start()
        made.append((ctl, win))
        ctl.start_session(SetupChoice(pid, BASE_PATH, BASE, "gaze", "mouse", "mock", decider=decider), src)
        return ctl, win, src

    yield make
    for ctl, win in made:
        ctl.force_end()
        ctl.wait_for_tasks(5000)
        win.close()


def finish_run(ctl, win, src):
    """Play one repetition and press Continue on the saved screen (the decider takes over)."""
    play(ctl, win, src)
    assert ctl.state == State.SAVED
    win.saved.btn.click()


def test_ladder_is_built_in_code_and_identical_for_every_session():
    cfg = load_config()
    tpl = PromptTemplates(cfg.resolve(cfg.paths.prompts))
    a = build_ladder(BASE, tpl, cfg.llm.max_text_chars)
    b = build_ladder(BASE, tpl, cfg.llm.max_text_chars)
    assert [v.n_steps for v in a] == [8, 4, 3]                   # pick/place, pick+place, identical parts
    assert [v.settings.merge_level for v in a] == [0, 1, 2]
    assert [[s.text for s in v.steps] for v in a] == [[s.text for s in v.steps] for v in b]


def test_ladder_actions():
    # never hide_* on the ladder; level 0 cannot go down; repair / down only after repeated errors
    assert allowed_actions({"merge_level": 0, "ladder_max_level": 2, "visible_content": ["text", "video"]}) == \
        ["none", "merge"]
    assert allowed_actions({"merge_level": 2, "ladder_max_level": 2}) == ["none"]
    first = {"level": 1, "ladder_max_level": 2, "repair_candidates": [3], "error_situation": "first_errors_on_this_version"}
    assert allowed_actions(first) == ["none"]               # the first error repetition is a free chance
    assert allowed_actions({**first, "error_situation": "errors_repeated"}) == ["none", "repair", "down"]
    assert allowed_actions({"level": 1, "ladder_max_level": 2, "split_steps": [3], "repair_candidates": [],
                            "error_situation": "errors_in_repaired_version"}) == ["none", "down"]
    assert allowed_actions({"level": 1, "ladder_max_level": 2, "split_steps": [3],
                            "error_situation": "no_errors_last_run"}) == ["none", "merge"]   # undo the repair
    assert allowed_actions({"level": 0, "ladder_max_level": 2, "error_situation": "errors_on_most_detailed_level"}) \
        == ["none"]                                         # never more compact right after errors


def test_rules_decider_changes_level_automatically(auto_session, monkeypatch):
    ctl, win, src = auto_session("rules", rules=[KEEP, ADAPT], monkeypatch=monkeypatch)
    finish_run(ctl, win, src)                                    # rules: keep
    wait_until(lambda: ctl.state == State.PLAYING)
    assert ctl.current_set.n_steps == 8 and ctl.level_index == 0
    finish_run(ctl, win, src)                                    # rules: adapt -> next level
    notice(ctl, win)
    assert ctl.current_set.n_steps == 4 and ctl.level_index == 1
    assert "doing well" in win.change_notice.message.text()
    assert [d.decision for d in ctl.decisions] == ["auto_keep", "auto_change"]
    change = ctl.decisions[-1]
    assert change.detail["decider"] == "rules" and change.detail["reason"] == "scripted: adapt"
    assert (change.from_version, change.to_version) == (0, 1)
    assert not any(c.call in ("analysis", "generation") for c in ctl.llm_calls)   # no LLM writes text
    events = [json.loads(line) for line in (ctl.logger.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    states = [e["to_state"] for e in events if e.get("kind") == "state"]
    assert "ANALYSING" in states and "FEEDBACK" not in states      # no feedback screens in this group


def test_llm_decider_waits_for_the_llm_and_invalid_answers_keep_the_level(auto_session, tmp_path):
    cfg = make_cfg(tmp_path)
    llm = AdviceLLM(["invalid", "merge"])
    ctl, win, src = auto_session("llm", llm=llm, cfg=cfg)
    finish_run(ctl, win, src)                                    # invalid LLM answer -> keep
    wait_until(lambda: ctl.state == State.PLAYING)
    assert ctl.decisions[-1].decision == "auto_keep" and ctl.decisions[-1].detail["valid"] is False
    finish_run(ctl, win, src)                                    # LLM: merge -> next level
    notice(ctl, win)
    assert ctl.level_index == 1 and ctl.decisions[-1].detail["decider"] == "llm"
    call, schema, payload = llm.calls[-1]
    assert call == "advice" and payload["allowed_actions"] == ["none", "merge"]
    assert schema["properties"]["action"]["enum"] == ["none", "merge"]   # model cannot choose hide_*
    engines = {(a.run, a.engine) for a in ctl.advice}
    assert {(1, "rules"), (1, "llm"), (2, "rules"), (2, "llm")} <= engines   # rule engine still in shadow


def test_top_of_the_ladder_keeps_the_level(auto_session, monkeypatch):
    ctl, win, src = auto_session("rules", rules=[ADAPT] * 4, monkeypatch=monkeypatch)
    for expected in (4, 3):
        finish_run(ctl, win, src)
        notice(ctl, win)
        assert ctl.current_set.n_steps == expected
    finish_run(ctl, win, src)                                    # already at the top: stays
    wait_until(lambda: ctl.state == State.PLAYING)
    assert ctl.level_index == 2 and ctl.decisions[-1].decision == "auto_keep"


def test_session_records_the_group_and_export_splits_by_it(auto_session, monkeypatch, tmp_path):
    ctl, win, src = auto_session("rules", rules=[ADAPT], monkeypatch=monkeypatch, pid="DEC0002")
    finish_run(ctl, win, src)
    notice(ctl, win)
    play(ctl, win, src)
    ctl.end_session()
    finish_survey(win)
    assert ctl.state == State.ENDED
    assert load_session(ctl.logger.dir).meta["decider"] == "rules"
    xlsx, n, skipped = export_study([ctl.logger.dir], tmp_path / "exports")
    assert n == 1 and not skipped
    assert pd.read_excel(xlsx, sheet_name="Participants").iloc[0]["decider"] == "rules"
    assert set(pd.read_excel(xlsx, sheet_name="Summary")["decider"]) == {"rules"}
    adapt = pd.read_excel(xlsx, sheet_name="Adaptations")
    row = adapt[adapt["event"] == "auto_change"].iloc[0]
    assert row["source"] == "decider_rules" and row["action"] == "merge"


def test_participant_mode_is_unchanged(auto_session):
    ctl, win, src = auto_session("participant")
    play(ctl, win, src)
    win.saved.btn.click()
    assert ctl.state == State.FEEDBACK and ctl.ladder == []


class SlowLLM(AdviceLLM):
    def complete_json(self, call, prompt, schema, payload):
        import time
        time.sleep(0.8)
        return super().complete_json(call, prompt, schema, payload)


def test_closing_the_app_during_an_llm_call_keeps_its_answer(auto_session, tmp_path):
    ctl, win, src = auto_session("llm", llm=SlowLLM(["merge"]), cfg=make_cfg(tmp_path))
    finish_run(ctl, win, src)                                    # LLM call now running in the background
    assert ctl.state == State.ANALYSING and ctl._advice_pending == 1
    ctl.shutdown(5000)                                           # what closing the app does
    assert ctl.state == State.ENDED and ctl.logger.closed
    lines = (ctl.logger.dir / "advice.jsonl").read_text(encoding="utf-8").splitlines()
    assert {(json.loads(l)["run"], json.loads(l)["engine"]) for l in lines} >= {(1, "rules"), (1, "llm")}


def test_late_shadow_llm_answer_is_still_logged_after_the_session(auto_session, monkeypatch, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.advice.llm = True                                        # shadow LLM next to the rule decider
    cfg.verification.drain_timeout_s = 0                         # close the log at once
    ctl, win, src = auto_session("rules", llm=SlowLLM(["merge"]), cfg=cfg, rules=[KEEP], monkeypatch=monkeypatch)
    finish_run(ctl, win, src)
    wait_until(lambda: ctl.state == State.PLAYING)               # rules decided; LLM still running
    ctl.end_session()
    finish_survey(win)
    wait_until(lambda: ctl.logger.closed)
    events = (ctl.logger.dir / "events.jsonl").read_text(encoding="utf-8")
    assert "LLM advice call(s) unfinished at close" in events
    advice = ctl.logger.dir / "advice.jsonl"
    wait_until(lambda: '"engine":"llm"' in advice.read_text(encoding="utf-8"), 10000)
    assert '"call":"advice"' in (ctl.logger.dir / "llm_calls.jsonl").read_text(encoding="utf-8")
