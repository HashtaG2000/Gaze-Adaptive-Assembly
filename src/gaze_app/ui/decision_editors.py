"""Workspace -> Enrichments: on what basis the two engines decide.

    Rule engine   every threshold (data/rules/rule_engine.json), one card per decision
    LLM           model settings, the facts it gets, the actions it may choose, the prompt

The two icons (same as on the tabs) show which engine uses a value. Both pages are locked while a session runs, so one
session never mixes two settings. Which actions are allowed is asked from the real code
(nodes/rules.py), so the table cannot get out of date.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDoubleSpinBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPlainTextEdit, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from gaze_app.common.i18n import section, t
from gaze_app.entities.settings import AppConfig
from gaze_app.memory.prompt_store import PromptTemplates
from gaze_app.memory.rule_store import load_rule_config, save_rule_config
from gaze_app.nodes.rules import ACTIONS, RuleConfig, action_table
from gaze_app.ui.icons import Chip, icon, pixmap
from gaze_app.ui.style import C
from gaze_app.ui.workspace_widgets import Tile, btn, card, section_label

BOTH, RULES, LLM = ("rules", "llm"), ("rules",), ("llm",)
# card -> (icon, colour, [(value in RuleConfig, text before the number, unit, min, max, step, decimals, used by)])
CARDS: dict[str, tuple[str, str, list[tuple]]] = {
    "up": ("up", "emerald_400", [
        ("min_runs_before_up", "≥", "", 1, 20, 1, 0, BOTH),
        ("max_errors_last_run", "≤", "", 0, 20, 1, 0, BOTH),
        ("features.time_tolerance", "±", " %", 0, 100, 1, 0, BOTH),
        ("stable_runs_needed", "≥", "", 1, 20, 1, 0, RULES),
        ("features.gaze_tolerance_pts", "±", " %", 0, 100, 1, 0, BOTH),
        ("gaze_settled_runs_needed", "≥", "", 1, 20, 1, 0, RULES),
    ]),
    "slow": ("repetition", "blue_400", [
        ("complexity.ratio_ok", ">", " ×", 0.1, 50, 0.5, 1, RULES),
        ("complexity.extra_runs_per_step", "+", "", 0, 20, 1, 0, RULES),
        ("complexity.ratio_step", "", " ×", 0.1, 50, 0.5, 1, RULES),
        ("complexity.max_extra_runs", "≤", "", 0, 20, 1, 0, RULES),
    ]),
    "repair": ("repair", "amber_300", [
        ("repair.error_runs_needed", "≥", "", 1, 20, 1, 0, BOTH),
        ("repair.window_runs", "", "", 1, 20, 1, 0, BOTH),
        ("repair.clean_runs_to_remerge", "≥", "", 1, 20, 1, 0, BOTH),
    ]),
    "down": ("down", "rose_400", [
        ("repair.clean_runs_after_down", "≥", "", 1, 20, 1, 0, BOTH),
    ]),
    "data": ("gaze", "purple_400", [
        ("features.gaze_min_valid_pct", "≥", " %", 0, 100, 5, 0, BOTH),
        ("repair.recent_runs_shown", "", "", 1, 20, 1, 0, LLM),
    ]),
}
PERCENT = {"features.time_tolerance"}            # stored as 0.10, shown as 10 %


def engine_mark(name: str, used: bool) -> QLabel:
    """The icon of the engine's tab, in colour if that engine uses the value."""
    mark = QLabel()
    icon_key, colour = {"rules": ("decision", "purple_400"), "llm": ("sparkle", "blue_400")}[name]
    mark.setPixmap(pixmap(icon_key, C[colour] if used else C["zinc_700"], 15))
    if used:
        mark.setToolTip(t(f"decision.engines.{name}"))
    return mark


def card_title(text: str, icon_key: str, colour: str) -> QHBoxLayout:
    mark = QLabel()
    mark.setPixmap(pixmap(icon_key, C[colour], 16))
    name = QLabel(text)
    name.setObjectName("card_title")
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(mark)
    row.addWidget(name, 1)
    return row


