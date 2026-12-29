"""Phase 2: player step flow, key handling, hidden elements and session logging (headless)."""
import json
from datetime import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from gaze_app.common.paths import DEFAULT_CONFIG_PATH, PROJECT_ROOT
from gaze_app.entities import GazeSample, InstructionSet, SessionMeta, StepEvent
from gaze_app.memory.config_store import load_config
from gaze_app.memory.session_logger import SessionLogger
from gaze_app.ui.player_screen import PlayerScreen

BASE_SET = PROJECT_ROOT / "tests/fixtures/duplo_tower_base.json"


@pytest.fixture
def cfg():
    c = load_config()
    c.input.debounce_ms = 0
    return c


@pytest.fixture
def iset():
    return InstructionSet.model_validate_json(BASE_SET.read_text(encoding="utf-8"))


@pytest.fixture
def player(qapp, cfg):
    p = PlayerScreen(cfg, cfg.resolve(cfg.paths.media))
    p.resize(1920, 1080)
    p.show()
    events: list[StepEvent] = []
    finished: list[int] = []
    p.step_event.connect(events.append)
    p.repetition_finished.connect(finished.append)
    yield p, events, finished
    p.stop()
    p.close()


def seq(events):
    return [(e.event, e.step_index) for e in events]


def test_full_repetition_with_click_and_key(player, iset):
    p, events, finished = player
    p.load(iset, 1, run_label="Repetition 1")
    QTest.mouseClick(p.btn_next, Qt.MouseButton.LeftButton)       # step 0 -> 1 by click
    for _ in range(iset.n_steps - 1):
        QTest.keyClick(p, Qt.Key.Key_Space)                       # rest by keyboard
    assert finished == [1]
    expected = []
    for i in range(iset.n_steps):
        expected += [("start", i), ("end", i)]
    assert seq(events) == expected
    assert all(e.run == 1 for e in events)
    ts = [e.t for e in events]
    assert ts == sorted(ts)
    # presses after the repetition finished are ignored
    QTest.keyClick(p, Qt.Key.Key_Space)
    assert len(events) == len(expected)


def test_back_logs_back_and_restarts_previous_step(player, iset):
    p, events, _ = player
    p.load(iset, 2)
    QTest.mouseClick(p.btn_back, Qt.MouseButton.LeftButton)   # disabled on step 1: nothing
    assert seq(events) == [("start", 0)]
    p.go_next()
    p.go_back()
    assert seq(events) == [("start", 0), ("end", 0), ("start", 1), ("back", 1), ("start", 0)]
    assert p.progress_label.text() == f"Step 1 of {iset.n_steps}"


def test_debounce_blocks_double_press(qapp, iset):
    c = load_config()
    c.input.debounce_ms = 10_000    # far longer than drawing a step on a busy PC
    p = PlayerScreen(c, c.resolve(c.paths.media)); p.resize(1920, 1080); p.show()
    events = []
    p.step_event.connect(events.append)
    p.load(iset, 1)
    p.go_next(); p.go_next()   # second press within that time is ignored
    assert seq(events) == [("start", 0), ("end", 0), ("start", 1)]
    p.stop(); p.close()


def test_hidden_elements_keep_positions(player, iset):
    p, _, _ = player
    p.load(iset, 1)
    before = {k: r.getRect() for k, r in p.aoi_rects_px().items()}
    hidden = iset.model_copy(update={"settings": iset.settings.model_copy(update={"hidden_elements": ["text", "video"]})})
    p.load(hidden, 1)
    assert not p.text.isVisible() and not p.video.isVisible()
    assert p.image.isVisible()
    # removed elements leave blank space: no placeholder widget is drawn anywhere
    assert not hasattr(p, "placeholders")
    assert {k: w.geometry().getRect() for k, w in p.elements.items()} == before


