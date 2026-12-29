"""Task -> engine, hidden tasks, the pre-flight, and the pages that show and edit the decision basis."""
import shutil

import pytest

from gaze_app.common.files import read_json
from gaze_app.common.paths import PROJECT_ROOT
from gaze_app.devices.camera import NoCamera
from gaze_app.entities.settings import TaskConfig
from gaze_app.memory.config_store import load_config
from gaze_app.memory.repository import ContentRepository
from gaze_app.memory.rule_store import load_rule_config
from gaze_app.nodes.rules import RuleConfig, action_table
from gaze_app.ui.decision_editors import CARDS, LLMEditor, RulesEditor
from gaze_app.ui.setup_screen import SessionConfigBox
from gaze_app.workflows.session import State
from tests.test_full_loop import BASE, CONFIG, ScriptedLLM, ScriptedSource, fill_intake, make_cfg, session  # noqa: F401


@pytest.fixture
def media_present(monkeypatch):
    """The supervisor's media are not in the public repository: these tests must not need them."""
    monkeypatch.setattr(ContentRepository, "missing_media", lambda _self, _iset: [])


def test_task_without_its_media_is_not_offered(monkeypatch):
    monkeypatch.setattr(ContentRepository, "missing_media", lambda _self, _iset: ["missing: x.mp4"])
    assert ContentRepository(load_config()).study_tasks() == []


def test_study_tasks(media_present):
    cfg = load_config()
    assert cfg.task("duplo_task_a") == TaskConfig(decider="rules", visible=True)
    assert cfg.task("duplo_task_b") == TaskConfig(decider="llm", visible=True)
    assert not cfg.gamification.on_at_start
    repo = ContentRepository(cfg)
    assert [(p.stem, d) for p, _, d in repo.study_tasks()] == [("duplo_task_a", "rules"), ("duplo_task_b", "llm")]
    cfg.tasks["duplo_task_b"].visible = False                                               # hidden, not deleted
    assert [p.stem for p, *_ in repo.study_tasks()] == ["duplo_task_a"]
    assert [e.path.stem for e in repo.list_sets()] == ["duplo_task_a", "duplo_task_b"]


@pytest.mark.parametrize("decider", ["rules", "llm"])
def test_the_task_chooses_the_engine(session, tmp_path, decider, monkeypatch):  # noqa: F811
    cfg = make_cfg(tmp_path)
    cfg.tasks = {BASE.id: TaskConfig(decider=decider)}
    monkeypatch.delitem(CONFIG, "decider")
    ctl, win, _ = session(ScriptedLLM(), via_form=True, cfg=cfg)
    assert ctl.uses_llm == (decider == "llm")
    from tests.test_full_loop import wait_until
    wait_until(lambda: ctl.llm_ready or decider == "rules")
    fill_intake(win, "TASK001")
    win.intake.btn_start.click()
    assert ctl.state == State.PLAYING and ctl.decider == decider
    assert read_json(ctl.logger.dir / "session.json")["decider"] == decider
    assert (ctl.logger.dir / "rule_engine.json").is_file()                # the thresholds used are kept


def test_preflight(qapp, media_present):
    cfg = load_config()
    tasks = ContentRepository(cfg).study_tasks()
    box = SessionConfigBox(lambda _name: ScriptedSource(), lambda: tasks, cfg.camera)
    assert [box.task_combo.itemText(i) for i in range(2)] == ["Duplo Task A  ·  Rule engine", "Duplo Task B  ·  LLM"]
    box.task_combo.setCurrentIndex(1)
    box._fill_tasks()                                                     # keeps the choice
    assert box.config()["task"][1].id == "duplo_task_b"
    tasks.clear()
    box._fill_tasks()
    assert not box.start_btn.isEnabled()                                  # nothing to build
    assert "decider" not in box.config() and box.config()["gamification"] is False
    assert box.config()["camera"] == "off" and isinstance(box.camera, NoCamera)
    assert box.config()["gaze_source_name"] == "mouse" and box.gaze_combo.currentText() == "Mouse"
    box.stop_source()
    box.stop_camera()


@pytest.fixture
def cfg(tmp_path):
    c = load_config()
    c.paths.rule_engine = tmp_path / "rule_engine.json"
    c.paths.prompts = tmp_path / "prompts"
    shutil.copy(PROJECT_ROOT / "data/rules/rule_engine.json", c.paths.rule_engine)
    shutil.copytree(PROJECT_ROOT / "data/prompts", c.paths.prompts)
    return c


def test_rule_values_can_be_edited(qapp, cfg):
    before = load_rule_config(cfg.paths.rule_engine)
    ed = RulesEditor(cfg)
    assert ed.values() == before and not ed.btn_save.isEnabled()
    assert ed.fields["features.time_tolerance"].text() == "± 10 %"
    ed.fields["features.time_tolerance"].setValue(15)
    ed.fields["repair.clean_runs_after_down"].setValue(5)
    ed.btn_save.click()
    after = load_rule_config(cfg.paths.rule_engine)
    assert after.features.time_tolerance == 0.15 and after.repair.clean_runs_after_down == 5
    assert after.note == before.note and after.stable_runs_needed == before.stable_runs_needed
    ed.fields["stable_runs_needed"].setValue(9)                    # typed, not saved
    ed.set_locked(True)
    assert ed.values() == after                                    # a session shows what it uses
    assert not any(f.isEnabled() for f in ed.fields.values()) and not ed.btn_save.isEnabled()
    ed.set_locked(False)
    assert ed.values().stable_runs_needed == 9 and ed.btn_save.isEnabled()


def test_every_threshold_is_shown():
    def leaves(d, prefix=""):
        for k, v in d.items():
            yield from leaves(v, f"{prefix}{k}.") if isinstance(v, dict) else [prefix + k]
    shown = {row[0] for _, _, rows in CARDS.values() for row in rows}
    assert shown == set(leaves(RuleConfig().model_dump())) - {"version", "draft", "note"}


def test_prompt_can_be_edited_but_not_broken(qapp, cfg):
    ed = LLMEditor(cfg)
    ed.prompt.setPlainText("no data here")
    assert "$features" in ed.save()
    ed.reload()
    ed.prompt.appendPlainText("One more line.")
    assert ed.save() is None
    assert (cfg.paths.prompts / "advice.txt").read_text(encoding="utf-8").rstrip().endswith("One more line.")


def test_action_table_matches_the_safety_limits():
    table = dict(action_table(RuleConfig()))
    assert table["first"] == table["top"] == table["error_once"] == table["after_down"] == ["none"]
    assert table["clean"] == ["none", "merge"] and table["error_again"] == ["none", "repair", "down"]
    assert table["error_repaired"] == ["none", "down"]


def test_rule_numbers_are_readable(qapp, cfg):
    """The theme once squeezed the numbers to a width of 1 pixel."""
    from gaze_app.ui.style import cockpit_stylesheet
    ed = RulesEditor(cfg)
    ed.setStyleSheet(cockpit_stylesheet())
    ed.show()
    for f in ed.fields.values():
        assert f.lineEdit().width() >= f.fontMetrics().horizontalAdvance(f.text())
    ed.close()