class NumberField(QDoubleSpinBox):
    """A number with its sign and unit; the mouse wheel scrolls the page and never changes a value."""

    def __init__(self, sign: str, unit: str, lo: float, hi: float, step: float, decimals: int) -> None:
        super().__init__()
        self.setDecimals(decimals)
        self.setRange(lo, hi)
        self.setSingleStep(step)
        self.setPrefix(f"{sign} " if sign else "")
        self.setSuffix(unit)
        self.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.setFixedWidth(96)

    def wheelEvent(self, e) -> None:
        e.ignore()


class RulesEditor(QWidget):
    def __init__(self, cfg: AppConfig) -> None:
        super().__init__()
        self.path = cfg.resolve(cfg.paths.rule_engine)
        self.saved = RuleConfig()
        self.fields: dict[str, NumberField] = {}
        self._draft: dict[str, float] = {}
        self._locked = False
        self.btn_save = btn(t("author.save"), "save", "ok")
        self.btn_undo = btn(t("rules.undo"), "refresh")
        self.btn_defaults = btn(t("rules.defaults"), "sliders")
        self.btn_save.clicked.connect(self._save)
        self.btn_undo.clicked.connect(self.reload)
        self.btn_defaults.clicked.connect(self._show_defaults)
        grid = QGridLayout()
        grid.setSpacing(10)
        for key, row, col, rows in (("up", 0, 0, 2), ("slow", 2, 0, 1), ("repair", 0, 1, 1), ("down", 1, 1, 1),
                                    ("data", 2, 1, 1)):
            grid.addWidget(self._card(key), row, col, rows, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_defaults)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_undo)
        buttons.addWidget(self.btn_save)
        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        lay.addLayout(grid)
        lay.addStretch(1)
        lay.addLayout(buttons)
        self.reload()

    def _card(self, key: str) -> QWidget:
        icon_key, colour, rows = CARDS[key]
        w = card()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        lay.addLayout(card_title(t(f"rules.cards.{key}"), icon_key, colour))
        for path, sign, unit, lo, hi, step, decimals, used_by in rows:
            f = self.fields[path] = NumberField(sign, unit, lo, hi, step, decimals)
            f.valueChanged.connect(self._changed)
            line = QHBoxLayout()
            line.setSpacing(10)
            line.addWidget(QLabel(t(f"rules.values.{path.replace('.', '_')}")), 1)
            for engine in BOTH:
                line.addWidget(engine_mark(engine, engine in used_by))
            line.addSpacing(6)
            line.addWidget(f)
            lay.addLayout(line)
        lay.addStretch(1)
        return w

    # --- values ---------------------------------------------------------------------------------
    @staticmethod
    def _get(cfg: RuleConfig, path: str) -> float:
        node: Any = cfg
        for part in path.split("."):
            node = getattr(node, part)
        return node * 100 if path in PERCENT else node

    def _show(self, cfg: RuleConfig) -> None:
        for path, f in self.fields.items():
            f.setValue(self._get(cfg, path))
        self._changed()

    def _show_defaults(self) -> None:
        self._show(RuleConfig())

    def values(self) -> RuleConfig:
        data = self.saved.model_dump()
        for path, f in self.fields.items():
            *parents, last = path.split(".")
            node = data
            for p in parents:
                node = node[p]
            v = round(f.value(), 4)
            node[last] = round(v / 100, 4) if path in PERCENT else v if isinstance(node[last], float) else int(v)
        return RuleConfig.model_validate(data)

    def reload(self) -> None:
        try:
            self.saved = load_rule_config(self.path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, t("author.tabs.rules"), str(exc))
        self._show(self.saved)

    def _changed(self) -> None:
        dirty = any(abs(f.value() - self._get(self.saved, p)) > 1e-6 for p, f in self.fields.items())
        self.btn_save.setEnabled(dirty and not self._locked)
        self.btn_undo.setEnabled(dirty and not self._locked)

    def _save(self) -> None:
        try:
            new = self.values()
            save_rule_config(self.path, new)
        except (ValidationError, OSError) as exc:
            QMessageBox.warning(self, t("author.save"), t("author.invalid", errors=exc))
            return
        self.saved = new
        self._changed()

    def set_locked(self, locked: bool) -> None:
        """While locked the page shows the saved values (= what the session uses); edits come back after it."""
        if locked == self._locked:
            return
        self._locked = locked
        if locked:
            self._draft = {p: f.value() for p, f in self.fields.items()}
            self._show(self.saved)
        else:
            for p, v in self._draft.items():
                self.fields[p].setValue(v)
        for w in (*self.fields.values(), self.btn_defaults):
            w.setEnabled(not locked)
        self._changed()


