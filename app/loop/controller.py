"""Session loop state machine.

    SETUP (intake P0) -> PLAYING (repetition N)
      -> SAVED (P3) -> FEEDBACK (P4-A difficulty + compaction, P4-B elements)
           no change requested            -> PLAYING (repetition N+1)
           change requested -> ANALYSING (LLM call 1: plan) -> GENERATING (LLM call 2: new steps)
             -> CHANGE_NOTICE (what changed; the new version is already active) -> PLAYING (repetition N+1)
    End (researcher, or max repetitions): SURVEY (post questionnaire) -> COMPLETE -> ENDED

Decider "rules" / "llm" (rule-based vs. LLM-based study): no feedback screens. After SAVED the
chosen decider's answer for this repetition is applied automatically:
    SAVED -> ANALYSING (wait for the decider, at least analysing_min_display_s)
          -> change: CHANGE_NOTICE (the new version is active) -> PLAYING
          -> keep:   PLAYING (same version)
Changes on the fixed ladder (app/loop/ladder.py): merge (next level, or a repair undone), repair
(only the steps with recent errors one level more detailed) and down (whole level one step more
detailed). Both groups see the same instructions; the other engine still runs as shadow advice.
Invalid or failed decisions keep the version (logged).

The eye tracker is calibrated in Gazepoint Control before the session; the app does not calibrate.
Shadow advice: after every repetition the rule engine and the LLM each record whether they would
adapt now (advice.jsonl). It never changes the flow; it is data for rule-based vs. LLM comparison.
Every run is a regular repetition, so `run` and `repetition` are equal.
Observer verification (Workspace): correct / error per step; feeds the streak and the metrics.
LLM calls run in a QThread while the waiting screen is shown. Every transition, decision,
observation, check and LLM call is logged.
"""
from __future__ import annotations

import itertools
import logging
import time
import traceback
from enum import Enum
from typing import Any, Callable, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QThread, QTimer, Signal, Slot

from app import clock
from app.advice.features import build_features, run_point_from_summary
from app.advice.levels import ladder_features
from app.advice.llm_advice import advice_job, load_reference, rules_record
from app.advice.rules import load_rule_config
from app.config import DEFAULT_CONFIG_PATH, AppConfig
from app.core.repository import ContentRepository
from app.gaze.source import GazeSource
from app.i18n import t
from app.llm.client import LLMClient, LLMError
from app.loop.ladder import AUTO_DECIDERS, level_version, make_ladder
from app.llm.prompts import PromptTemplates, build_analysis_prompt, build_generation_prompt
from app.llm.validate import (
    check_request, fallback_plan, structure_key, target_settings, validate_analysis, validate_generation,
)
from app.models.advice import AdviceRecord
from app.models import (
    AnalysisResult, DecisionRecord, GazeSample, InstructionSet, InstructionSettings, LLMCallRecord,
    ObservationRecord, ParticipantRequest, RunSummary, SessionMeta, StepEvent, SurveyRecord, ValidationOutcome,
    VerificationRecord,
)
from app.pipeline.aoi import AoiMap
from app.pipeline.logger import SessionLogger, wall_now
from app.pipeline.preprocess import PreprocessError
from app.pipeline.summary import SummaryHistory, apply_verdicts, build_run_summary
from app.pipeline.verdicts import VerdictBook
from app.camera.source import CameraSource, NoCamera, make_camera
from app.ui.changes import describe_change
from app.vision.clients import make_vision_client
from app.vision.service import VerificationService
from app.vision.verify import CheckJob, verification_job
from app.ui.participant_window import ParticipantWindow
from app.ui.setup_screen import SetupChoice

log = logging.getLogger(__name__)


class State(str, Enum):
    SETUP = "SETUP"
    PLAYING = "PLAYING"
    SAVED = "SAVED"
    FEEDBACK = "FEEDBACK"
    ANALYSING = "ANALYSING"
    GENERATING = "GENERATING"
    CHANGE_NOTICE = "CHANGE_NOTICE"
    SURVEY = "SURVEY"
    COMPLETE = "COMPLETE"
    ENDED = "ENDED"


LLMFactory = Callable[[str], LLMClient]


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


# --- jobs (run in the worker thread; pure: no controller state is modified) ---------------------

