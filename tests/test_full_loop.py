"""Full session loop end to end (headless): intake, synthetic gaze, observer
verification, post survey, logging, Workspace, recordings (open, export, delete)."""
import json

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtTest import QTest

from gaze_app.bootstrap import make_controller
from gaze_app.common import clock
from gaze_app.common.paths import PROJECT_ROOT
from gaze_app.devices.gaze_source import GazeSource
from gaze_app.entities import GazeSample, InstructionSet
from gaze_app.entities.session import SetupChoice
from gaze_app.memory.archive import participant_exists
from gaze_app.memory.config_store import load_config
from gaze_app.memory.export import export_session
from gaze_app.ui.participant_window import ParticipantWindow
from gaze_app.workflows.session import State

BASE_PATH = PROJECT_ROOT / "tests/fixtures/duplo_tower_base.json"
BASE = InstructionSet.model_validate_json(BASE_PATH.read_text(encoding="utf-8"))
POINTS = [(960 / 1920, 200 / 1080), (500 / 1920, 600 / 1080), (1400 / 1920, 600 / 1080), (0.5, 1.3)]
CONFIG = {"condition": "gaze", "gaze_source_name": "mouse", "llm_client": "mock", "gamification": True,
          "decider": "rules"}


class ScriptedSource(GazeSource):
    name = "scripted"

    def start(self):
        self._set_connected(True)

    def stop(self):
        self._set_connected(False)

    def push(self, i):
        x, y = POINTS[i % len(POINTS)]
        self._emit_sample(GazeSample(t=clock.now(), x_norm=x, y_norm=y, valid=True))

    def push_xy(self, x, y):
        self._emit_sample(GazeSample(t=clock.now(), x_norm=x, y_norm=y, valid=True))


def llm_answer(features, action, **over):
    """A complete, correct LLM answer for these features (over: wrong fields on purpose)."""
    return json.dumps({"time_check": features["time_check"], "gaze_check": features["gaze_check"],
                       "errors_last_run": features["errors_last_run"], "reason": f"scripted {action}",
                       "action": action, "confidence": 0.8, **over})


class ScriptedLLM:
    """Next scripted action per call, "invalid" = no JSON, or a callable(features) -> raw text."""
    name = "scripted"

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.calls = []                      # (prompt, schema, payload)

    def prepare(self):
        pass

    def complete_json(self, prompt, schema, payload):
        self.calls.append((prompt, schema, payload))
        a = self.answers.pop(0) if self.answers else "none"
        if callable(a):
            return a(payload["features"])
        return "not json" if a == "invalid" else llm_answer(payload["features"], a)


def wait_until(cond, timeout_ms=8000):
    loop = QEventLoop()
    t = QTimer()
    t.setInterval(10)
    t.timeout.connect(lambda: loop.quit() if cond() else None)
    QTimer.singleShot(timeout_ms, loop.quit)
    t.start()
    if not cond():
        loop.exec()
    t.stop()
    assert cond(), "timed out"


def make_cfg(tmp_path):
    cfg = load_config()
    cfg.input.debounce_ms = 0
    cfg.paths.sessions = tmp_path
    cfg.loop.analysing_min_display_s = 0
    cfg.loop.verdict_settle_ms = 0
    cfg.advice.llm = False      # LLM shadow advice is tested on its own (tests/test_advice.py)
    return cfg


@pytest.fixture
def session(qapp, tmp_path):
    made = []

    def make(llm, condition="gaze", via_form=False, gamification=True, pid="E2E0001",
             camera=None, checker=None, cfg=None):
        cfg = cfg or make_cfg(tmp_path)
        win = ParticipantWindow(cfg, (BASE_PATH, BASE), lambda p: participant_exists(tmp_path, p))
        win.resize(1920, 1080)
        win.show()
        ctl = make_controller(cfg, win, lambda name: llm)
        src = ScriptedSource()
        src.start()
        made.append((ctl, win))
        if camera is not None:                       # board camera + step checker (camera check tests)
            ctl.checker = checker
            ctl._set_camera(camera)
        if via_form:
            ctl.begin({**CONFIG, "condition": condition}, src)
        else:
            ctl.start_session(SetupChoice(pid, BASE_PATH, BASE, condition, "mouse", "mock",
                                          gamification=gamification), src)
        return ctl, win, src

    yield make
    for ctl, win in made:
        ctl.shutdown(5000)              # the same way out as the app
        win.close()


