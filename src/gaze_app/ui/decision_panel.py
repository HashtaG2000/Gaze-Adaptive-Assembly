"""Live decision: what was measured in the last repetition and what each engine makes of it.

    Level | Time (±limit) | Gaze (±limit) | Errors | Rule engine | LLM

A measured value is green when it speaks for moving up. The engine that decides has a coloured
frame; the other one only gives its opinion. The full reason is the tooltip (and Visualizations).
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtWidgets import QHBoxLayout, QWidget

from gaze_app.common.i18n import section, t
from gaze_app.entities.advice import AdviceRecord
from gaze_app.ui.style import C
from gaze_app.ui.workspace_widgets import Tile

GOOD, WAIT, BAD = C["emerald_400"], C["amber_300"], C["rose_400"]


def action_text(rec: Optional[AdviceRecord]) -> str:
    if rec is None:
        return "…"
    names = section("decision.actions")
    if rec.result is None:
        return names.get("failed", "failed")
    action, f = rec.result.action, rec.features
    if action == "merge" and f.get("split_steps"):
        action = "unrepair"
    text = names.get(action, action)
    return f"{text} {', '.join(map(str, f['repair_candidates']))}" if action == "repair" else text


class DecisionPanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.level = Tile(t("decision.level"))
        self.time = Tile(t("decision.time"))
        self.gaze = Tile(t("decision.gaze"))
        self.errors = Tile(t("decision.errors"))
        self.engines = {"rules": Tile(t("decision.engines.rules"), "decision"),
                        "llm": Tile(t("decision.engines.llm"), "sparkle")}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        for w in (self.level, self.time, self.gaze, self.errors):
            lay.addWidget(w, 2)
        for w in self.engines.values():
            lay.addWidget(w, 3)
        self.run: Optional[int] = None

    def reset(self, decider: str, both: bool) -> None:
        self.run = None
        for w in (self.level, self.time, self.gaze, self.errors, *self.engines.values()):
            w.set("–")
        self.set_decider(decider, both)

    def set_decider(self, decider: str, both: bool) -> None:
        for name, tile in self.engines.items():
            tile.set_active(name == decider)
            tile.setVisible(both or name == decider)

    def set_level(self, text: str) -> None:
        self.level.set(text)

    def show_advice(self, rec: AdviceRecord) -> None:
        if rec.run != self.run:                 # first answer for this repetition: the other one is on its way
            self.run = rec.run
            for tile in self.engines.values():
                tile.set("…")
        self._facts(rec.features)
        why = rec.result.reason if rec.result else "; ".join(rec.errors)
        action = rec.result.action if rec.result else "failed"
        colour = {"none": None, "merge": GOOD, "failed": BAD}.get(action, WAIT)
        self.engines[rec.engine].set(action_text(rec), colour, why)

    def _facts(self, f: dict[str, Any]) -> None:
        last = f["history"][-1]
        change, gaze = last["change_vs_previous_pct"], last.get("instruction_share_change_pts")
        known = f["time_check"] != "not_available"
        self.time.set(t("decision.time_value", v=f"{change:+.0f}", limit=f"{f['time_tolerance_pct']:g}") if known else "–",
                      (GOOD if f["time_check"] == "stable" else WAIT) if known else None)
        self.gaze.set(t("decision.gaze_value", v=f"{gaze:+.0f}", limit=f"{f['gaze_tolerance_pts']:g}")
                      if gaze is not None else "–",
                      None if gaze is None else GOOD if f["gaze_check"] == "settled" else WAIT)
        self.errors.set(str(f["errors_last_run"]), BAD if f["errors_last_run"] else GOOD)
