"""Waiting for the decision after a repetition (participant-facing), the same in both groups."""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QVBoxLayout, QWidget

from app.i18n import t
from app.ui.icons import pixmap
from app.ui.style import ACCENT, BLUE_200, BLUE_50, ScaledScreen, label


class Spinner(QWidget):
    """Rotating arc on a light ring with a small 'thinking' glyph in the centre."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(180, 180)

    def showEvent(self, e) -> None:
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e) -> None:
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self) -> None:
        self._angle = (self._angle + 7) % 360
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        ring = QRectF(12, 12, w - 24, w - 24)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(BLUE_50))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(BLUE_200), 12))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor(ACCENT), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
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
        self.subtitle = label(t("analysing.text"), "muted")
        lay = QVBoxLayout(self)
        lay.addStretch(3)
        lay.addWidget(self.spinner, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(50)
        lay.addWidget(self.title)
        lay.addSpacing(20)
        lay.addWidget(self.subtitle)
        lay.addStretch(4)
