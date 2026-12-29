"""Background queue for camera checks: one worker thread, jobs processed in order.

Sequential on purpose: steps finish every few seconds, vision calls take 1-5 s, and a single
worker never exceeds API rate limits or overloads a local model. The participant never waits;
results arrive via finished(VerificationRecord) in the GUI thread.
"""
from __future__ import annotations

import queue
import time
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from gaze_app.entities.ports import ImageLoader, Prompts, VisionClient
from gaze_app.nodes.step_check import CheckJob, verification_job

_STOP = object()
_ending: list[QThread] = []      # workers that still finish their last check (a running QThread must not be deleted)


class _Worker(QThread):
    done = Signal(int, object)     # job id, record (None = crashed)

    def __init__(self, service: "VerificationService") -> None:
        super().__init__()
        self.service = service

    def run(self) -> None:
        s = self.service
        while True:
            job = s._queue.get()
            if job is _STOP:
                return
            try:
                rec = verification_job(s.client, s.templates, job, s.threshold, s.max_px, s.load_image)
            except Exception as exc:  # noqa: BLE001 - last line of defence, the worker must survive
                rec = None
                s.crashed.emit(job.id, f"{exc.__class__.__name__}: {exc}")
            self.done.emit(job.id, rec)


class VerificationService(QObject):
    finished = Signal(object)      # VerificationRecord
    crashed = Signal(int, str)     # job id, message

    def __init__(self, client: Optional[VisionClient], templates: Prompts, threshold: float,
                 max_px: int, load_image: ImageLoader, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.client, self.templates, self.threshold, self.max_px = client, templates, threshold, max_px
        self.load_image = load_image
        self._queue: "queue.Queue[object]" = queue.Queue()
        self._open: dict[int, CheckJob] = {}      # submitted, not finished
        self._worker = _Worker(self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    @property
    def pending(self) -> int:
        """Jobs submitted but not finished yet."""
        return len(self._open)

    def submit(self, job: CheckJob) -> None:
        self._open[job.id] = job
        self._queue.put(job)

    def _on_done(self, job_id: int, rec) -> None:
        if self._open.pop(job_id, None) is not None and rec is not None:
            self.finished.emit(rec)

    def wait_idle(self, timeout_s: float) -> bool:
        """Block until all jobs are done (used only at application exit)."""
        from PySide6.QtCore import QCoreApplication
        deadline = time.monotonic() + timeout_s
        while self.pending > 0 and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.02)
        return self.pending == 0

    def shutdown(self, timeout_ms: int = 3000) -> list[CheckJob]:
        """Stop now; returns the jobs that were not checked. The worker ends after the check it is busy
        with, so the queue of this session never slows down the next one."""
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
        self._queue.put(_STOP)
        unchecked = list(self._open.values())
        self._open.clear()
        _ending[:] = [w for w in _ending if w.isRunning()]
        if not self._worker.wait(timeout_ms):
            _ending.append(self._worker)
        return unchecked
