"""Session loop state machine.

    SETUP (intake P0) -> PLAYING (repetition N) -> SAVED (P3)
      -> ANALYSING (wait for the decider, at least analysing_min_display_s)
           change -> CHANGE_NOTICE (what changed; the new version is already active) -> PLAYING (N+1)
           keep   -> PLAYING (N+1, same version)
    End (researcher, or max repetitions): SURVEY (questionnaires) -> COMPLETE -> ENDED

Decider = "rules" (rule engine) or "llm", fixed per task (config.yaml -> tasks). Changes on the fixed ladder (src/gaze_app/nodes/ladder.py):
merge (next level, or a repair undone), repair (only the steps with recent errors one level more
detailed) and down (whole level one step more detailed). Both groups see the same instructions and
both engines get the same features; the engine that does not decide is only logged (shadow advice).

Safe outcomes - the participant can always go on:
    decision missing, invalid, failed or later than llm.decision_timeout_s -> the version is kept
    camera checks still running      -> the decision waits for them (verification.decision_wait_s)
    verdict changed before the decision is applied -> both engines decide again on the new data
    LLM cannot be used at the start  -> a task decided by the LLM does not start
Every transition, decision, observation, check and LLM call is logged; `problem` is the latest
problem for the researcher (shown in the Workspace).

The eye tracker is calibrated in Gazepoint Control before the session; the app does not calibrate.
Every run is a regular repetition, so `run` and `repetition` are equal.
Observer verification (Workspace): correct / error per step; feeds the streak and the metrics.
LLM calls run in a QThread, so no window ever freezes.
"""
from __future__ import annotations

import itertools
import logging
import time
import traceback
from enum import Enum
from typing import Any, Callable, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QThread, QTimer, Signal, Slot

from gaze_app.common import clock
from gaze_app.common.clock import wall_now
from gaze_app.common.i18n import t
from gaze_app.entities import (
    DecisionRecord, GazeSample, InstructionSet, InstructionSettings, LLMCallRecord, ObservationRecord, RunSummary,
    SessionMeta, StepEvent, SurveyRecord, VerificationRecord,
)
from gaze_app.entities.advice import AdviceRecord
from gaze_app.entities.ports import LLMClient, SessionServices
from gaze_app.entities.session import SetupChoice
from gaze_app.entities.settings import AppConfig
from gaze_app.nodes.aoi_map import AoiMap
from gaze_app.nodes.features import build_features, run_point_from_summary
from gaze_app.nodes.ladder import level_version
from gaze_app.nodes.levels import ladder_features
from gaze_app.nodes.llm_advice import advice_job, rules_record
from gaze_app.nodes.preprocess import PreprocessError
from gaze_app.nodes.rules import RuleConfig
from gaze_app.nodes.step_check import CheckJob, verification_job
from gaze_app.nodes.summary import SummaryHistory, apply_verdicts, build_run_summary
from gaze_app.nodes.verdicts import VerdictBook
from gaze_app.workflows.changes import describe_change
from gaze_app.workflows.check_queue import VerificationService

log = logging.getLogger(__name__)


class State(str, Enum):
    SETUP = "SETUP"
    PLAYING = "PLAYING"
    SAVED = "SAVED"
    ANALYSING = "ANALYSING"
    CHANGE_NOTICE = "CHANGE_NOTICE"
    SURVEY = "SURVEY"
    COMPLETE = "COMPLETE"
    ENDED = "ENDED"


class _Task(QThread):
    """Runs fn() in a background thread; reports (task_id, result, error) via a queued signal."""
    done = Signal(int, object, object)

    def __init__(self, task_id: int, fn: Callable[[], Any], parent: QObject) -> None:
        super().__init__(parent)
        self.task_id, self.fn = task_id, fn

    def run(self) -> None:
        try:
            self.done.emit(self.task_id, self.fn(), None)
        except Exception:  # never let a worker exception vanish
            self.done.emit(self.task_id, None, traceback.format_exc())


