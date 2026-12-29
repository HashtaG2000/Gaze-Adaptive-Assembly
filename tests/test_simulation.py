"""The simulated participants (src/gaze_app/evals/simulation.py): behaviour model and one short real session."""
import json
import shutil

import pytest

from gaze_app.common import clock
from gaze_app.common.files import read_json
from gaze_app.entities import InstructionSet
from gaze_app.memory.repository import ContentRepository
from gaze_app.nodes.ladder import DECIDERS
from tests.test_full_loop import BASE, BASE_PATH, make_cfg
from gaze_app.evals.simulation import PERSONAS, Clock, Person, Simulation, cumulative, simulate, write_report

SIM = Simulation.model_validate(read_json(PERSONAS))


def person(i, cfg):
    return Person(SIM, i, BASE.n_steps, 60.0, cfg)


def test_ten_people_and_both_groups_meet_the_same_luck(tmp_path):
    cfg = make_cfg(tmp_path)
    assert len(SIM.personas) == 10
    for i in range(10):
        a, b = person(i, cfg), person(i, cfg)
        assert a.hard == b.hard and [a.plan(r, BASE) for r in (1, 2, 3)] == [b.plan(r, BASE) for r in (1, 2, 3)]
        assert 2 <= a.learned_rep < SIM.repetitions


def test_hard_steps_go_wrong_when_combined_and_details_help(tmp_path):
    cfg = make_cfg(tmp_path)
    combined = InstructionSet.model_validate({
        **BASE.model_dump(), "settings": {"merge_level": 1},
        "steps": [{**s.model_dump(), "covers": [s.index, s.index + 1]} for s in BASE.steps]})
    single = BASE.model_copy(update={"settings": BASE.settings.model_copy(update={"merge_level": 1})})
    i = next(k for k, p in enumerate(SIM.personas) if p.hard_steps and p.detail_helps)
    p = person(i, cfg)
    p.p = p.p.model_copy(update={"error": 0.0})                               # only the hard steps
    assert sum(any(p.plan(r, combined)["errors"]) for r in range(4, 10)) >= 4
    for r in range(4, 10):
        p.plan(r, single)
    assert not any(any(p.plan(r, combined)["errors"]) for r in range(10, 13))      # practised


@pytest.mark.parametrize("decider", DECIDERS)
def test_a_short_simulated_session_stores_what_the_person_did(qapp, tmp_path, monkeypatch, decider):
    from gaze_app.ui.workspace import Workspace
    from gaze_app.engines.mock_engine import MockLLMClient
    monkeypatch.setattr(clock, "now", clock.now)               # restored after the test
    monkeypatch.setattr("gaze_app.bootstrap.make_llm_client", lambda *_: MockLLMClient())
    cfg = make_cfg(tmp_path / decider / "sessions")
    cfg.paths.sessions.mkdir(parents=True)
    cfg.paths.instruction_sets = tmp_path / "sets"
    cfg.paths.instruction_sets.mkdir()
    shutil.copy(BASE_PATH, cfg.paths.instruction_sets)
    repo = ContentRepository(cfg)
    ws = Workspace(cfg, repo)
    sim = SIM.model_copy(update={"repetitions": 3})
    r = simulate(sim, 4, decider, cfg, repo, ws, Clock())
    ws.close()
    assert r["problem"] == "" and r["checks"] == [] and len(r["rows"]) == 3
    assert cumulative([r])["repetitions"] == 3
    (tmp_path / decider / "runs.json").write_text(json.dumps([r]), "utf-8")
    assert r["persona"] in write_report(tmp_path).read_text("utf-8")
