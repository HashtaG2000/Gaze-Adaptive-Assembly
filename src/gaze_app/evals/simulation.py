"""Simulated participants use the real app (all windows, no hardware) in both study groups.

The same ten people (data/simulation/personas.json) take part once with the rule engine and once
with the LLM: intake form, every step with gaze and "Next"/"Back", observer verdicts in the
Workspace, waiting screen, change notices, questionnaires, study export. Only the clock is moved
forward, so a repetition of 150 s takes a second. Random numbers belong to (person, repetition,
step), so both groups meet the same luck.

It tests the app and the deciders. Simulated people follow a formula: this is NOT evidence about
real participants and nothing for the results chapter of the thesis.

Usage (project root):
    .venv\\Scripts\\python scripts\\simulate_study.py --decider rules --no-shadow     (fast, no LLM)
    .venv\\Scripts\\python scripts\\simulate_study.py --decider llm                   (needs Ollama)
    .venv\\Scripts\\python scripts\\simulate_study.py --report exports\\simulation\\<stamp>
Output: exports/simulation/<stamp>/<decider>/ (sessions, XLSX export, runs.json) and report.md / runs.csv.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import statistics as st
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg*=false")

from pydantic import BaseModel, ConfigDict, Field  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from gaze_app.bootstrap import make_controller  # noqa: E402
from gaze_app.common import clock  # noqa: E402
from gaze_app.common.files import read_json  # noqa: E402
from gaze_app.common.paths import PROJECT_ROOT  # noqa: E402
from gaze_app.devices.awake import keep_awake  # noqa: E402
from gaze_app.devices.gaze_source import GazeSource  # noqa: E402
from gaze_app.entities import CONTENT_ELEMENTS, GazeSample  # noqa: E402
from gaze_app.entities.settings import AppConfig  # noqa: E402
from gaze_app.memory.archive import load_session, participant_exists  # noqa: E402
from gaze_app.memory.config_store import load_config  # noqa: E402
from gaze_app.memory.repository import ContentRepository  # noqa: E402
from gaze_app.memory.study_export import export_study  # noqa: E402
from gaze_app.nodes.features import run_point_from_summary  # noqa: E402
from gaze_app.nodes.ladder import DECIDERS  # noqa: E402
from gaze_app.ui.gui_gc import GuiGarbageCollector  # noqa: E402
from gaze_app.ui.participant_window import ParticipantWindow  # noqa: E402
from gaze_app.ui.workspace import Workspace  # noqa: E402
from gaze_app.workflows.session import SessionController, State  # noqa: E402

PERSONAS = PROJECT_ROOT / "data/simulation/personas.json"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Persona(_Strict):
    """One simulated person. Times and shares follow the curves of the earlier study."""
    name: str
    pace: float = Field(gt=0)               # time once learned, as a multiple of the MTM time
    first_factor: float = Field(ge=1)       # first repetition / learned time
    learning: float = Field(gt=0)           # speed of learning (exponential)
    time_noise: float = Field(ge=0)         # random variation of a repetition (0.04 = 4 %)
    slip_every: int = Field(ge=0)           # every n-th repetition is clearly slower (0 = never)
    gaze_first: float                       # % of the time on text + image + video, first repetition
    gaze_learned: float                     # ... once learned
    invalid: float = Field(ge=0, le=100)    # % samples without eyes
    back: float = Field(ge=0, le=1)         # chance of "Back" at a step
    error: float = Field(ge=0, le=1)        # base chance of an error at a step
    hard_steps: int = Field(ge=0)           # this many random steps go wrong when shown combined
    detail_helps: bool                      # the detailed version of a hard step solves the problem


class Model(_Strict):
    """Assumptions shared by all simulated people."""
    level_time: list[float]                 # time factor per level (less to read)
    level_bump: float                       # extra time in the first repetition on a new level ...
    level_bump_unlearned: float             # ... plus this much if moved up before it was learned
    level_gaze_pts: float                   # more looking at a new level (percentage points)
    gaze_noise_pts: float                   # random variation of the gaze share
    error_learned: float                    # factor on `error`: always
    error_unlearned: float                  # ... while still learning
    error_moved_early: float                # ... on a compact level reached too early
    hard_step_error: float                  # chance of an error at a hard step shown combined
    hard_step_practice: float               # factor on that chance per repetition with details
    gaze_hz: int
    visit_s: float                          # length of one look
    button_pct: float                       # % looks at the buttons
    observer_late: float                    # chance that the last verdict comes after "Next"


class Simulation(_Strict):
    note: str
    repetitions: int = Field(ge=1)
    seed: int
    learned_change: float                   # learned = true time changes by less than this
    model: Model
    personas: list[Persona]


class Clock:
    """Real clock plus skipped time."""
    def __init__(self) -> None:
        self._real, self.skipped = clock.now, 0.0
        clock.now = self.now

    def now(self) -> float:
        return self._real() + self.skipped

    def skip_to(self, t: float) -> None:
        self.skipped += max(0.0, t - self.now())


class SimGaze(GazeSource):
    name = "mock"

    def start(self) -> None:
        self._set_connected(True)

    def stop(self) -> None:
        self._set_connected(False)

    def look(self, t: float, xy: Optional[tuple[float, float]]) -> None:
        x, y = xy or (None, None)
        self._emit_sample(GazeSample(t=t, x_norm=x, y_norm=y, valid=xy is not None))


def wait(cond: Callable[[], bool], timeout_s: float, what: str) -> None:
    if cond():
        return
    loop, tick = QEventLoop(), QTimer()
    end = time.monotonic() + timeout_s
    tick.timeout.connect(lambda: loop.quit() if cond() or time.monotonic() > end else None)
    tick.start(10)
    loop.exec()
    tick.stop()
    if not cond():
        raise TimeoutError(f"stuck: {what}")


class Person:
    """Behaviour of one persona in one session."""

    def __init__(self, sim: Simulation, index: int, base_steps: int, mtm_s: float, cfg: AppConfig) -> None:
        self.p, self.m, self.sim = sim.personas[index], sim.model, sim
        self.key, self.mtm_s, self.cfg = f"{sim.seed}|{index}", mtm_s, cfg
        self.hard = set(self.rng("hard").sample(range(base_steps), self.p.hard_steps))
        self.practice = {b: 0 for b in self.hard}
        self.level, self.moved_at, self.unlearned_at_move = 0, 0, 0.0

    def rng(self, *what: Any) -> random.Random:
        return random.Random("|".join([self.key, *map(str, what)]))

    def unlearned(self, rep: int) -> float:
        return math.exp(-self.p.learning * (rep - 1))

    def true_time(self, rep: int) -> float:
        """Expected time of a repetition on the first level, without random variation."""
        return self.mtm_s * self.p.pace * (1 + (self.p.first_factor - 1) * self.unlearned(rep))

    @property
    def learned_rep(self) -> int:
        """First repetition whose true time hardly differs from the one before."""
        rep = 2
        while 1 - self.true_time(rep) / self.true_time(rep - 1) > self.sim.learned_change:
            rep += 1
        return rep

    def plan(self, rep: int, iset) -> dict[str, Any]:
        """Time, gaze share, errors and Back presses of the next repetition."""
        p, m, level = self.p, self.m, iset.settings.merge_level
        if level != self.level:
            up = level > self.level
            self.level, self.moved_at = level, rep
            self.unlearned_at_move = self.unlearned(rep - 1) if up else 0.0
        u, since = self.unlearned(rep), rep - self.moved_at
        bump = 0.0
        if level and self.moved_at:
            bump = (m.level_bump + m.level_bump_unlearned * self.unlearned_at_move) * math.exp(-p.learning * since)
        r = self.rng(rep, "run")
        total = self.true_time(rep) * m.level_time[level] * (1 + bump) * math.exp(r.gauss(0, p.time_noise))
        if p.slip_every and rep % p.slip_every == 0:
            total *= 1.3
        gaze = p.gaze_learned + (p.gaze_first - p.gaze_learned) * u + r.gauss(0, m.gaze_noise_pts)
        gaze += m.level_gaze_pts if level and since == 0 else 0
        weights = [s.expected_time_s * math.exp(self.rng(rep, s.covered()[0], "time").gauss(0, 0.15)) for s in iset.steps]
        errors, back = [], []
        chance = p.error * (m.error_learned + m.error_unlearned * u
                            + (m.error_moved_early * self.unlearned_at_move if level else 0))
        for i, s in enumerate(iset.steps):
            wrong = False
            for b in s.covered():
                c = chance
                if b in self.hard and level:
                    if len(s.covered()) > 1:
                        c = m.hard_step_error * m.hard_step_practice ** self.practice[b]
                    elif p.detail_helps:
                        self.practice[b] += 1
                    else:
                        c = m.hard_step_error
                wrong |= self.rng(rep, b, "error").random() < c
            errors.append(wrong)
            back.append(i > 0 and self.rng(rep, s.covered()[0], "back").random() < p.back)
        return {"durations": [total * w / sum(weights) for w in weights], "gaze": min(95.0, max(5.0, gaze)),
                "errors": errors, "back": back}

    def gaze_points(self, rng: random.Random, seconds: float, share: float, has_video: bool):
        """(seconds from start, point or None) of every sample in one step."""
        aoi, W, H = self.cfg.aoi, self.cfg.screen.width, self.cfg.screen.height
        content = {"text": 0.2, "image": 0.45, "video": 0.35} if has_video else {"text": 0.35, "image": 0.65}
        names = [*content, "btn_next", "away"]
        weights = [share * v for v in content.values()] + [self.m.button_pct]
        weights.append(max(0.0, 100 - self.p.invalid - sum(weights)))
        n, xy, left = max(1, round(seconds * self.m.gaze_hz)), (0.5, 1.3), 0
        for k in range(n):
            if left <= 0:
                left = max(1, round(rng.expovariate(1 / (self.m.visit_s * self.m.gaze_hz))))
                name = rng.choices([*names, "invalid"], [*weights, self.p.invalid])[0]
                if name == "invalid":
                    xy = None
                elif name == "away":
                    xy = (0.5, 1.3)
                else:
                    a = aoi[name]
                    xy = ((a.x + a.w * rng.uniform(.1, .9)) / W, (a.y + a.h * rng.uniform(.1, .9)) / H)
            left -= 1
            yield (k + 0.5) / self.m.gaze_hz, xy


def fill_intake(win: ParticipantWindow, rng: random.Random, pid: str) -> None:
    form = win.intake
    QTest.keyClicks(form.pid, pid)
    for q in form.questions:
        if q.group is not None:
            rng.choice(q.group.buttons()).click()
        else:
            QTest.keyClicks(q.edit, str(rng.randint(19, 60)))


def fill_surveys(win: ParticipantWindow, rng: random.Random) -> None:
    s = win.survey
    while win.currentWidget() is s:
        for _, item in s.items:
            rng.choice(item.group.buttons()).click()
        s.btn_next.click()


def play_repetition(ctl: SessionController, win: ParticipantWindow, ws: Workspace, src: SimGaze, clk: Clock,
                    person: Person, rep: int) -> dict[str, Any]:
    iset, player = ctl.current_set, win.player
    plan = person.plan(rep, iset)
    rng = person.rng(rep, "gaze", iset.version_level)
    late = person.rng(rep, "late").random() < person.m.observer_late

    def perform(i: int, seconds: float) -> None:
        start = clk.now()
        for dt, xy in person.gaze_points(rng, seconds, plan["gaze"], bool(iset.steps[i].media_of("video"))):
            src.look(start + dt, xy)
        clk.skip_to(start + seconds)

    for i, seconds in enumerate(plan["durations"]):
        if plan["back"][i]:                                  # looks at the step before once more
            perform(i, seconds * 0.2)
            player.btn_back.click()
            perform(i - 1, seconds * 0.2)
            player.btn_next.click()
            seconds *= 0.6
        perform(i, seconds)
        verdict = ws.live.btn_error if plan["errors"][i] else ws.live.btn_correct
        last = i == iset.n_steps - 1
        if not (last and late):
            verdict.click()
        player.btn_next.click()
        if last and late:
            verdict.click()
    return plan


def simulate(sim: Simulation, index: int, decider: str, cfg: AppConfig, repo: ContentRepository, ws: Workspace,
             clk: Clock) -> dict[str, Any]:
    """One participant from the intake form to the end of the questionnaires."""
    root, pid = cfg.resolve(cfg.paths.sessions), f"SIM{index + 1:04d}"
    sets = repo.usable_sets()
    task = sets[index % len(sets)]
    win = ParticipantWindow(cfg, task, lambda p: participant_exists(root, p), repo.media_dir)
    win.resize(cfg.screen.width, cfg.screen.height)
    win.show()
    ctl = make_controller(cfg, win, repo=repo)
    src = SimGaze()
    src.start()
    base = task[1]
    person = Person(sim, index, base.n_steps, sum(s.expected_time_s for s in base.steps), cfg)
    plans, problem = [], ""
    ctl.begin({"decider": decider, "condition": "gaze", "gaze_source_name": "mock", "gamification": True,
               "llm_client": "ollama" if decider == "llm" or cfg.advice.llm else "mock", "camera": "off", "checker": "off"}, src)
    ws.attach(ctl)
    try:
        fill_intake(win, person.rng("form"), pid)
        if decider == "llm":
            wait(lambda: ctl.llm_ready or bool(ctl.problem), cfg.llm.ollama.load_timeout_s, "LLM start test")
        win.intake.btn_start.click()
        limit = cfg.llm.decision_timeout_s + cfg.loop.analysing_min_display_s + 10
        for rep in range(1, sim.repetitions + 1):
            wait(lambda: ctl.state == State.PLAYING and ctl.repetition == rep, limit, f"start of repetition {rep}")
            plans.append(play_repetition(ctl, win, ws, src, clk, person, rep))
            wait(lambda: ctl.state == State.SAVED, 10, f"repetition {rep} not saved")
            if ctl.uses_llm and decider != "llm":      # a real repetition is longer than the background answer
                wait(lambda: any((r.run, r.engine) == (rep, "llm") for r in ctl.advice), limit * 2, f"shadow answer {rep}")
            if rep == sim.repetitions:
                break
            win.saved.btn.click()
            wait(lambda: ctl.state in (State.CHANGE_NOTICE, State.PLAYING), limit, f"decision {rep}")
            if ctl.state == State.CHANGE_NOTICE:
                win.change_notice.btn_continue.click()
        ctl.end_session()
        fill_surveys(win, person.rng("survey"))
        if ctl.state != State.ENDED:
            raise TimeoutError(f"session did not end (state {ctl.state.value})")
        wait(lambda: ctl.logger.closed, limit + cfg.verification.drain_timeout_s, "files not closed")
    except Exception as exc:  # noqa: BLE001 - reported per run
        problem = f"{exc.__class__.__name__}: {exc}"
        ctl.shutdown(5000)
    folder = ctl.logger.dir if ctl.logger else None
    win.close()
    win.deleteLater()
    # as in the app: the old window and its videos are gone before the next participant's videos load
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return evaluate(folder, person, plans, decider, base.title, problem) | {"participant": pid}


def evaluate(folder: Optional[Path], person: Person, plans: list[dict], decider: str, task: str,
             problem: str) -> dict[str, Any]:
    """Results of one run, read back from the saved files (not from memory)."""
    out: dict[str, Any] = {"persona": person.p.name, "decider": decider, "task": task, "problem": problem,
                           "learned_rep": person.learned_rep, "hard_steps": sorted(b + 1 for b in person.hard)}
    if folder is None:
        return out
    s = load_session(folder)
    runs = s.history.all()
    advice = {(a.run, a.engine): a for a in s.advice}
    applied = {d.detail["run"]: d.detail for d in s.decisions if d.decision == "auto_change"}
    rows, checks = [], []
    for plan, r in zip(plans, runs):
        point = run_point_from_summary(r)
        shares = point.shares or {}
        gaze = sum(shares.get(e, 0.0) for e in CONTENT_ELEMENTS)
        rec = {e: advice.get((r.run, e)) for e in DECIDERS}
        rows.append({
            "rep": r.repetition, "level": r.settings.merge_level, "split": [i + 1 for i in r.settings.split_steps],
            "steps": len(r.steps), "time_s": round(point.total_s, 1), "gaze_pct": round(gaze, 1),
            "errors": point.errors, "back": point.back_presses,
            "applied": (applied.get(r.run) or {}).get("action", "none"),
            **{e: (a.result.action if a.result else "failed") if a else None for e, a in rec.items()},
            **{f"{e}_reason": a.result.reason if a and a.result else "" for e, a in rec.items()},
            "llm_latency_s": rec["llm"].latency_s if rec["llm"] else None,
        })
        # did the app measure what the person did?
        if abs(point.total_s / sum(plan["durations"]) - 1) > 0.05:
            checks.append(f"rep {r.repetition}: time {point.total_s:.0f} s, planned {sum(plan['durations']):.0f} s")
        if point.errors != sum(plan["errors"]):
            checks.append(f"rep {r.repetition}: {point.errors} errors, planned {sum(plan['errors'])}")
        if point.back_presses != sum(plan["back"]):
            checks.append(f"rep {r.repetition}: {point.back_presses} back, planned {sum(plan['back'])}")
    if len(runs) != len(plans) or len(plans) != person.sim.repetitions:
        checks.append(f"{len(runs)} of {person.sim.repetitions} repetitions stored")
    if len(s.surveys) != len(person.cfg.post_survey.surveys):
        checks.append(f"{len(s.surveys)} questionnaires stored")
    ups = [r["rep"] for r in rows if r["applied"] == "merge" and not r["split"]]
    after = [rows[i + 1]["errors"] for i, r in enumerate(rows[:-1]) if r["applied"] == "merge"]
    calls = [c for c in s.llm_calls if c.call == "advice"]
    both = [r for r in rows if r["rules"] and r["llm"]]
    out.update(
        folder=folder.name, rows=rows, checks=checks, first_up=ups[0] if ups else None, ups=len(ups),
        repairs=sum(r["applied"] == "repair" for r in rows), downs=sum(r["applied"] == "down" for r in rows),
        undone=sum(r["applied"] == "merge" and bool(r["split"]) for r in rows),
        final_level=rows[-1]["level"] if rows else None, errors=sum(r["errors"] for r in rows),
        errors_after_up=sum(after), total_s=round(sum(r["time_s"] for r in rows), 1),
        llm_calls=len(calls), llm_retries=sum(c.attempt > 1 for c in calls),
        llm_failed=sum(r["llm"] == "failed" for r in rows), agree=sum(r["rules"] == r["llm"] for r in both),
        compared=len(both), latencies=[r["llm_latency_s"] for r in rows if r["llm_latency_s"] is not None])
    return out


# --- report ---------------------------------------------------------------------------------------

def _delay(r: dict) -> Optional[int]:
    return r["first_up"] - r["learned_rep"] if r.get("first_up") else None


def _mean(values: list, digits: int = 1) -> Any:
    values = [v for v in values if v is not None]
    return round(st.mean(values), digits) if values else "-"


def cumulative(rs: list[dict]) -> dict[str, Any]:
    delays, lat = [_delay(r) for r in rs], [x for r in rs for x in r.get("latencies", [])]
    known = [d for d in delays if d is not None]
    return {
        "participants": len(rs), "stuck or broken sessions": sum(bool(r["problem"]) for r in rs),
        "wrongly stored data": sum(len(r.get("checks", [])) for r in rs),
        "repetitions": sum(len(r.get("rows", [])) for r in rs),
        "moved up at least once": sum(bool(r.get("first_up")) for r in rs),
        "first move up after repetition (mean)": _mean([r.get("first_up") for r in rs]),
        "repetitions after learned (mean)": _mean(delays), "moved up too early": sum(d < 0 for d in known),
        "moved up 3+ repetitions late or never": sum(d is None or d >= 3 for d in delays),
        "all moves up": sum(r.get("ups", 0) for r in rs), "repairs": sum(r.get("repairs", 0) for r in rs),
        "repairs undone": sum(r.get("undone", 0) for r in rs), "moves down": sum(r.get("downs", 0) for r in rs),
        "errors": sum(r.get("errors", 0) for r in rs),
        "errors right after a move up": sum(r.get("errors_after_up", 0) for r in rs),
        "final level (mean)": _mean([r.get("final_level") for r in rs]),
        "assembly time per participant, min (mean)": _mean([r["total_s"] / 60 for r in rs if "total_s" in r]),
        "LLM answers": len(lat), "LLM answers asked twice": sum(r.get("llm_retries", 0) for r in rs),
        "LLM decisions failed": sum(r.get("llm_failed", 0) for r in rs),
        "LLM time, s (median / max)": f"{st.median(lat):.1f} / {max(lat):.1f}" if lat else "-",
        "both engines same action": f"{sum(r.get('agree', 0) for r in rs)}/{sum(r.get('compared', 0) for r in rs)}",
    }


def path_text(r: dict) -> str:
    out = []
    for x in r["rows"]:
        out.append(f"{x['level']}{'*' if x['split'] else ''}{'!' * bool(x['errors'])}")
    return " ".join(out)


def write_report(root: Path) -> Path:
    data = {d: read_json(root / d / "runs.json") for d in DECIDERS if (root / d / "runs.json").is_file()}
    lines = ["# Simulated study runs", "", "Tests the app and the deciders. Simulated people follow a formula; "
             "this is not evidence about real participants.", "",
             "Levels: one number per repetition, `*` = version with single steps in detail, `!` = errors. "
             "Delay = first move up minus the repetition in which the task was learned.", ""]
    for d, rs in data.items():
        lines += [f"## Decider {d}", "", "| Person | Task | Learned | First up | Delay | Levels | Repairs | Down | "
                  "Errors | Same action | Problem |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in rs:
            lines.append(f"| {r['participant']} {r['persona']} | {r['task']} | {r['learned_rep']} | {r.get('first_up') or '-'} | "
                         f"{'-' if _delay(r) is None else _delay(r)} | {path_text(r) if 'rows' in r else '-'} | {r.get('repairs', '-')} | "
                         f"{r.get('downs', '-')} | {r.get('errors', '-')} | {r.get('agree', '-')}/{r.get('compared', '-')} | "
                         f"{r['problem'] or '; '.join(r.get('checks', [])) or '-'} |")
        lines.append("")
    totals = {d: cumulative(rs) for d, rs in data.items()}
    if totals:
        lines += ["## Cumulative", "", "| | " + " | ".join(totals) + " |", "|---" * (len(totals) + 1) + "|"]
        lines += [f"| {k} | " + " | ".join(str(c[k]) for c in totals.values()) + " |" for k in next(iter(totals.values()))]
    lines += ["", "## Every repetition", ""]
    for d, rs in data.items():
        for r in rs:
            lines += [f"### {d}: {r['participant']} {r['persona']}", "", "| Rep | Level | Steps | Time s | Gaze % | Errors | Back "
                      "| Applied | Rules | LLM | Reason of the decider |", "|---|---|---|---|---|---|---|---|---|---|---|"]
            for x in r.get("rows", []):
                lines.append(f"| {x['rep']} | {x['level']}{' split ' + str(x['split']) if x['split'] else ''} | {x['steps']} | "
                             f"{x['time_s']} | {x['gaze_pct']} | {x['errors']} | {x['back']} | {x['applied']} | {x['rules'] or '-'} | "
                             f"{x['llm'] or '-'} | {x[d + '_reason'].replace('|', '/')} |")
            lines.append("")
    path = root / "report.md"
    path.write_text("\n".join(lines), "utf-8")
    with open(root / "runs.csv", "w", newline="", encoding="utf-8") as fh:
        rows = [{"decider": d, "participant": r["participant"], "persona": r["persona"], **x}
                for d, rs in data.items() for r in rs for x in r.get("rows", [])]
        if rows:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return path


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--decider", choices=DECIDERS)
    ap.add_argument("--no-shadow", action="store_true", help="rules group without the LLM's shadow answers")
    ap.add_argument("--persons", type=int, default=None, help="only the first N people")
    ap.add_argument("--out", type=Path, default=None, help="result folder (default: exports/simulation/<stamp>)")
    ap.add_argument("--report", type=Path, default=None, help="only write the report of this result folder")
    a = ap.parse_args(argv)
    if a.report:
        print(write_report(a.report))
        return 0
    if not a.decider:
        ap.error("--decider or --report is needed")
    cfg = load_config()
    root = (a.out or cfg.resolve(cfg.paths.exports) / "simulation" / f"{datetime.now():%Y%m%d_%H%M%S}").resolve()
    out = root / a.decider
    if out.exists():
        ap.error(f"{out} exists already")
    cfg.paths.sessions = out / "sessions"            # never mixed with real participants
    cfg.paths.sessions.mkdir(parents=True)
    if a.no_shadow:
        cfg.advice.llm = False
    sim = Simulation.model_validate(read_json(PERSONAS))
    app = QApplication.instance() or QApplication([])
    GuiGarbageCollector(cfg.app.gc_interval_ms, app)
    keep_awake(True)
    clk, repo = Clock(), ContentRepository(cfg)
    ws = Workspace(cfg, repo)
    ws.show()
    results = []
    for i in range(len(sim.personas))[: a.persons]:
        t0 = time.monotonic()
        r = simulate(sim, i, a.decider, cfg, repo, ws, clk)
        results.append(r)
        (out / "runs.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), "utf-8")
        print(f"{r['participant']} {r['persona']:28} learned {r['learned_rep']} first up {r.get('first_up')} "
              f"levels {path_text(r) if 'rows' in r else '-'}  {time.monotonic() - t0:.0f} s  "
              f"{r['problem']} {'; '.join(r.get('checks', []))}", flush=True)
    ws.close()
    folders = [out / "sessions" / r["folder"] for r in results if "folder" in r]
    xlsx, _, skipped = export_study(folders, out)
    print(f"export: {xlsx} (skipped: {skipped or 'none'})\nreport: {write_report(root)}")
    return int(any(r["problem"] or r.get("checks") for r in results))