def play(ctl, win, src):
    for i in range(ctl.current_set.n_steps):
        for k in range(4):
            src.push(i + k)
        win.player.go_next()


def next_run(ctl, win):
    """Continue on the "completed" screen; the decider keeps the level and the next repetition starts."""
    rep = ctl.repetition
    win.saved.btn.click()
    wait_until(lambda: ctl.state == State.PLAYING and ctl.repetition == rep + 1)


def notice(ctl, win):
    """Wait for the change notice (the change is already active), then press Continue."""
    wait_until(lambda: ctl.state == State.CHANGE_NOTICE)
    assert win.currentWidget() is win.change_notice
    win.change_notice.btn_continue.click()
    assert ctl.state == State.PLAYING


def finish_survey(win):
    """Every questionnaire: every item takes option 4."""
    s = win.survey
    while win.currentWidget() is s:
        for _, item in s.items:
            item.group.button(3).click()    # "Agree" (SUS) / 4 (NASA-TLX)
        s.btn_next.click()


# --- observer, streak ---------------------------------------------------------------------------

def test_observer_verdicts_feed_streak_and_metrics(session):
    ctl, win, src = session(ScriptedLLM([]))
    assert ctl.observe("correct") is not None
    win.player.go_next()
    ctl.observe("correct")
    assert ctl.streak == 2 and win.player.streak_chip.text() == "Streak: 2"
    ctl.observe("error")
    assert ctl.streak == 0
    assert ctl.observe("maybe") is None
    for _ in range(BASE.n_steps - 1):
        win.player.go_next()
    s = ctl.history.all()[-1]
    assert s.steps[1].observer_errors == 1 and s.steps[1].observer_correct == 0   # one final verdict per step
    assert s.totals.total_observer_errors == 1
    assert ctl.observe("correct").step_index == BASE.n_steps - 1  # "completed" screen: still the last step
    next_run(ctl, win)
    lines = (ctl.logger.dir / "observations.jsonl").read_text().splitlines()
    assert len(lines) == 4


# --- intake, survey, end ----------------------------------------------------------------------------

def fill_intake(win, pid):
    form = win.intake
    form.pid.setText(pid)
    for q in form.questions:
        if q.group is not None:
            q.group.button(0).click()
        else:
            q.edit.setText("30")


def test_intake_form_validation_and_duplicate_id(session, tmp_path):
    ctl, win, src = session(ScriptedLLM([]), via_form=True)
    form = win.intake
    assert win.currentWidget() is form and ctl.state == State.SETUP
    QTest.keyClicks(form.pid, "ab12")
    assert form.pid.text() == "AB12" and not form.btn_start.isEnabled()      # upper-cased, too short
    form.pid.clear()
    QTest.keyClicks(form.pid, "abc/../123x9")
    assert form.pid.text() == "ABC123X"                                       # unsafe characters / overflow refused
    form.pid.setText("../../x")                                              # pasted past the validator:
    fill_intake(win, "../../x")
    assert not form.btn_start.isEnabled()                                    # the pattern check still rejects it
    form._submit()
    assert ctl.state == State.SETUP
    (tmp_path / "TAKEN01_20260101_120000").mkdir()
    fill_intake(win, "TAKEN01")
    assert form.btn_start.isEnabled()
    form.btn_start.click()
    assert ctl.state == State.SETUP and "already exists" in form.error.text()
    fill_intake(win, "NEW0001")
    form.btn_start.click()
    assert ctl.state == State.PLAYING and ctl.choice.participant_id == "NEW0001"
    meta = json.loads((ctl.logger.dir / "session.json").read_text(encoding="utf-8"))
    assert meta["questionnaire"]["age"] == 30 and meta["questionnaire"]["gender"] == "Female"


def test_end_session_shows_survey_then_complete(session):
    ctl, win, src = session(ScriptedLLM([]))
    play(ctl, win, src)
    ctl.end_session()
    assert ctl.state == State.SURVEY and win.currentWidget() is win.survey
    assert win.survey.survey.id == "nasa_tlx" and not win.survey.btn_next.isEnabled()
    finish_survey(win)
    assert ctl.state == State.ENDED and win.currentWidget() is win.complete
    surveys = json.loads((ctl.logger.dir / "survey.json").read_text(encoding="utf-8"))["surveys"]
    by_id = {r["survey_id"]: r for r in surveys}
    assert list(by_id) == ["nasa_tlx", "sus"]
    assert len(by_id["nasa_tlx"]["answers"]) == 6 and by_id["nasa_tlx"]["score"] == 4.0
    assert len(by_id["sus"]["answers"]) == 10 and by_id["sus"]["score"] == 50.0
    assert ctl.survey.survey_id == "sus" and ctl.logger.closed