class SessionController(QObject):
    ended = Signal()
    started = Signal()                 # intake submitted, session folder exists
    state_changed = Signal(str)
    summary_added = Signal(object)     # RunSummary
    llm_call_added = Signal(object)    # LLMCallRecord
    decision_added = Signal(object)    # DecisionRecord
    version_added = Signal(object)     # InstructionSet
    observation_added = Signal(object)  # ObservationRecord
    problem_changed = Signal(str)       # latest problem for the researcher ("" = none)
    streak_changed = Signal(int)
    summary_updated = Signal(object)       # RunSummary changed after the run (late camera verdict)
    verification_added = Signal(object)    # VerificationRecord (camera check finished)
    verification_updated = Signal(object)  # VerificationRecord after the observer's review
    advice_added = Signal(object)          # AdviceRecord (rule engine at once, LLM when its call returns)

    def __init__(self, cfg: AppConfig, window: Any, services: SessionServices, parent: QObject | None = None) -> None:
        """window: the participant window (ui/participant_window.py). services: see gaze_app/bootstrap.py."""
        super().__init__(parent)
        self.cfg = cfg
        self.services = services
        self.templates = services.prompts
        self.window = window
        self.player = window.player
        self.state = State.SETUP
        self.logger: Optional[Any] = None
        self.source: Optional[Any] = None
        self.llm: Optional[LLMClient] = None
        self.config: dict[str, Any] = {}
        self.choice: Optional[SetupChoice] = None
        self.rule_cfg: Optional[RuleConfig] = None      # thresholds of both deciders, read at the session start
        self.base_set: Optional[InstructionSet] = None
        self.current_set: Optional[InstructionSet] = None
        self.run = 0
        self.repetition = 0
        self.streak = 0
        self.aoi_map = AoiMap.from_config(cfg)
        self.history = SummaryHistory()
        self.versions: list[InstructionSet] = []
        self.llm_calls: list[LLMCallRecord] = []
        self.decisions: list[DecisionRecord] = []
        self.observations: list[ObservationRecord] = []
        self.problem = ""
        self.llm_ready = False                    # test call before the session answered correctly
        self._llm_checking = False
        self.survey_done = False
        self.surveys: list[SurveyRecord] = []        # every finished questionnaire
        self._survey_queue: list = []                # questionnaires still to show
        self._run_samples: list[GazeSample] = []
        self._run_events: list[StepEvent] = []
        # camera check
        self.camera: Any = services.make_camera("off", cfg.camera)
        self.checker = None                       # vision client (None = off)
        self.checker_service: Optional[VerificationService] = None
        self.verdicts = VerdictBook()
        self.verifications: dict[int, VerificationRecord] = {}
        self._photo_jobs: dict[int, CheckJob] = {}
        self._photo_ids = itertools.count(1)
        # answers of both engines; _answers: for the newest data of the current run (engine -> record,
        # None = failed), _advice_token: older answers that are still on the way are ignored
        self.advice: list[AdviceRecord] = []
        self._advice_pending = 0
        self._answers: dict[str, Optional[AdviceRecord]] = {}
        self._advice_token = 0
        self._advice_waiting: Optional[int] = None    # run whose decision waits for camera checks / verdicts
        self._advised_errors: Optional[list] = None   # the errors the last answers are based on
        # fixed level ladder, current level, decision being waited for
        self.ladder: list[InstructionSet] = []
        self.ladder_source = ""                   # "premade" (data/ladders) or "built" (in code)
        self.level_index = 0
        self._level_versions: dict[tuple[int, tuple[int, ...]], InstructionSet] = {}   # (level, split) -> version
        self._decide_run: Optional[int] = None
        self._decide_after = self._decide_until = 0.0
        # gamification points (awarded once per step and run, so Back + Next cannot farm points)
        self.points = 0
        self.run_points = 0
        self._awarded: set[tuple[int, int, str]] = set()
        self._tasks: dict[int, tuple[_Task, Callable[[Any, Optional[str]], None]]] = {}
        self._task_ids = itertools.count(1)

        self.player.step_event.connect(self._on_step_event)
        self.player.repetition_finished.connect(self._on_run_finished)
        window.end_requested.connect(self.force_end)
        window.intake.submitted.connect(self._on_intake)
        window.saved.continue_clicked.connect(self._on_saved_continue)
        window.change_notice.continue_clicked.connect(self._on_change_continue)
        window.survey.finished.connect(self._on_survey)

    # --- lifecycle ---------------------------------------------------------------------------
    @property
    def condition(self) -> str:
        return self.choice.condition if self.choice else str(self.config.get("condition", "gaze"))

    @property
    def decider(self) -> str:
        """The engine that decides: rules | llm ("" before the intake)."""
        return self.choice.decider if self.choice else ""

    def _decider_of(self, iset: InstructionSet) -> str:
        """It belongs to the task; config["decider"] overrides it (simulation: both engines on one task)."""
        return str(self.config.get("decider") or self.cfg.task(iset.id).decider)

    @property
    def uses_llm(self) -> bool:
        deciders = {self.decider} if self.choice else {self._decider_of(self.window.intake.task[1])}
        return self.cfg.advice.llm or "llm" in deciders

    @property
    def run_label(self) -> str:
        return t("player.repetition", n=self.repetition)

    def begin(self, config: dict[str, Any], source: Any, camera: Optional[Any] = None) -> None:
        """Experimenter pressed "Start session": create the clients, show the intake form."""
        self.services.load_rules()                 # a broken rule file is reported now, not to the participant
        self.llm = self.services.make_llm(str(config["llm_client"]))
        self.checker = self.services.make_checker(str(config.get("checker", "off")))
        if camera is None:
            cam_cfg = self.cfg.camera.model_copy(update={"device_index": int(config.get("camera_device",
                                                                                     self.cfg.camera.device_index))})
            camera = self.services.make_camera(str(config.get("camera", "off")), cam_cfg)
        self._set_camera(camera)
        self.config = dict(config)
        self.source = source
        source.setParent(self)
        source.sample.connect(self._on_sample)
        self.window.intake.reset()
        self.window.show_page(self.window.intake)
        self._check_llm()

    def _check_llm(self) -> None:
        """Load and test the model in the background while the participant fills in the form."""
        if self._llm_checking or self.llm_ready or not self.uses_llm or self.state != State.SETUP:
            return
        self._llm_checking = True
        self._run_task(self.llm.prepare, self._llm_checked)

    def _llm_checked(self, _res: Any, error: Optional[str]) -> None:
        self._llm_checking, self.llm_ready = False, error is None
        self._set_problem(t("cockpit.llm_not_ready", error=error.strip().splitlines()[-1].split("LLMError: ")[-1]) if error else "")
        if error:                                            # e.g. Ollama is started later
            QTimer.singleShot(self.cfg.llm.check_retry_s * 1000, self, self._check_llm)

    def _on_intake(self, pid: str, answers: dict, path, iset: InstructionSet) -> None:
        if self.state != State.SETUP:
            return
        decider = self._decider_of(iset)
        if decider == "llm" and not self.llm_ready:          # this task needs a working LLM
            self._check_llm()
            self.window.intake.set_error(t("intake.err_llm"))
            return
        keys = ("condition", "gaze_source_name", "llm_client", "gamification")
        choice = SetupChoice(participant_id=pid, instruction_set_path=path, instruction_set=iset,
                             questionnaire=answers, decider=decider, **{k: self.config[k] for k in keys if k in self.config})
        try:
            self.start_session(choice, self.source)
        except FileExistsError:
            self.window.intake.set_error(t("intake.err_id_exists"))
        except Exception as exc:  # noqa: BLE001 - shown to the participant, logged for the researcher
            log.exception("session start failed")
            self.window.intake.set_error(t("intake.err_start", error=exc))

    def start_session(self, choice: SetupChoice, source: Any) -> None:
        if self.llm is None:
            self.llm = self.services.make_llm(choice.llm_client)
        base = choice.instruction_set
        if not choice.gamification:  # start without guide / badges (experimenter setting)
            base = base.model_copy(update={"settings": InstructionSettings(hidden_elements=["gamification"])})
        # before the session folder exists (may raise)
        ladder, ladder_src = self.services.load_ladder(base)
        rule_cfg = self.services.load_rules()          # one set of thresholds for the whole session
        meta = SessionMeta(
            participant_id=choice.participant_id, condition=choice.condition, decider=choice.decider,
            gaze_source=choice.gaze_source_name, llm_client=choice.llm_client,
            instruction_set_file=choice.instruction_set_path.name, questionnaire=choice.questionnaire,
            gamification_at_start=choice.gamification, app_version=self.cfg.app.version, started_at=wall_now(),
        )
        self.logger = self.services.open_log(meta, lambda message: self._set_problem(t("cockpit.write_failed", error=message)))
        self.choice, self.rule_cfg = choice, rule_cfg
        if self.source is not source:
            self.source = source
            source.setParent(self)
            source.sample.connect(self._on_sample)
        source.sample.connect(self.logger.log_gaze)
        self.base_set = base
        self.ladder, self.level_index, self.ladder_source = ladder, 0, ladder_src
        self._level_versions = {(k, ()): v for k, v in enumerate(ladder)}
        self._set_version(base)
        if self.camera.name != "off":
            self.checker_service = VerificationService(self.checker, self.templates, self.cfg.verification.threshold,
                                                       self.cfg.verification.max_image_px, self.services.load_image, self)
            self.checker_service.finished.connect(self._on_verification)
            self.checker_service.crashed.connect(self._on_check_crashed)
        self.started.emit()
        self._start_run(detail={"decider": choice.decider, "ladder_source": ladder_src,
                                "ladder_steps": [v.n_steps for v in ladder]})

    def end_session(self) -> None:
        """Experimenter ends the session: final questionnaire first (if enabled), then finish."""
        if self.state in (State.ENDED,):
            return
        if self.state in (State.SURVEY, State.COMPLETE) or self.choice is None:
            self._finish()
            return
        queue = [s for s in (self.services.content.survey(sid) for sid in self.cfg.post_survey.surveys) if s is not None] \
            if self.cfg.post_survey.enabled else []
        if not queue or self.survey_done:
            self._finish()
            return
        self.player.stop()
        self._survey_queue = queue
        self._next_survey()

    def _next_survey(self) -> None:
        survey = self._survey_queue[0]
        self._transition(State.SURVEY, {"survey": survey.id})
        self.window.survey.start(survey)
        self.window.show_page(self.window.survey)

    @property
    def survey(self) -> Optional[SurveyRecord]:
        """The SUS record (Analytics shows its score)."""
        return next((r for r in self.surveys if r.survey_id == "sus"), None)

    def force_end(self) -> None:
        """Immediate end (Ctrl+Shift+Q or closing a window): no questionnaire."""
        self._finish()

    def _finish(self) -> None:
        if self.state == State.ENDED:
            return
        completed = self.repetition - (1 if self.player.is_active else 0)
        self.player.stop()
        self._transition(State.ENDED, {"repetitions_completed": max(0, completed), "runs": self.run})
        if self.source is not None:
            self.source.stop()
        self.ended.emit()
        self._close_when_checks_done(time.monotonic() + self.cfg.verification.drain_timeout_s)

    def _close_when_checks_done(self, deadline: float) -> None:
        """Camera checks still running keep the log open (bounded); then everything is closed."""
        if (self.checks_pending > 0 or self._advice_pending > 0 or self._advice_waiting is not None) and time.monotonic() < deadline:
            QTimer.singleShot(200, lambda: self._close_when_checks_done(deadline))
            return
        self._close_now()

    def _close_now(self) -> None:
        self.camera.stop()
        if self.checker_service is not None:
            for job in self.checker_service.shutdown():      # the observer can still decide them
                self._add_unchecked(job, "not checked before the session ended", job.photo_rel)
        if self.logger is not None and not self.logger.closed:
            if self.checks_pending:
                self._log_error("verification", f"{self.checks_pending} camera check(s) unfinished at close")
            if self._advice_pending:   # their answers are still appended to advice.jsonl when they arrive
                self._log_error("advice", f"{self._advice_pending} LLM advice call(s) unfinished at close")
            self.logger.write_summaries(self.history.all())
            self.logger.close()

    def shutdown(self, timeout_ms: int) -> None:
        """Application exit: end the session, let running LLM calls and camera checks finish (bounded),
        log their results, then close the log files. The main event loop has already stopped, so the
        results (queued signals and timers) are delivered here before closing."""
        if self.state != State.ENDED:
            self.force_end()
        self.wait_for_tasks(timeout_ms)
        deadline = time.monotonic() + 3.0
        while (self._tasks or self._advice_waiting is not None or self.checks_pending > 0) and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        QCoreApplication.processEvents()
        self._close_now()              # logs advice calls / camera checks still unfinished

    def wait_for_tasks(self, timeout_ms: int) -> None:
        """Called on application exit: let running LLM calls finish (bounded)."""
        for task, _ in list(self._tasks.values()):
            task.wait(timeout_ms)
        if self.checker_service is not None:
            self.checker_service.wait_idle(min(timeout_ms / 1000, self.cfg.verification.drain_timeout_s))

    # --- runs ---------------------------------------------------------------------------------
    def _start_run(self, detail: Optional[dict] = None) -> None:
        if self.state in (State.ENDED, State.SURVEY, State.COMPLETE):
            return
        max_rep = self.cfg.loop.max_repetitions
        if max_rep is not None and self.repetition >= max_rep:
            self.end_session()
            return
        self.run += 1
        self.repetition += 1
        self.run_points = 0
        self._run_samples.clear()
        self._run_events.clear()
        if self.cfg.gamification.streak_mode == "repetitions":
            self._set_streak(self._back_free_streak())
        self._transition(State.PLAYING,
                         {"run": self.run, "repetition": self.repetition,
                          "version_level": self.current_set.version_level,
                          "settings": self.current_set.settings.model_dump(mode="json"), **(detail or {})})
        self.window.show_page(self.player)
        self.player.load(self.current_set, self.run, run_label=self.run_label, streak=self.streak,
                         points=self.points)

    def _on_sample(self, s: GazeSample) -> None:
        if self.state == State.PLAYING:
            self._run_samples.append(s)
        self.window.overlay.on_sample(s)

    def _on_step_event(self, e: StepEvent) -> None:
        if self.logger is not None:
            self.logger.log_step_event(e)
        self._run_events.append(e)
        if e.event == "end" and self.state == State.PLAYING:
            self._award(e.run, e.step_index, "step", self.cfg.gamification.points_per_step)
            self._take_photo(e.run, e.step_index)

    def _on_run_finished(self, run: int) -> None:
        if self.state != State.PLAYING:
            return
        summary = self._add_summary(run)
        if summary is not None:
            self._advise(run, self.cfg.verification.decision_wait_s)
        else:                                    # no metrics for this run: nobody can decide
            self._answers = {"rules": None, "llm": None}
        self._transition(State.SAVED, {"run": run, "repetition": self.repetition})
        show_time = self.cfg.gamification.show_completion_time and self._gamified(self.current_set)
        duration = summary.totals.total_duration_s if (summary and show_time) else None
        badges = self.run_badges(summary) if self._gamified(self.current_set) else {}
        self.window.saved.show_saved(self.repetition, self.current_set.n_steps, duration, badges)
        self.window.show_page(self.window.saved)

    def _add_summary(self, run: int) -> Optional[RunSummary]:
        try:
            summary = build_run_summary(
                run, self.repetition, self.current_set, list(self._run_samples),
                list(self._run_events), self.aoi_map, self.cfg.preprocess.min_visit_ms, self.verdicts.for_run(run))
        except PreprocessError as exc:
            self._log_error("summary", f"run {run}: {exc}")
            return None
        self.history.add(summary)
        if self.logger is not None:
            self.logger.write_summaries(self.history.all())
        self.summary_added.emit(summary)
        return summary

    # --- the answers of both engines ------------------------------------------------------------
    def _advise(self, run: int, wait_s: float) -> None:
        """Let both engines answer for `run` as soon as its camera checks are done (at most wait_s)."""
        self._answers = {}
        self._advice_token += 1                       # answers for older data no longer count
        waiting, self._advice_waiting = self._advice_waiting is not None, run
        if not waiting:
            self._wait_for_checks(time.monotonic() + wait_s)

    def _wait_for_checks(self, deadline: float) -> None:
        if self.checks_pending > 0 and time.monotonic() < deadline:
            QTimer.singleShot(100, lambda: self._wait_for_checks(deadline))
            return
        run, self._advice_waiting = self._advice_waiting, None
        if run == self.run:                           # the next repetition has not started meanwhile
            self._run_advice(run)

    def _run_advice(self, run: int) -> None:
        """Rule engine now, LLM in the background. A failure here never disturbs the session."""
        self._answers, token = {}, self._advice_token
        try:
            runs = self.history.all()
            rule_cfg = self.rule_cfg
            features = build_features([run_point_from_summary(s) for s in runs], rule_cfg.features)
            features.update(ladder_features(runs, self.current_set, self.level_index, self.ladder, rule_cfg.repair,
                                            rule_cfg.max_errors_last_run))
            self._advised_errors = self._error_steps()
            if self.decider == "rules" or self.cfg.advice.rules:
                self._add_advice(rules_record(run, features, rule_cfg), token)
        except Exception as exc:  # noqa: BLE001 - logged, the version is kept
            self._log_error("advice", f"run {run}: {exc}")
            self._answers = {"rules": None, "llm": None}
            return
        if self.uses_llm and self.llm is not None:
            args = (self.llm, self.templates, features, rule_cfg, run, self.cfg.llm.advice_max_retries)
            self._advice_pending += 1
            self._run_task(lambda: advice_job(*args), lambda res, err: self._advice_done(res, err, token))

    def _advice_done(self, res: Optional[dict], error: Optional[str], token: int) -> None:
        self._advice_pending -= 1
        for call in (res or {}).get("calls", []):
            self._add_llm_record(call)
        if error is None and res is not None:
            self._add_advice(res["record"], token)
        else:
            self._log_error("advice", error or "no result")
            if token == self._advice_token:
                self._answers["llm"] = None
        self._try_decide()     # the waiting screen may wait for this answer

    def _add_advice(self, rec: AdviceRecord, token: int) -> None:
        if token != self._advice_token:
            return                                    # based on data that has changed since (call is logged)
        self._answers[rec.engine] = rec
        self.advice = [a for a in self.advice if (a.run, a.engine) != (rec.run, rec.engine)] + [rec]
        if self.logger is not None:
            self.logger.log_advice(rec)
        if rec.engine == "llm":
            self._set_problem("" if rec.valid else t("cockpit.llm_failed", run=rec.run, error="; ".join(rec.errors)))
        self.advice_added.emit(rec)

    def _error_steps(self) -> list[tuple[int, int]]:
        return [(s.run, m.step_index) for s in self.history.all() for m in s.steps if m.observer_errors]

    # --- observer verification ---------------------------------------------------------------
    def observe(self, verdict: str) -> Optional[ObservationRecord]:
        """Experimenter verification of the current step ('correct' | 'error'). On the "completed"
        screen it means the last step: the participant may be faster than the observer."""
        step = self.observable_step
        if step is None or verdict not in ("correct", "error"):
            return None
        return self._apply_verdict(self.run, step, verdict, "observer")

    @property
    def observable_step(self) -> Optional[int]:
        """The step an observer verdict is stored for now (0-based), or None."""
        if self.state == State.PLAYING and self.player.is_active:
            return self.player.current
        return self.current_set.n_steps - 1 if self.state == State.SAVED else None

    def _apply_verdict(self, run: int, step_index: int, verdict: str, source: str,
                       verification_id: Optional[int] = None) -> Optional[ObservationRecord]:
        """Record a step verdict (observer button, confident camera check or review) and update
        the streak and, if the run is already summarised, its metrics."""
        if not self.verdicts.set(run, step_index, verdict, source):
            return None
        rec = ObservationRecord(t=clock.now(), wall_time=wall_now(), run=run, step_index=step_index,
                                verdict=verdict, source=source, verification_id=verification_id)
        self.observations.append(rec)
        if self.logger is not None:
            self.logger.log_observation(rec)
        if self.cfg.gamification.streak_mode == "observer" and self.state != State.ENDED:
            self._set_streak(self.streak + 1 if verdict == "correct" else 0)
        if verdict == "correct":
            self._award(run, step_index, "correct", self.cfg.gamification.points_correct_bonus)
        summary = self.history.get(run)
        if summary is not None:
            updated = apply_verdicts(summary, self.verdicts.for_run(run))
            self.history.replace(updated)
            if self.logger is not None:
                self.logger.write_summaries(self.history.all())
            self.summary_updated.emit(updated)
            if (run == self.run and self.state in (State.SAVED, State.ANALYSING) and self._advice_waiting is None
                    and self._error_steps() != self._advised_errors):
                self._advice_waiting = run            # collect verdicts that arrive together, then decide again
                self._answers = {}
                self._advice_token += 1
                QTimer.singleShot(self.cfg.loop.verdict_settle_ms, lambda: self._wait_for_checks(time.monotonic()))
        self.observation_added.emit(rec)
        return rec

    # --- camera check ------------------------------------------------------------------------
    def _set_camera(self, camera: Any) -> None:
        self.camera = camera
        camera.setParent(self)
        camera.captured.connect(self._on_photo)
        camera.failed.connect(self._on_photo_failed)
        camera.start()

    def _take_photo(self, run: int, step_index: int) -> None:
        """Called on every step end: photograph the board (asynchronous, never blocks the player)."""
        if self.camera.name == "off" or self.logger is None or self.current_set is None:
            return
        step = self.current_set.steps[step_index]
        jid = next(self._photo_ids)
        rel = f"photos/run{run:03d}_step{step_index + 1:02d}_{jid:04d}.jpg"
        ref = self.services.content.media_file(step.reference_image) if step.reference_image else None
        self._photo_jobs[jid] = CheckJob(
            id=jid, run=run, step_index=step_index, covers=step.covered(), photo=self.logger.dir / rel,
            photo_rel=rel, reference=ref, reference_rel=step.reference_image if ref else None,
            step_text=step.text, part_id=step.part_id, quantity=step.quantity, positions=list(step.position_ids))
        self.camera.capture(jid, self.logger.dir / rel, ref)

    def _on_photo(self, jid: int, _path: str) -> None:
        job = self._photo_jobs.pop(jid, None)
        if job is None:
            return
        if self.checker_service is not None:
            self.checker_service.submit(job)
        else:
            self._on_verification(verification_job(None, self.templates, job, 1.0, 1))

    def _on_photo_failed(self, jid: int, message: str) -> None:
        job = self._photo_jobs.pop(jid, None)
        if job is None:
            return
        self._add_unchecked(job, f"camera: {message}")

    def _add_unchecked(self, job: CheckJob, why: str, photo: str = "") -> None:
        self._on_verification(VerificationRecord(
            id=job.id, t=clock.now(), wall_time=wall_now(), run=job.run, step_index=job.step_index, covers=job.covers,
            photo=photo, reference=job.reference_rel, client=getattr(self.checker, "name", "off"),
            needs_review=True, error=why[:1000]))

    def _on_verification(self, rec: VerificationRecord) -> None:
        self.verifications[rec.id] = rec
        if self.logger is not None:
            self.logger.log_verification(rec)
        self.verification_added.emit(rec)
        if not rec.needs_review and rec.verdict in ("correct", "error"):
            self._apply_verdict(rec.run, rec.step_index, rec.verdict, "camera", rec.id)

    def review(self, verification_id: int, verdict: str) -> Optional[VerificationRecord]:
        """Observer decides (or corrects) a camera check: 'correct' | 'error'."""
        rec = self.verifications.get(verification_id)
        if rec is None or verdict not in ("correct", "error"):
            return None
        rec = rec.model_copy(update={"reviewed": verdict, "needs_review": False})
        self.verifications[verification_id] = rec
        if self.logger is not None:
            self.logger.log_verification(rec)
        self._apply_verdict(rec.run, rec.step_index, verdict, "review", verification_id)
        self.verification_updated.emit(rec)
        return rec

    @property
    def review_queue(self) -> list[VerificationRecord]:
        return [r for r in self.verifications.values() if r.needs_review and r.reviewed is None]

    @property
    def checks_pending(self) -> int:
        return len(self._photo_jobs) + (self.checker_service.pending if self.checker_service else 0)

    # --- decision ------------------------------------------------------------------------------
    def _on_saved_continue(self) -> None:
        """Waiting screen until the decider's answer for this repetition is there."""
        if self.state != State.SAVED:
            return
        now = time.monotonic()
        self._decide_run = self.run
        self._decide_after = now + self.cfg.loop.analysing_min_display_s
        self._decide_until = now + self.cfg.llm.decision_timeout_s
        self._transition(State.ANALYSING, {"decider": self.decider, "run": self.run, "level": self.level_index})
        self.window.show_page(self.window.analysing)
        self._try_decide()

    def _on_change_continue(self) -> None:
        if self.state == State.CHANGE_NOTICE:
            self._start_run(detail={"after": "auto_change"})

    def _try_decide(self) -> None:
        if self.state != State.ANALYSING or self._decide_run is None:
            return
        now = time.monotonic()
        answered = self.decider in self._answers
        if not answered and now < self._decide_until:         # LLM call or camera checks still running
            QTimer.singleShot(100, self._try_decide)
            return
        if now < self._decide_after:                          # same minimum waiting time in both groups
            QTimer.singleShot(int((self._decide_after - now) * 1000) + 1, self._try_decide)
            return
        run, self._decide_run = self._decide_run, None
        if not answered:
            self._advice_token += 1                           # a later answer no longer counts
            self._log_error("decision", f"run {run}: no answer within {self.cfg.llm.decision_timeout_s} s")
            self._set_problem(t("cockpit.decision_timeout", run=run))
        try:
            self._apply_auto(run, self._answers.get(self.decider))
        except Exception as exc:  # noqa: BLE001 - never leave the participant on the waiting screen
            log.exception("decision could not be applied")
            self._log_error("decision", f"run {run}: {exc.__class__.__name__}: {exc}")
            if self.state == State.ANALYSING:
                self._start_run(detail={"after": "decision_error"})

    def _target(self, action: str, rec: AdviceRecord) -> Optional[tuple[int, tuple[int, ...]]]:
        """(level, split steps 0-based) the action leads to, or None if it changes nothing. The
        validation already refuses impossible actions; this is the second line of defence."""
        level, split, top = self.level_index, tuple(self.current_set.settings.split_steps), len(self.ladder) - 1
        if action == "merge":
            return (level, ()) if split else ((level + 1, ()) if level < top else None)
        if action == "down":
            return (level - 1, ()) if level > 0 else None
        if action == "repair" and level > 0 and not split:
            # exactly the steps the decider was shown (computed in code from the stored errors)
            cands = tuple(sorted(i - 1 for i in rec.features.get("repair_candidates") or []))
            return (level, cands) if cands else None
        return None

    def _ladder_version(self, level: int, split: tuple[int, ...]) -> InstructionSet:
        """The version for (level, split): the same object every time (one version number each)."""
        key = (level, split)
        if key not in self._level_versions:
            used = [v.version_level for v in self._level_versions.values()] + [v.version_level for v in self.versions]
            self._level_versions[key] = level_version(self.ladder, level, split, max(used) + 1)
        return self._level_versions[key]

    def _apply_auto(self, run: int, rec: Optional[AdviceRecord]) -> None:
        res = rec.result if rec is not None and rec.valid else None
        old, top = self.current_set, len(self.ladder) - 1
        detail = {"decider": self.decider, "run": run, "valid": bool(rec is not None and rec.valid),
                  "action": res.action if res else None, "confidence": res.confidence if res else None,
                  "reason": res.reason if res else ("; ".join(rec.errors) if rec else "no decision available"),
                  "level": self.level_index, "max_level": top,
                  "split_steps": [i + 1 for i in old.settings.split_steps],
                  "checks_to_review": sum(r.run == run for r in self.review_queue)}
        target = self._target(res.action, rec) if (res is not None and res.adapt_now) else None
        if target is None:
            self._decision("auto_keep", old.version_level, None, detail)
            self._start_run(detail={"after": "auto_keep"})
            return
        level, split = target
        new = self._ladder_version(level, split)
        self.level_index = level
        detail.update(level=level, split_steps=[i + 1 for i in split], n_steps=new.n_steps)
        self._decision("auto_change", old.version_level, new.version_level, detail)
        items = describe_change(old.settings, new.settings)
        level_up = None
        if self._gamified(new) and new.settings.merge_level > old.settings.merge_level:
            level_up = t("change_notice.level_up", level=t(f"player.level.{new.settings.merge_level}"))
        message = {"repair": "change_notice.repair_message", "down": "change_notice.down_message",
                   "merge": "change_notice.merge_message"}[res.action]
        self._set_version(new)
        self._transition(State.CHANGE_NOTICE, {"version": new.version_level, "level": level, "action": res.action,
                                               "decider": self.decider,
                                               "settings": new.settings.model_dump(mode="json")})
        self.window.change_notice.show_notice(t(message), items, level_up)
        self.window.show_page(self.window.change_notice)

    # --- post survey ---------------------------------------------------------------------------
    def _on_survey(self, answers: dict) -> None:
        if self.state != State.SURVEY or not self._survey_queue:
            return
        survey = self._survey_queue.pop(0)
        clean = {k: int(v) for k, v in answers.items() if isinstance(v, int)}
        rec = SurveyRecord(survey_id=survey.id, wall_time=wall_now(), answers=clean, score=survey.score(clean))
        self.surveys.append(rec)
        if self.logger is not None:
            self.logger.write_surveys(self.surveys)
        if self._survey_queue:
            self._next_survey()
            return
        self.survey_done = True
        sus = self.survey
        self._transition(State.COMPLETE, {"surveys": [r.survey_id for r in self.surveys],
                                          "survey_score": sus.score if sus else None})
        self.window.show_page(self.window.complete)
        self._finish()

    # --- gamification ---------------------------------------------------------------------------
    @staticmethod
    def _gamified(iset: Optional[InstructionSet]) -> bool:
        return iset is not None and "gamification" not in iset.settings.hidden_elements

    def _set_streak(self, n: int) -> None:
        old, self.streak = self.streak, max(0, n)
        self.player.set_streak(self.streak)
        self.streak_changed.emit(self.streak)
        if self.streak > old and self.streak in self.cfg.gamification.cheer_streaks:
            self.player.cheer(t("player.cheer", n=self.streak))

    def _award(self, run: int, step_index: int, kind: str, points: int) -> None:
        key = (run, step_index, kind)
        if points <= 0 or key in self._awarded or self.state == State.ENDED:
            return
        self._awarded.add(key)
        self.points += points
        if run == self.run:
            self.run_points += points
        self.player.set_points(self.points, points)

    def run_badges(self, summary: Optional[RunSummary]) -> dict[str, Any]:
        """Achievements of a finished regular run, shown on the "completed" screen."""
        if summary is None:
            return {}
        earlier = [s.totals.total_duration_s for s in self.history.all() if s.run != summary.run]
        best = (self.cfg.gamification.show_personal_best and bool(earlier)
                and summary.totals.total_duration_s < min(earlier))
        correct = sum(m.observer_correct for m in summary.steps)
        return {"personal_best": best, "correct": correct, "points": self.run_points}

    def _back_free_streak(self) -> int:
        n = 0
        for s in reversed(self.history.all()):
            if s.totals.total_back_presses or s.totals.total_observer_errors:
                break
            n += 1
        return n

    # --- helpers ------------------------------------------------------------------------------
    def _set_problem(self, text: str) -> None:
        if text != self.problem:
            self.problem = text
            self.problem_changed.emit(text)

    def _set_version(self, iset: InstructionSet) -> None:
        self.current_set = iset
        if all(v.version_level != iset.version_level for v in self.versions):
            self.versions.append(iset)
            if self.logger is not None:
                self.logger.save_version(iset)
            self.version_added.emit(iset)

    def _decision(self, decision: str, from_v: int, to_v: Optional[int], detail: Optional[dict] = None) -> None:
        rec = DecisionRecord(t=clock.now(), wall_time=wall_now(), run=self.run,
                             decision=decision, from_version=from_v, to_version=to_v, detail=detail)
        self.decisions.append(rec)
        if self.logger is not None:
            self.logger.log_decision(rec)
        self.decision_added.emit(rec)

    def _add_llm_record(self, rec: LLMCallRecord) -> None:
        self.llm_calls.append(rec)
        if self.logger is not None:
            self.logger.log_llm_call(rec)
        self.llm_call_added.emit(rec)

    def _on_check_crashed(self, job_id: int, message: str) -> None:
        self._log_error("verification", f"{job_id}: {message}")

    def _log_error(self, where: str, message: str) -> None:
        log.warning("%s: %s", where, message)
        if self.logger is not None:
            self.logger.log_state(self.state.value, self.state.value, {"error": where, "message": message[-2000:]})

    def _transition(self, to: State, detail: Optional[dict] = None) -> None:
        if self.logger is not None:
            self.logger.log_state(self.state.value, to.value, detail)
        self.state = to
        self.state_changed.emit(to.value)

    def _run_task(self, fn: Callable[[], Any], on_done: Callable[[Any, Optional[str]], None]) -> None:
        tid = next(self._task_ids)
        task = _Task(tid, fn, self)
        task.done.connect(self._task_done)
        task.finished.connect(task.deleteLater)  # 'finished' is delivered after 'done'
        self._tasks[tid] = (task, on_done)
        task.start()

    @Slot(int, object, object)
    def _task_done(self, tid: int, result: Any, error: Optional[str]) -> None:
        entry = self._tasks.pop(tid, None)
        if entry is None:
            return
        entry[1](result, error)