class LLMEditor(QWidget):
    def __init__(self, cfg: AppConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.prompts = PromptTemplates(cfg.resolve(cfg.paths.prompts))
        self._saved = self._draft = ""
        self._locked = False
        o = cfg.llm.ollama
        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        for key, value in (("model", o.model), ("temperature", f"{o.temperature:g}"),
                           ("time_limit", f"{cfg.llm.decision_timeout_s} s"),
                           ("attempts", str(cfg.llm.advice_max_retries + 1))):
            tile = Tile(t(f"llm_page.{key}"))
            tile.set(value)
            tiles.addWidget(tile, 2 if key == "model" else 1)
        facts = QGridLayout()
        facts.setSpacing(6)
        for i, name in enumerate(section("llm_page.facts").values()):
            facts.addWidget(Chip(name, "neutral", dark=True), i // 4, i % 4)

        situations, names = section("llm_page.situations"), section("decision.actions")
        self.table = QTableWidget(0, 1 + len(ACTIONS))
        self.table.setHorizontalHeaderLabels([t("llm_page.situation"), *(names[a] for a in ACTIONS)])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for key, allowed in action_table(RuleConfig()):
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(situations[key]))
            for c, action in enumerate(ACTIONS, start=1):
                mark = QLabel()
                mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if action in allowed:
                    mark.setPixmap(icon("check", C["emerald_400"]).pixmap(14, 14))
                self.table.setCellWidget(r, c, mark)
        self.table.setSizeAdjustPolicy(QAbstractItemView.SizeAdjustPolicy.AdjustToContents)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.prompt = QPlainTextEdit()
        self.prompt.textChanged.connect(self._changed)
        self.btn_save = btn(t("author.save"), "save", "ok")
        self.btn_undo = btn(t("rules.undo"), "refresh")
        self.btn_save.clicked.connect(self._save)
        self.btn_undo.clicked.connect(self.reload)
        left = QVBoxLayout()
        left.setSpacing(8)
        left.addLayout(tiles)
        left.addSpacing(6)
        left.addWidget(section_label(t("llm_page.input")))
        left.addLayout(facts)
        left.addSpacing(6)
        left.addWidget(section_label(t("llm_page.actions")))
        left.addWidget(self.table)
        left.addStretch(1)
        right = QVBoxLayout()
        right.setSpacing(8)
        right.addWidget(section_label(t("llm_page.prompt")))
        right.addWidget(self.prompt, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.btn_undo)
        buttons.addWidget(self.btn_save)
        right.addLayout(buttons)
        lay = QHBoxLayout(self)
        lay.setSpacing(16)
        lay.addLayout(left, 1)
        lay.addLayout(right, 1)
        self.reload()

    def reload(self) -> None:
        try:
            self._saved = self.prompts.get("advice")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, t("llm_page.prompt"), str(exc))
        self.prompt.setPlainText(self._saved)
        self._changed()

    def _changed(self) -> None:
        dirty = self.prompt.toPlainText() != self._saved
        self.btn_save.setEnabled(dirty and not self._locked)
        self.btn_undo.setEnabled(dirty and not self._locked)

    def save(self) -> Optional[str]:
        """Save the prompt; returns the problem if it was refused."""
        text = self.prompt.toPlainText()
        try:
            self.prompts.save("advice", text)
        except (OSError, ValueError) as exc:
            return str(exc)
        self._saved = text
        self._changed()
        return None

    def _save(self) -> None:
        problem = self.save()
        if problem:
            QMessageBox.warning(self, t("author.save"), t("author.invalid", errors=problem))

    def set_locked(self, locked: bool) -> None:
        """Same as in the rules page."""
        if locked == self._locked:
            return
        self._locked = locked
        if locked:
            self._draft = self.prompt.toPlainText()
        self.prompt.setPlainText(self._saved if locked else self._draft)
        self.prompt.setReadOnly(locked)
        self._changed()