def test_force_end_mid_run(session):
    ctl, win, src = session(ScriptedLLM([]))
    win.player.go_next()
    ctl.force_end()
    assert ctl.state == State.ENDED
    ctl.force_end()                                          # idempotent
    assert ctl.observe("correct") is None
    win.player.go_next()                                     # no crash, nothing logged
    events = [json.loads(l) for l in (ctl.logger.dir / "events.jsonl").read_text().splitlines()]
    assert events[-1]["to_state"] == "ENDED" and events[-1]["detail"]["repetitions_completed"] == 0


# --- workspace, recordings, export ----------------------------------------------------------------

def make_workspace(cfg):
    from gaze_app.memory.repository import ContentRepository
    from gaze_app.ui.workspace import Workspace
    return Workspace(cfg, ContentRepository(cfg))


def test_workspace_live_recordings_and_export(session, tmp_path):
    ws = make_workspace(make_cfg(tmp_path))
    cfg = make_cfg(tmp_path)
    cfg.advice.llm = True
    ctl, win, src = session(ScriptedLLM(), cfg=cfg)
    ws.attach(ctl)
    ws.show()
    assert ws.windowTitle() == "Workspace"
    assert [ws.nav.item(r).text() for r in range(ws.nav.count())] == [
        "Live", "Recordings", "Enrichments", "Visualizations", "Downloads"]
    ctl.observe("correct")
    assert ws.live.obs_counts.text().startswith("1 correct")
    src.push(0)
    ws.live.mirror.grab()
    play(ctl, win, src)
    wait_until(lambda: len(ctl.llm_calls) == 1)
    next_run(ctl, win)
    panel = ws.live.decision
    assert panel.engines["rules"].value.text() == "Stay" and "repetition(s) on this version" in panel.engines["rules"].toolTip()
    assert panel.engines["rules"].objectName() == "tile_active" and panel.errors.value.text() == "0"
    assert ws.live.problem_label.isHidden() and not ws.enrichments.rules.btn_defaults.isEnabled()   # locked
    tabs = ws.visualizations.tabs
    assert tabs.llm_list.count() == 1 and tabs.run_combo.count() == 1
    ws.live.overlay_check.setChecked(True)
    assert win.overlay.isVisible()
    ws.live.overlay_check.setChecked(False)
    ws._refresh_status()
    assert ws.live.end_btn.isEnabled() and ws.live.tracker_chip.text().startswith("Tracker")
    play(ctl, win, src)
    wait_until(lambda: len(ctl.llm_calls) == 2)
    assert ws.recordings.sessions and ws.recordings.sessions[0].participant_id == "E2E0001"
    ws.show_page("recordings")
    ws.recordings.table.selectRow(0)
    assert not ws.recordings.btn_delete.isEnabled()              # the running session cannot be deleted
    ctl.force_end()
    ws._refresh_status()
    assert not ws.live.end_btn.isEnabled()

    ws.show_page("recordings")
    rec = ws.recordings
    assert [s.participant_id for s in rec.sessions] == ["E2E0001"] and rec.sessions[0].runs == 2
    rec.table.selectRow(0)
    assert "E2E0001" in rec.details.text()
    rec.btn_open.click()                                       # -> Visualizations, read-only
    assert ws.stack.currentWidget() is ws.visualizations and not ws.visualizations.showing_live
    assert tabs.run_combo.count() == 2 and tabs.llm_list.count() == 2
    rec.btn_open.click()                                       # opening again reuses the entry
    keys = [ws.visualizations.source.itemData(i) for i in range(ws.visualizations.source.count())]
    assert len(keys) == len(set(keys)) == 2                    # live + this recording
    for i in range(tabs.count()):
        tabs.setCurrentIndex(i)
        tabs.grab()
    ws.show_page("downloads")
    top = ws.downloads.tree.topLevelItem(0)
    assert top.childCount() == 1                               # the one session folder
    ws.downloads._expand(top.child(0))
    names = {top.child(0).child(i).text(0) for i in range(top.child(0).childCount())}
    assert {"session.json", "summaries.json", "versions"} <= names
    out = export_session(rec.sessions[0].folder)
    for name in ("runs.csv", "step_metrics.csv", "gaze.csv", "session_data.json", "verifications.csv"):
        assert (out / name).exists(), name
    assert not (out / "calibration.csv").exists()
    ws.close()


