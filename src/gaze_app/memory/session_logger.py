"""Session logging: one folder per participant session, append-only JSONL files.

sessions/<participant_id>_<YYYYmmdd_HHMMSS>/
    session.json        session metadata (participant, intake answers, condition, sources, start)
    config.yaml         copy of the config used (AOI rectangles etc.)
    rule_engine.json    copy of the thresholds used
    gaze.jsonl          every GazeSample
    events.jsonl        step events (kind=step) and controller state transitions (kind=state)
    decisions.jsonl     applied decisions of the study group's decider
    observations.jsonl  observer verification per step (correct / error)
    verifications.jsonl camera checks (a reviewed check is written again with `reviewed` set)
    advice.jsonl        answers of both engines after every repetition (features + decision)
    photos/             board photos taken after every step
    llm_calls.jsonl     every LLM call: full prompt, raw response, validation
    summaries.json      all RunSummaries (rewritten after every run)
    survey.json         post-session questionnaires ({"surveys": [...]}, one record per questionnaire)
    versions/           every instruction set version used
"""
from __future__ import annotations

import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from pydantic import BaseModel

from gaze_app.common import clock
from gaze_app.common.clock import wall_now
from gaze_app.common.files import write_json_atomic, write_text_atomic
from gaze_app.entities import (
    DecisionRecord, GazeSample, InstructionSet, LLMCallRecord, ObservationRecord, RunSummary, SessionMeta,
    StateTransitionRecord, StepEvent, SurveyRecord, VerificationRecord,
)

_JSONL_FILES = ("gaze.jsonl", "events.jsonl", "decisions.jsonl", "llm_calls.jsonl", "observations.jsonl",
                "verifications.jsonl", "advice.jsonl")
# still written after close: reviews of camera checks, and LLM answers (shadow advice) that arrive
# after the session has ended
_LATE_FILES = ("observations.jsonl", "verifications.jsonl", "advice.jsonl", "llm_calls.jsonl")
PARTICIPANT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FLUSH_INTERVAL_S = 1.0
log = logging.getLogger(__name__)


class SessionLogger:
    def __init__(self, sessions_root: Path, meta: SessionMeta, copies: Iterable[Path] = (),
                 on_error: Callable[[str], None] = lambda _message: None) -> None:
        """copies: settings files kept with the recording.
        on_error: called when a file cannot be written (disk full, folder removed). Writing never
        raises during a session, so the participant can go on; the researcher sees the message."""
        self._on_error = on_error
        if not PARTICIPANT_ID_RE.match(meta.participant_id):
            raise ValueError("participant_id may only contain letters, digits, '_' and '-'")
        stamp = meta.started_at.strftime("%Y%m%d_%H%M%S")
        self.dir = Path(sessions_root) / f"{meta.participant_id}_{stamp}"
        self.dir.mkdir(parents=True, exist_ok=False)
        (self.dir / "versions").mkdir()
        write_text_atomic(self.dir / "session.json", meta.model_dump_json(indent=2))
        for f in copies:
            if Path(f).is_file():
                shutil.copyfile(f, self.dir / Path(f).name)
        self._files = {n: open(self.dir / n, "a", encoding="utf-8", buffering=1 << 16) for n in _JSONL_FILES}
        self._last_flush = time.monotonic()
        self._closed = False

    # --- writers --------------------------------------------------------------------
    def log_gaze(self, s: GazeSample) -> None:
        self._write("gaze.jsonl", s)

    def log_step_event(self, e: StepEvent) -> None:
        self._write("events.jsonl", e)

    def log_state(self, from_state: str, to_state: str, detail: Optional[dict[str, Any]] = None) -> None:
        rec = StateTransitionRecord(t=clock.now(), wall_time=wall_now(),
                                    from_state=from_state, to_state=to_state, detail=detail)
        self._write("events.jsonl", rec, flush=True)  # state changes are rare and important

    def log_decision(self, rec: DecisionRecord) -> None:
        self._write("decisions.jsonl", rec, flush=True)

    def log_llm_call(self, rec: LLMCallRecord) -> None:
        self._write("llm_calls.jsonl", rec, flush=True)

    def log_observation(self, rec: ObservationRecord) -> None:
        self._write("observations.jsonl", rec, flush=True)

    def log_verification(self, rec: VerificationRecord) -> None:
        self._write("verifications.jsonl", rec, flush=True)

    def log_advice(self, rec: BaseModel) -> None:
        self._write("advice.jsonl", rec, flush=True)

    def write_summaries(self, summaries: list[RunSummary]) -> None:
        """Rewrite summaries.json with the full run history (atomic replace). Also after close: a
        camera check reviewed after the session changes the error counts."""
        if self._closed and not self.dir.is_dir():
            return
        self._safely(lambda: write_json_atomic(self.dir / "summaries.json",
                                               [s.model_dump(mode="json") for s in summaries]))

    def write_surveys(self, records: list[SurveyRecord]) -> None:
        self._safely(lambda: write_json_atomic(self.dir / "survey.json",
                                               {"surveys": [r.model_dump(mode="json") for r in records]}))

    def save_version(self, iset: InstructionSet) -> None:
        """Save an instruction set version once (versions/v<level>.json)."""
        path = self.dir / "versions" / f"v{iset.version_level:02d}.json"
        if not path.exists():
            self._safely(lambda: write_text_atomic(path, iset.model_dump_json(indent=2)))

    def _safely(self, write: Callable[[], Any]) -> None:
        try:
            write()
        except OSError as exc:
            log.error("session data could not be written: %s", exc)
            self._on_error(str(exc))

    # --- housekeeping -----------------------------------------------------------------
    @property
    def closed(self) -> bool:
        return self._closed

    def flush(self) -> None:
        if self._closed:
            return
        for f in self._files.values():
            f.flush()
        self._last_flush = time.monotonic()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for f in self._files.values():
            try:
                f.close()
            except OSError:
                pass

    def _write(self, name: str, model: BaseModel, flush: bool = False) -> None:
        self._safely(lambda: self._append(name, model, flush))

    def _append(self, name: str, model: BaseModel, flush: bool) -> None:
        if self._closed:
            # reviews and late LLM answers are appended; session data (gaze, events) is not
            if name in _LATE_FILES and self.dir.is_dir():
                with open(self.dir / name, "a", encoding="utf-8") as f:
                    f.write(model.model_dump_json() + "\n")
            return
        self._files[name].write(model.model_dump_json() + "\n")
        if flush or time.monotonic() - self._last_flush > FLUSH_INTERVAL_S:
            self.flush()

