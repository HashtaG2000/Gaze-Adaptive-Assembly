"""Waiting for the decision after a repetition (participant-facing), the same in both groups."""
from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QVBoxLayout, QWidget

from gaze_app.common.i18n import t
from gaze_app.ui.icons import pixmap
from gaze_app.ui.style import ACCENT, BLUE_200, BLUE_50, ScaledScreen, label


SPINNER_PX = 180      # on the 1920x1080 canvas


class Spinner(QWidget):
    """Rotating arc on a light ring with a small 'thinking' glyph in the centre."""

    _timer: Optional[QTimer] = None      # also valid when Qt hides a widget that is being destroyed

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, e) -> None:
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e) -> None:
        if self._timer is not None:
            self._timer.stop()
        super().hideEvent(e)

    def _tick(self) -> None:
        self._angle = (self._angle + 7) % 360
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        line = w / 15
        ring = QRectF(line, line, w - 2 * line, w - 2 * line)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(BLUE_50))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(BLUE_200), line))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(ACCENT), line, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(ring, int(-self._angle * 16), 90 * 16)
        # pulsing brain icon in the centre ("thinking")
        a = 0.5 + 0.5 * math.sin(math.radians(self._angle * 2))
        px = int(w * 0.36)
        p.setOpacity(0.55 + 0.45 * a)
        c = ring.center()
        p.drawPixmap(int(c.x() - px / 2), int(c.y() - px / 2), self._brain(px))
        p.setOpacity(1.0)
        p.end()

    def _brain(self, px: int):
        if getattr(self, "_brain_px", None) != px:
            self._brain_px, self._brain_pm = px, pixmap("thinking", ACCENT, px)
        return self._brain_pm


class AnalysingScreen(ScaledScreen):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spinner = Spinner()
        self.title = label(t("analysing.title"), "title")
        lay = QVBoxLayout(self)
        lay.addStretch(3)
        lay.addWidget(self.spinner, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(50)
        lay.addWidget(self.title)
        lay.addSpacing(20)
        lay.addStretch(4)

    def rescale(self) -> None:
        super().rescale()
        px = round(SPINNER_PX * self.scale)
        self.spinner.setFixedSize(px, px)