def test_recording_delete_removes_folder_and_views(session, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    ws = make_workspace(make_cfg(tmp_path))
    ctl, win, src = session(ScriptedLLM([]))
    ws.attach(ctl)
    play(ctl, win, src)
    folder = ctl.logger.dir
    ctl.force_end()
    ws.recordings.set_live(None)
    rec = ws.recordings
    rec.refresh()
    rec.table.selectRow(0)
    rec.btn_open.click()
    assert ws.visualizations.source.findData(str(folder.resolve())) >= 0
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))
    rec.table.selectRow(0)
    rec.btn_delete.click()
    assert folder.exists()                                        # cancelled: nothing deleted
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    rec.btn_delete.click()
    assert not folder.exists() and rec.sessions == []
    assert ws.visualizations.source.findData(str(folder.resolve())) < 0
    ws.close()


def test_analytics_shows_errors(session, tmp_path):
    ctl, win, src = session(ScriptedLLM([]))
    ctl.observe("error")
    win.player.go_next()
    win.player.go_back()
    play(ctl, win, src)
    ws = make_workspace(make_cfg(tmp_path))
    ws.attach(ctl)
    tabs = ws.visualizations.tabs
    text = tabs.analytics_text.toPlainText()
    assert "step 1 (1× error)" in text and "(1× back)" in text
    assert tabs.error_chart.hover.texts and "observer errors 1" in tabs.error_chart.hover.texts[0]
    ctl.force_end()
    ws.close()


def test_intake_age_is_a_typed_number(session):
    ctl, win, src = session(ScriptedLLM([]), via_form=True)
    age = next(q for q in win.intake.questions if q.q.id == "age")
    assert isinstance(age.edit, __import__("PySide6.QtWidgets", fromlist=["QLineEdit"]).QLineEdit)
    QTest.keyClicks(age.edit, "2x5")
    assert age.edit.text() == "25" and age.value() == 25
    age.edit.setText("7")
    assert age.value() is None                       # below the allowed minimum -> unanswered


# --- gamification ------------------------------------------------------------------------------------

def test_points_streak_cheers_and_personal_best(session):
    ctl, win, src = session(ScriptedLLM([]))
    g = ctl.cfg.gamification
    win.player.go_next()
    win.player.go_back()
    win.player.go_next()                                   # step 1 ended twice: points only once
    assert ctl.points == g.points_per_step
    ctl.observe("correct")                                 # step 2 verified correct: bonus
    assert ctl.points == g.points_per_step + g.points_correct_bonus
    assert win.player.points_chip.text().startswith(f"{ctl.points} pts")
    for _ in range(BASE.n_steps - 1):
        win.player.go_next()
    assert ctl.points == BASE.n_steps * g.points_per_step + g.points_correct_bonus
    assert not win.saved.badge_best.isVisible() or win.saved.badge_best.isHidden()   # first run: no best yet
    assert win.saved.badge_points.text() == f"+{ctl.run_points} points"
    next_run(ctl, win)
    play(ctl, win, src)                                    # instant run: faster than the first one
    assert ctl.run_badges(ctl.history.all()[-1])["personal_best"]
    assert not win.saved.badge_best.isHidden()
    # streak milestones make the guide cheer (tag on the speech bubble)
    next_run(ctl, win)
    for i in range(3):
        ctl.observe("correct")
        win.player.go_next()
    assert ctl.streak >= 3 and "in a row" in win.player.text._cheer


def test_guide_speaks_on_new_step(session):
    ctl, win, src = session(ScriptedLLM([]))
    from gaze_app.common import clock
    text = win.player.text
    assert text.gamified and text._speak_until > clock.now()        # talking right after the step appears
    text._speak_until = 0
    win.player.go_next()
    assert text._speak_until > clock.now()
    text.grab()                                                       # paints the speaking guide
    text._speak_until = 0
    text.grab()                                                       # and the smiling guide
