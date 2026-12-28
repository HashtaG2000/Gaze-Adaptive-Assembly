"""Garbage collection only in the GUI thread.

Python starts its cycle collector in whatever thread happens to allocate. If that is a worker (LLM
call, camera check) while the window of an earlier session is garbage, Qt objects are destroyed
outside the GUI thread and Windows ends the whole program (heap corruption 0xc0000374).
"""
from __future__ import annotations

import gc

from PySide6.QtCore import QObject, QTimer


class GuiGarbageCollector(QObject):
    """Switches the automatic collector off and does its work from a timer of the GUI thread."""

    def __init__(self, interval_ms: int, parent: QObject) -> None:
        super().__init__(parent)
        gc.disable()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.collect_due)
        self._timer.start(interval_ms)

    @staticmethod
    def collect_due() -> None:
        """Collect the oldest generation that is over Python's own threshold (like the automatic one)."""
        counts, limits = gc.get_count(), gc.get_threshold()
        for gen in (2, 1, 0):
            if counts[gen] > limits[gen]:
                gc.collect(gen)
                return