def _call_llm(client: LLMClient, call: str, prompt: str, schema: dict, payload: dict
              ) -> tuple[Optional[str], Optional[str], float]:
    t0 = time.perf_counter()
    try:
        raw = client.complete_json(call, prompt, schema, payload)  # type: ignore[arg-type]
        return raw, None, time.perf_counter() - t0
    except LLMError as exc:
        return None, str(exc), time.perf_counter() - t0
    except Exception as exc:  # provider SDK bugs etc.
        return None, f"{exc.__class__.__name__}: {exc}", time.perf_counter() - t0


def analysis_job(client: LLMClient, templates: PromptTemplates, rules: str, condition: str, base: InstructionSet,
                 current: InstructionSet, summaries: list[RunSummary], request: ParticipantRequest,
                 previous_requests: list[dict[str, Any]], run: int) -> dict[str, Any]:
    prompt, schema, payload = build_analysis_prompt(templates, rules, condition, base, current, summaries,
                                                    request, previous_requests)
    raw, err, latency = _call_llm(client, "analysis", prompt, schema, payload)
    if err is None:
        result, outcome = validate_analysis(raw, current.settings, request, base.n_steps)
    else:
        result, outcome = None, ValidationOutcome(ok=False, errors=[f"LLM call failed: {err}"])
    fallback = result is None
    if fallback:
        result = fallback_plan(current.settings, request, "; ".join(outcome.errors))
        outcome = outcome.model_copy(update={"warnings": outcome.warnings + ["fallback plan used"]})
    record = LLMCallRecord(t=clock.now(), wall_time=wall_now(), call="analysis", client=client.name,
                           prompt=prompt, raw_response=raw, validation=outcome, error=err,
                           latency_s=round(latency, 3), run=run)
    return {"record": record, "result": result, "fallback": fallback}


def generation_job(client: LLMClient, templates: PromptTemplates, base: InstructionSet, target: InstructionSettings,
                   keep_detailed: list[int], request: ParticipantRequest, version_level: int, max_retries: int,
                   max_chars: int, descriptions: dict[str, str], run: int) -> dict[str, Any]:
    records: list[LLMCallRecord] = []
    prompt, schema, payload = build_generation_prompt(templates, base, target, keep_detailed, request, max_chars,
                                                      descriptions)
    for attempt in range(1, max_retries + 2):
        raw, err, latency = _call_llm(client, "generation", prompt, schema, payload)
        if err is None:
            new, outcome = validate_generation(raw, base, target, keep_detailed, version_level, max_chars)
        else:
            new, outcome = None, ValidationOutcome(ok=False, errors=[f"LLM call failed: {err}"])
        records.append(LLMCallRecord(t=clock.now(), wall_time=wall_now(), call="generation",
                                     client=client.name, attempt=attempt, prompt=prompt, raw_response=raw,
                                     validation=outcome, error=err, latency_s=round(latency, 3), run=run))
        if new is not None:
            return {"set": new, "records": records}
    return {"set": None, "records": records}


