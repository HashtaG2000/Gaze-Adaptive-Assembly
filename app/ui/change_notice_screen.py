"""Change notice (participant-facing): the layout change the participant asked for is applied.

Shows the LLM's short message and what changed. There is nothing to accept or try out: the next
repetition simply uses the new layout. One button: "Continue" (continue_clicked).
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.i18n import t
from app.ui.icons import Chip, pixmap
from app.ui.style import ACCENT, ScaledScreen, ScreenHeader, button, divider, label, page_layout


class _ChangeItem(QWidget):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.mark = QLabel()
        self.text = label(text, "body", align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.text, 1)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        px = max(14, self.text.fontMetrics().height())
        self.mark.setPixmap(pixmap("check_circle", ACCENT, px))


class ChangeNoticeScreen(ScaledScreen):
    continue_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.header = ScreenHeader("proposal", "blue")
        self.header.set(t("change_notice.title"), t("change_notice.subtitle"))
        self.message = label("", "msgcard", align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.level_chip = Chip("", "emerald", ["level_up"])
        self.level_chip.hide()
        self.items_box = QVBoxLayout()
        self.items_box.setSpacing(14)
        self.btn_continue = button(t("change_notice.continue") + "  ", "primary", "play", trailing=True)
        self.btn_continue.clicked.connect(self._continue)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.btn_continue)
        chip_row = QHBoxLayout()
        chip_row.addWidget(self.level_chip)
        chip_row.addStretch(1)

        lay = page_layout(self)
        lay.addWidget(self.header)
        lay.addSpacing(30)
        lay.addWidget(self.message)
        lay.addSpacing(16)
        lay.addLayout(chip_row)
        lay.addSpacing(20)
        lay.addWidget(label(t("change_notice.changes_title"), "section", align=Qt.AlignmentFlag.AlignLeft))
        lay.addSpacing(12)
        lay.addLayout(self.items_box)
        lay.addStretch(1)
        lay.addWidget(divider())
        lay.addSpacing(24)
        lay.addLayout(buttons)

    def show_notice(self, message: str, items: list[str], level_up: Optional[str] = None,
                    auto: bool = False) -> None:
        """auto = changed by the decider (rules / llm), not at the participant's request."""
        self.header.set(t("change_notice.title"), t("change_notice.auto_subtitle" if auto else "change_notice.subtitle"))
        self.message.setText(message)
        while self.items_box.count():
            w = self.items_box.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for text in items:
            self.items_box.addWidget(_ChangeItem(text))
        self.level_chip.setText(level_up or "")
        self.level_chip.setVisible(bool(level_up))
        self.btn_continue.setEnabled(True)

    def _continue(self) -> None:
        if self.btn_continue.isEnabled():
            self.btn_continue.setEnabled(False)
            self.continue_clicked.emit()