def test_aoi_rects_scale_with_window(player, cfg):
    p, _, _ = player
    p.resize(960, 540)
    r = p.aoi_rects_px()["btn_next"]
    a = cfg.aoi["btn_next"]
    assert r.getRect() == (a.x // 2, a.y // 2, a.w // 2, a.h // 2)


def test_logger_writes_session_folder(tmp_path, iset):
    meta = SessionMeta(participant_id="P000099", decider="rules", gaze_source="mouse", llm_client="mock",
                       instruction_set_file=BASE_SET.name, started_at=datetime(2026, 10, 18, 10, 0, 0).astimezone())
    log = SessionLogger(tmp_path, meta, [DEFAULT_CONFIG_PATH])
    log.save_version(iset)
    log.log_gaze(GazeSample(t=1.0, x_norm=0.5, y_norm=0.5, valid=True))
    log.log_step_event(StepEvent(t=1.1, run=1, step_index=0, event="start"))
    log.log_state("SETUP", "PLAYING", {"repetition": 1})
    log.close()
    d = tmp_path / "P000099_20261018_100000"
    for name in ("session.json", "config.yaml", "gaze.jsonl", "events.jsonl", "decisions.jsonl",
                 "llm_calls.jsonl", "versions/v00.json"):
        assert (d / name).exists(), name
    gaze = [json.loads(l) for l in (d / "gaze.jsonl").read_text().splitlines()]
    assert gaze == [GazeSample(t=1.0, x_norm=0.5, y_norm=0.5, valid=True).model_dump()]
    ev = [json.loads(l) for l in (d / "events.jsonl").read_text().splitlines()]
    assert [e["kind"] for e in ev] == ["step", "state"]
    StepEvent.model_validate(ev[0])
    with pytest.raises(FileExistsError):
        SessionLogger(tmp_path, meta)  # never overwrite an existing session


def test_logger_rejects_unsafe_participant_id(tmp_path):
    meta = SessionMeta(participant_id="../x", decider="rules", gaze_source="mouse", llm_client="mock",
                       instruction_set_file="x.json", started_at=datetime.now().astimezone())
    with pytest.raises(ValueError):
        SessionLogger(tmp_path, meta)


def test_gamification_chips_live_in_their_own_aoi(player, iset):
    p, events, finished = player
    p.load(iset, 4, run_label="Repetition 4", streak=3)
    assert p.run_chip.text() == "Repetition 4" and p.run_chip.kind == "neutral"
    assert p.streak_chip.text() == "Streak: 3" and p.badges.isVisible()
    assert p.text.gamified
    for chip in (p.run_chip, p.streak_chip, p.points_chip, p.level_chip):
        assert p.gamification.isAncestorOf(chip) and not p.progress.isAncestorOf(chip)
    p.set_streak(5)
    assert p.streak_chip.text() == "Streak: 5"
    for _ in range(iset.n_steps):
        p.go_next()
    assert finished == [4] and all(e.run == 4 for e in events)


def test_gamification_off_hides_badges(player, iset):
    p, _, _ = player
    off = iset.model_copy(update={"settings": iset.settings.model_copy(update={"hidden_elements": ["gamification"]})})
    p.load(off, 1, run_label="Repetition 1")
    assert not p.badges.isVisible() and not p.text.gamified
    assert not p.run_chip.isVisible()          # the repetition chip is part of gamification
    assert p.gamification.isVisible()          # ... and its AOI stays as blank space


def test_media_outside_media_folder_is_never_loaded(player, iset, tmp_path):
    p, _, _ = player
    from gaze_app.entities import Media
    step = iset.steps[0]
    # bypass validation to simulate a tampered file: an absolute / parent path must be skipped
    bad = Media.model_construct(type="image", path="../../secret.png", role="part")
    tampered = step.model_copy(update={"media": [bad]})
    assert p._media(tampered, "image") == []


# --- USB buzzer: keys pressed in another window (review fixes) ------------------------------------

def test_buzzer_reaches_the_player_after_a_click_in_another_window(player, iset):
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget
    p, events, finished = player
    p.load(iset, 1, run_label="Repetition 1")
    other = QWidget()                                   # stands in for the Workspace
    end_btn, notes = QPushButton("End session", other), QLineEdit(other)
    lay = QVBoxLayout(other)
    lay.addWidget(end_btn)
    lay.addWidget(notes)
    clicked = []
    end_btn.clicked.connect(lambda: clicked.append(1))
    other.show()

    def press(widget):                                  # like a real key: it goes to the window that has the focus
        other.activateWindow()
        widget.setFocus()
        QTest.qWait(50)
        assert QApplication.focusWidget() is widget
        QTest.keyClick(other.windowHandle(), Qt.Key.Key_Space)
    try:
        press(end_btn)                                  # focus on the Workspace button
        assert seq(events) == [("start", 0), ("end", 0), ("start", 1)]
        assert clicked == []                            # the button was NOT pressed
        press(notes)                                    # typing in a text field stays typing
        assert notes.text() == " " and len(events) == 3
        p.stop()
        press(end_btn)                                  # no run in progress: still never presses the button
        assert clicked == [] and len(events) == 3
    finally:
        other.close()


def test_enter_means_both_enter_keys():
    from gaze_app.ui.player_screen import _keys_from_name
    both = {int(Qt.Key.Key_Return.value), int(Qt.Key.Key_Enter.value)}
    assert _keys_from_name("Enter") == both and _keys_from_name("Return") == both
    assert _keys_from_name("Space") == {int(Qt.Key.Key_Space.value)}
    assert _keys_from_name(None) == frozenset()


def test_reviews_after_the_session_are_still_written(tmp_path):
    from gaze_app.entities import ObservationRecord
    meta = SessionMeta(participant_id="P000098", decider="rules", gaze_source="mouse", llm_client="mock",
                       instruction_set_file=BASE_SET.name, started_at=datetime(2026, 10, 18, 10, 0, 0).astimezone())
    log = SessionLogger(tmp_path, meta)
    log.close()
    rec = ObservationRecord(t=5.0, wall_time=datetime.now().astimezone(), run=1, step_index=2, verdict="error",
                            source="review", verification_id=3)
    log.log_observation(rec)
    log.log_gaze(GazeSample(t=1.0, x_norm=0.5, y_norm=0.5, valid=True))   # session data: not after close
    d = log.dir
    assert [json.loads(l)["verdict"] for l in (d / "observations.jsonl").read_text().splitlines()] == ["error"]
    assert (d / "gaze.jsonl").read_text() == ""


def test_ending_the_session_while_the_videos_load_does_not_start_the_player(player, iset, monkeypatch):
    p, events, _ = player
    monkeypatch.setattr(p.video, "wait_until_loaded", p.stop)     # "End session" is pressed during the wait
    p.load(iset, 1)
    assert not p.is_active and events == []
    monkeypatch.undo()
    p.load(iset, 1)
    assert p.is_active and seq(events) == [("start", 0)]


def test_animated_widgets_can_be_hidden_while_they_are_destroyed(qapp, capfd):
    """The garbage collector empties a Python object before Qt hides and deletes the widget."""
    from gaze_app.ui.analysing_screen import Spinner
    from gaze_app.ui.player_screen import TextArea, _LiveDot
    for w in (TextArea(), _LiveDot("#000000"), Spinner()):
        w.show()
        w.__dict__.clear()
        w.hide()
    assert "Error" not in capfd.readouterr().err