class SessionController(QObject):
    ended = Signal()
    started = Signal()                 # intake submitted, session folder exists
    state_changed = Signal(str)
    summary_added = Signal(object)     # RunSummary
    llm_call_added = Signal(object)    # LLMCallRecord
    decision_added = Signal(object)    # DecisionRecord
    version_added = Signal(object)     # InstructionSet
    observation_added = Signal(object)  # ObservationRecord
    feedback_updated = Signal(object)   # dict: participant feedback + status
    streak_changed = Signal(int)
    summary_updated = Signal(object)       # RunSummary changed after the run (late camera verdict)
    verification_added = Signal(object)    # VerificationRecord (camera check finished)
    verification_updated = Signal(object)  # VerificationRecord after the observer's review
    advice_added = Signal(object)          # AdviceRecord (rule engine at once, LLM when its call returns)

    def __init__(self, cfg: AppConfig, window: ParticipantWindow, llm_factory: LLMFactory,
                 repo: Optional[ContentRepository] = None, parent: QObject | None = None,
                 vision_factory: Optional[Callable[[str], Any]] = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.repo = repo or ContentRepository(cfg)
        self.templates = PromptTemplates(cfg.resolve(cfg.paths.prompts))
        self.window = window
        self.player = window.player
        self.llm_factory = llm_factory
        self.state = State.SETUP
        self.logger: Optional[SessionLogger] = None
        self.source: Optional[GazeSource] = None
        self.llm: Optional[LLMClient] = None
        self.config: dict[str, Any] = {}
        self.choice: Optional[SetupChoice] = None
        self.base_set: Optional[InstructionSet] = None
        self.current_set: Optional[InstructionSet] = None
        self.run = 0
        self.repetition = 0
        self.runs_since_feedback = 0
        self.streak = 0
        self.aoi_map = AoiMap.from_config(cfg)
        self.history = SummaryHistory()
        self.versions: list[InstructionSet] = []
        self.llm_calls: list[LLMCallRecord] = []
        self.decisions: list[DecisionRecord] = []
        self.observations: list[ObservationRecord] = []
        self.previous_requests: list[dict[str, Any]] = []
        self.request: Optional[ParticipantRequest] = None
        self.plan: Optional[AnalysisResult] = None
        self.target: Optional[InstructionSettings] = None
        self.feedback: dict[str, Any] = {}
        self.survey_done = False
        self.surveys: list[SurveyRecord] = []        # every finished questionnaire
        self._survey_queue: list = []                # questionnaires still to show
        self._run_samples: list[GazeSample] = []
        self._run_events: list[StepEvent] = []
        # camera check
        self.vision_factory = vision_factory or (lambda name: make_vision_client(name, cfg))
        self.camera: CameraSource = NoCamera()
        self.checker = None                       # vision client (None = off)
        self.checker_service: Optional[VerificationService] = None
        self.verdicts = VerdictBook()
        self.verifications: dict[int, VerificationRecord] = {}
        self._photo_jobs: dict[int, CheckJob] = {}
        self._photo_ids = itertools.count(1)
        # shadow advice (rule engine vs. LLM)
        self.advice: list[AdviceRecord] = []
        self._advice_pending = 0
        # decider rules / llm: fixed level ladder, current level, decision being waited for
        self.ladder: list[InstructionSet] = []
        self.ladder_source = ""                   # "premade" (data/ladders) or "built" (in code)
        self.level_index = 0
        self._level_versions: dict[tuple[int, tuple[int, ...]], InstructionSet] = {}   # (level, split) -> version
        self._decide_run: Optional[int] = None
        self._decide_after = 0.0
        # gamification points (awarded once per step and run, so Back + Next cannot farm points)
        self.points = 0
        self.run_points = 0
        self._awarded: set[tuple[int, int, str]] = set()
        self._tasks: dict[int, tuple[_Task, Callable[[Any, Optional[str]], None], float]] = {}
        self._task_ids = itertools.count(1)

        self.player.step_event.connect(self._on_step_event)
        self.player.repetition_finished.connect(self._on_run_finished)
        window.end_requested.connect(self.force_end)
        window.intake.submitted.connect(self._on_intake)
        window.saved.continue_clicked.connect(self._on_saved_continue)
        window.assess.finished.connect(self._on_feedback)
        window.change_notice.continue_clicked.connect(self._on_change_continue)
        window.survey.finished.connect(self._on_survey)

    # --- lifecycle ---------------------------------------------------------------------------
    @property
    def condition(self) -> str:
        return self.choice.condition if self.choice else str(self.config.get("condition", "gaze"))

    @property
    def decider(self) -> str:
        """participant (feedback requests) | rules | llm (automatic level changes)."""
        return self.choice.decider if self.choice else str(self.config.get("decider", "participant"))

    @property
    def auto(self) -> bool:
        return self.decider in AUTO_DECIDERS

    @property
    def run_label(self) -> str:
        return t("player.repetition", n=self.repetition)

    def begin(self, config: dict[str, Any], source: GazeSource, camera: Optional[CameraSource] = None) -> None:
        """Experimenter pressed "Start session": create the LLM clients, show the intake form."""
        self.llm = self.llm_factory(str(config["llm_client"]))   # may raise (e.g. missing API key)
        self.checker = self.vision_factory(str(config.get("checker", "off")))   # may raise as well
        if camera is None:
            cam_cfg = self.cfg.camera.model_copy(update={"device_index": int(config.get("camera_device",
                                                                                     self.cfg.camera.device_index))})
            camera = make_camera(str(config.get("camera", "off")), cam_cfg)
        self._set_camera(camera)
        self.config = dict(config)
        self.source = source
        source.setParent(self)
        source.sample.connect(self._on_sample)
        self.window.intake.reset()
        self.window.show_page(self.window.intake)

    def _on_intake(self, pid: str, answers: dict, path, iset: InstructionSet) -> None:
        if self.state != State.SETUP:
            return
        keys = ("condition", "gaze_source_name", "llm_client", "gamification", "decider")
        choice = SetupChoice(participant_id=pid, instruction_set_path=path, instruction_set=iset,
                             questionnaire=answers, **{k: self.config[k] for k in keys if k in self.config})
        try:
            self.start_session(choice, self.source)
        except FileExistsError:
            self.window.intake.set_error(t("intake.err_id_exists"))
        except Exception as exc:  # noqa: BLE001 - shown to the participant, logged for the researcher
            log.exception("session start failed")
            self.window.intake.set_error(t("intake.err_start", error=exc))

    def start_session(self, choice: SetupChoice, source: GazeSource) -> None:
        if self.llm is None:
            self.llm = self.llm_factory(choice.llm_client)
        base = choice.instruction_set
        if not choice.gamification:  # start without guide / badges (experimenter setting)
            base = base.model_copy(update={"settings": InstructionSettings(hidden_elements=["gamification"])})
        ladder: list[InstructionSet] = []
        ladder_src = ""
        if choice.decider in AUTO_DECIDERS:   # built before the session folder exists (may raise)
            descriptions = {p: i.description for p, i in self.repo.catalog().by_path().items()}
            ladder, ladder_src = make_ladder(base, self.templates, self.cfg.llm.max_text_chars, descriptions,
                                         self.cfg.resolve(self.cfg.paths.ladders))
        meta = SessionMeta(
            participant_id=choice.participant_id, condition=choice.condition, decider=choice.decider,
            gaze_source=choice.gaze_source_name, llm_client=choice.llm_client,
            instruction_set_file=choice.instruction_set_path.name, questionnaire=choice.questionnaire,
            gamification_at_start=choice.gamification, app_version=self.cfg.app.version, started_at=wall_now(),
        )
        self.logger = SessionLogger(self.cfg.resolve(self.cfg.paths.sessions), meta, DEFAULT_CONFIG_PATH)
        self.choice = choice
        if self.source is not source:
            self.source = source
            source.setParent(self)
            source.sample.connect(self._on_sample)
        source.sample.connect(self.logger.log_gaze)
        self.base_set = base
        self.ladder, self.level_index, self.ladder_source = ladder, 0, ladder_src
        self._level_versions = {(k, ()): v for k, v in enumerate(ladder)}
        self._set_version(base)
        if not isinstance(self.camera, NoCamera):
            self.checker_service = VerificationService(self.checker, self.templates, self.cfg.verification.threshold,
                                                       self.cfg.verification.max_image_px, self)
            self.checker_service.finished.connect(self._on_verification)
            self.checker_service.crashed.connect(lambda jid, msg: self._log_error("verification", f"{jid}: {msg}"))
        self.started.emit()
        self._start_run(detail={"decider": choice.decider, "ladder_source": ladder_src,
                                "ladder_steps": [v.n_steps for v in ladder]} if ladder else None)

    def end_session(self) -> None:
        """Experimenter ends the session: final questionnaire first (if enabled), then finish."""
        if self.state in (State.ENDED,):
            return
        if self.state in (State.SURVEY, State.COMPLETE) or self.choice is None:
            self._finish()
            return
        queue = [s for s in (self.repo.survey(sid) for sid in self.cfg.post_survey.surveys) if s is not None] \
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
        if (self.checks_pending > 0 or self._advice_pending > 0) and time.monotonic() < deadline:
            QTimer.singleShot(200, lambda: self._close_when_checks_done(deadline))
            return
        self._close_now()

    def _close_now(self) -> None:
        self.camera.stop()
        if self.checker_service is not None:
            self.checker_service.shutdown()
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
        while (self._tasks or self._advice_pending > 0 or self.checks_pending > 0) and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        QCoreApplication.processEvents()
        self._close_now()              # logs advice calls / camera checks still unfinished

    def wait_for_tasks(self, timeout_ms: int) -> None:
        """Called on application exit: let running LLM calls finish (bounded)."""
        for task, _, _ in list(self._tasks.values()):
            task.wait(timeout_ms)
        if self.checker_service is not None:
            self.checker_service.wait_idle(timeout_ms / 1000)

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
            self._run_advice(run)
        self.runs_since_feedback += 1
        if self.runs_since_feedback < self.cfg.loop.feedback_every_n_repetitions:
            self._start_run()
            return
        self.runs_since_feedback = 0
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

    # --- shadow advice ------------------------------------------------------------------------
    def _run_advice(self, run: int) -> None:
        """Rule engine now, LLM in the background; both only logged (never change the flow)."""
        adv = self.cfg.advice
        use_rules = adv.rules or self.decider == "rules"      # the deciding engine always runs
        use_llm = adv.llm or self.decider == "llm"
        if not (use_rules or use_llm):
            return
        try:
            rule_cfg = load_rule_config(self.cfg.resolve(self.cfg.paths.rule_engine))
            points = [run_point_from_summary(s) for s in self.history.all()]
            features = build_features(points, self.condition, rule_cfg.features)
            if self.ladder:   # level ladder: per-step errors, repair candidates, ladder position
                features.update(ladder_features(self.history.all(), self.current_set, self.level_index, self.ladder,
                                                rule_cfg.repair, rule_cfg.max_errors_last_run))
        except Exception as exc:  # noqa: BLE001 - advice must never disturb the session
            self._log_error("advice", f"run {run}: {exc}")
            return
        if use_rules:
            self._add_advice(rules_record(run, features, rule_cfg))
        if use_llm and self.llm is not None:
            ref = load_reference(self.cfg.resolve(self.cfg.paths.reference))
            args = (self.llm, self.templates, features, ref, adv.reference_group, rule_cfg, run)
            self._advice_pending += 1
            self._run_task(lambda: advice_job(*args), self._advice_done)

    def _advice_done(self, res: Optional[dict], error: Optional[str]) -> None:
        self._advice_pending = max(0, self._advice_pending - 1)
        if error is None and res is not None:
            self._add_llm_record(res["call"])
            self._add_advice(res["record"])
        else:
            self._log_error("advice", error or "no result")
        if self.auto:
            self._try_decide()     # the LLM decider's answer may be what the waiting screen waits for

    def _add_advice(self, rec: AdviceRecord) -> None:
        self.advice.append(rec)
        if self.logger is not None:
            self.logger.log_advice(rec)
        self.advice_added.emit(rec)

    # --- observer verification ---------------------------------------------------------------
    def observe(self, verdict: str) -> Optional[ObservationRecord]:
        """Experimenter verification of the current step ('correct' | 'error')."""
        if self.state != State.PLAYING or verdict not in ("correct", "error") or not self.player.is_active:
            return None
        return self._apply_verdict(self.run, self.player.current, verdict, "observer")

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
        self.observation_added.emit(rec)
        return rec

    # --- camera check ------------------------------------------------------------------------
    def _set_camera(self, camera: CameraSource) -> None:
        self.camera = camera
        camera.setParent(self)
        camera.captured.connect(self._on_photo)
        camera.failed.connect(self._on_photo_failed)
        camera.start()

    def _take_photo(self, run: int, step_index: int) -> None:
        """Called on every step end: photograph the board (asynchronous, never blocks the player)."""
        if isinstance(self.camera, NoCamera) or self.logger is None or self.current_set is None:
            return
        step = self.current_set.steps[step_index]
        jid = next(self._photo_ids)
        rel = f"photos/run{run:03d}_step{step_index + 1:02d}_{jid:04d}.jpg"
        ref = self.repo.media_file(step.reference_image) if step.reference_image else None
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
        self._on_verification(VerificationRecord(
            id=jid, t=clock.now(), wall_time=wall_now(), run=job.run, step_index=job.step_index, covers=job.covers,
            photo="", reference=job.reference_rel, client=getattr(self.checker, "name", "off"),
            needs_review=True, error=f"camera: {message}"[:1000]))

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

    # --- feedback (P3 / P4) --------------------------------------------------------------------
    def _on_saved_continue(self) -> None:
        if self.state != State.SAVED:
            return
        if self.auto:
            self._auto_decide()
            return
        self._transition(State.FEEDBACK, {"repetition": self.repetition})
        self.window.assess.start(self.current_set.settings, self.cfg.feedback.difficulty_options)
        self.window.show_page(self.window.assess)

    def _on_feedback(self, request: ParticipantRequest) -> None:
        if self.state != State.FEEDBACK:
            return
        detail = request.model_dump(mode="json")
        self.feedback = {**detail, "repetition": self.repetition, "status": "pending"}
        if request.is_empty:
            self._decision("continue", self.current_set.version_level, None, detail)
            self._set_feedback_status("no change")
            self._start_run(detail={"after": "continue"})
            return
        self._decision("request", self.current_set.version_level, None, detail)
        problems = check_request(self.current_set.settings, request)
        if problems:  # the feedback UI prevents this; guard anyway
            self._log_error("request", "; ".join(problems))
            self._set_feedback_status("invalid")
            self._start_run(detail={"after": "invalid_request"})
            return
        self.request = request
        self.previous_requests.append({"repetition": self.repetition, "request": detail,
                                       "target_settings": None, "decision": "pending"})
        self._set_feedback_status("processing")
        self._transition(State.ANALYSING, {"request": detail})
        self.window.analysing.show_analysing(self.condition)
        self.window.show_page(self.window.analysing)
        rules = self.repo.rules().render()
        summaries = self.history.last(self.cfg.loop.history_k)
        history = [dict(p) for p in self.previous_requests[:-1]]
        args = (self.llm, self.templates, rules, self.condition, self.base_set, self.current_set, summaries,
                request, history, self.run)
        self._run_task(lambda: analysis_job(*args), self._analysis_done, self.cfg.loop.analysing_min_display_s)

    def _analysis_done(self, res: Optional[dict], error: Optional[str]) -> None:
        if self.state != State.ANALYSING:
            return  # session ended meanwhile
        if error is not None or res is None:  # unexpected worker crash
            self._log_error("analysis", error or "no result")
            plan = fallback_plan(self.current_set.settings, self.request, "worker error")
        else:
            self._add_llm_record(res["record"])
            plan = res["result"]
        self.plan = plan
        self.target = target_settings(self.current_set.settings, self.request, plan.target_merge_level)
        self.previous_requests[-1]["target_settings"] = self.target.model_dump(mode="json")
        new_level = max(v.version_level for v in self.versions) + 1
        if self.target.merge_level == self.current_set.settings.merge_level:
            self._apply_change(self.current_set.model_copy(update={"settings": self.target,
                                                                    "version_level": new_level}), [])
        elif self.target.merge_level == 0:
            self._apply_change(self.base_set.model_copy(update={"settings": self.target,
                                                                 "version_level": new_level}), [])
        else:
            self._transition(State.GENERATING, {"target_settings": self.target.model_dump(mode="json"),
                                                "keep_detailed_steps": plan.keep_detailed_steps})
            self.window.analysing.show_generating()
            descriptions = {p: i.description for p, i in self.repo.catalog().by_path().items()}
            args = (self.llm, self.templates, self.base_set, self.target, plan.keep_detailed_steps, self.request,
                    new_level, self.cfg.llm.generation_max_retries, self.cfg.llm.max_text_chars, descriptions,
                    self.run)
            self._run_task(lambda: generation_job(*args), self._generation_done, 0.0)

    def _generation_done(self, res: Optional[dict], error: Optional[str]) -> None:
        if self.state != State.GENERATING:
            return
        for rec in (res or {}).get("records", []):
            self._add_llm_record(rec)
        new: Optional[InstructionSet] = (res or {}).get("set")
        if error is not None or new is None:
            self._log_error("generation", error or "no valid instruction set after retry")
            self.previous_requests[-1]["decision"] = "generation_failed"
            self._set_feedback_status("failed")
            self.window.analysing.show_notice(t("analysing.failed_title"), t("analysing.failed_text"))
            QTimer.singleShot(int(self.cfg.loop.notice_display_s * 1000),
                              lambda: self._start_run(detail={"after": "generation_failed"})
                              if self.state == State.GENERATING else None)
            return
        self._apply_change(new, (res or {}).get("records", []))

    def _apply_change(self, new: InstructionSet, records: list) -> None:
        """The participant asked for this change: it is applied right away and the notice only
        says what changed (no trial run, nothing to accept)."""
        # reuse an identical earlier version (e.g. going back to a layout used before)
        key = structure_key(new)
        new = next((v for v in self.versions if structure_key(v) == key), new)
        old = self.current_set
        items = describe_change(old.settings, new.settings)
        texts_changed = (len(new.steps) != len(old.steps)
                         or any(s.text != b.text for s, b in zip(new.steps, old.steps)))
        if records and texts_changed:
            items.append(t("changes.texts"))
        level_up = None
        if self._gamified(new) and new.settings.merge_level > old.settings.merge_level:
            level_up = t("change_notice.level_up", level=t(f"player.level.{new.settings.merge_level}"))
        self._decision("applied", old.version_level, new.version_level)
        self.previous_requests[-1]["decision"] = "applied"
        self._set_feedback_status("applied")
        self._set_version(new)
        self._transition(State.CHANGE_NOTICE, {"version": new.version_level,
                                               "settings": new.settings.model_dump(mode="json")})
        self.window.change_notice.show_notice(self.plan.participant_message, items or [t("changes.none")], level_up)
        self.window.show_page(self.window.change_notice)

    def _on_change_continue(self) -> None:
        if self.state == State.CHANGE_NOTICE:
            self._start_run(detail={"after": "applied"})

    # --- automatic level changes (decider rules / llm) -------------------------------------------
    def _auto_decide(self) -> None:
        """Waiting screen until the decider's answer for this repetition is there (rules: at once)."""
        self._decide_run = self.run
        self._decide_after = time.monotonic() + self.cfg.loop.analysing_min_display_s
        self._transition(State.ANALYSING, {"decider": self.decider, "run": self.run, "level": self.level_index})
        self.window.analysing.show_analysing(self.condition, auto=True)
        self.window.show_page(self.window.analysing)
        self._try_decide()

    def _decider_record(self, run: int) -> Optional[AdviceRecord]:
        return next((a for a in reversed(self.advice) if a.run == run and a.engine == self.decider), None)

    def _try_decide(self) -> None:
        if self.state != State.ANALYSING or self._decide_run is None:
            return
        rec = self._decider_record(self._decide_run)
        if rec is None and self.decider == "llm" and self._advice_pending > 0:
            QTimer.singleShot(100, self._try_decide)          # LLM call still running
            return
        remaining = self._decide_after - time.monotonic()
        if remaining > 0:                                     # same minimum waiting time in both groups
            QTimer.singleShot(int(remaining * 1000) + 1, self._try_decide)
            return
        run, self._decide_run = self._decide_run, None
        self._apply_auto(run, rec)

    def _target(self, action: str, rec: AdviceRecord) -> Optional[tuple[int, tuple[int, ...]]]:
        """(level, split steps 0-based) the action leads to, or None if it changes nothing."""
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
                  "split_steps": [i + 1 for i in old.settings.split_steps]}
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
        message = {"repair": "change_notice.repair_message", "down": "change_notice.down_message"}.get(
            res.action, "change_notice.auto_message")
        self._set_version(new)
        self._transition(State.CHANGE_NOTICE, {"version": new.version_level, "level": level, "action": res.action,
                                               "decider": self.decider,
                                               "settings": new.settings.model_dump(mode="json")})
        self.window.change_notice.show_notice(t(message), items or [t("changes.none")], level_up, auto=True)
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
    def _set_feedback_status(self, status: str) -> None:
        if self.feedback:
            self.feedback["status"] = status
            self.feedback_updated.emit(dict(self.feedback))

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

    def _log_error(self, where: str, message: str) -> None:
        log.warning("%s: %s", where, message)
        if self.logger is not None:
            self.logger.log_state(self.state.value, self.state.value, {"error": where, "message": message[-2000:]})

    def _transition(self, to: State, detail: Optional[dict] = None) -> None:
        if self.logger is not None:
            self.logger.log_state(self.state.value, to.value, detail)
        self.state = to
        self.state_changed.emit(to.value)

    def _run_task(self, fn: Callable[[], Any], on_done: Callable[[Any, Optional[str]], None],
                  min_display_s: float = 0.0) -> None:
        tid = next(self._task_ids)
        task = _Task(tid, fn, self)
        task.done.connect(self._task_done)
        task.finished.connect(task.deleteLater)  # 'finished' is delivered after 'done'
        self._tasks[tid] = (task, on_done, time.monotonic() + min_display_s)
        task.start()

    @Slot(int, object, object)
    def _task_done(self, tid: int, result: Any, error: Optional[str]) -> None:
        entry = self._tasks.pop(tid, None)
        if entry is None:
            return
        _, on_done, not_before = entry
        delay_ms = max(0, int((not_before - time.monotonic()) * 1000))
        QTimer.singleShot(delay_ms, lambda: on_done(result, error))
