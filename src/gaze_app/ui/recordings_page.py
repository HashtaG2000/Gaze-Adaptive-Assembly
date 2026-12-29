"""Workspace -> Recordings: every stored session (newest first), filterable, with details.

Selecting a row shows the session's details and its last board photo; "Open in Visualizations"
loads it (read-only) into the Visualizations page; "Export package" writes CSV + JSON; "Delete"
removes the recording folder with everything in it (after a confirmation). "Study export"
combines every finished recording into one analysis workbook (src/gaze_app/memory/study_export.py).
The running session is marked "live", cannot be deleted and is not part of a study export. The index is cached by file modification time, so
refreshing is cheap.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from gaze_app.common.i18n import items, t
from gaze_app.memory.archive import SessionInfo, delete_session, list_sessions
from gaze_app.memory.study_export import export_study
from gaze_app.ui.workspace_widgets import ImageView, btn, card, export_dir, load_pixmap, plain, section_label

THUMB = QSize(72, 40)


def ago(when: Optional[datetime], now: Optional[datetime] = None) -> str:
    """Relative time like the reference UI: 'just now', '5 minutes ago', '3 days ago', ..."""
    if when is None:
        return "–"
    now = now or datetime.now(when.tzinfo)
    secs = max(0, int((now - when).total_seconds()))
    for unit, size in (("year", 365 * 86400), ("month", 30 * 86400), ("day", 86400), ("hour", 3600),
                       ("minute", 60)):
        if secs >= size:
            n = secs // size
            return t("workspace.ago", n=n, unit=t(f"workspace.unit_{unit}{'s' if n != 1 else ''}"))
    return t("workspace.just_now")


def hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class RecordingsPage(QWidget):
    open_requested = Signal(object)      # session folder (Path)
    deleted = Signal(object)             # session folder (Path), already removed from disk

    def __init__(self, sessions_root: Path, exports_root: Optional[Path] = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.root = Path(sessions_root)
        self.exports_root = Path(exports_root) if exports_root else self.root.parent / "exports"
        self.sessions: list[SessionInfo] = []
        self.live_folder: Optional[Path] = None

        self.filter = QLineEdit()
        self.filter.setPlaceholderText(t("archive.filter"))
        self.filter.setMaxLength(64)
        self.filter.textChanged.connect(self._apply_filter)
        self.btn_refresh = btn(t("archive.refresh"), "refresh")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_study = btn(t("workspace.study_export"), "export")
        self.btn_study.clicked.connect(self._study_export)
        cols = items("workspace.recording_columns") or ["Recording", "Duration", "Recorded", "Condition", "Runs",
                                                        "Status"]
        self.table = QTableWidget(0, len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(THUMB.height() + 12)
        self.table.setIconSize(THUMB)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_details)
        self.table.doubleClicked.connect(self._open)

        top = QHBoxLayout()
        top.addWidget(self.filter, 1)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.btn_study)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addLayout(top)
        ll.addWidget(self.table, 1)

        # details
        self.preview = ImageView(t("workspace.last_photo"))
        self.preview.setMinimumHeight(200)
        self.details = plain("", "")
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_open = btn(t("workspace.open_visualizations"), "chart", "start")
        self.btn_open.setObjectName("start")
        self.btn_folder = btn(t("workspace.open_folder"), "sessions")
        self.btn_export = btn(t("cockpit.export"), "export")
        self.btn_delete = btn(t("workspace.delete_recording"), "trash", "danger")
        self.btn_open.clicked.connect(self._open)
        self.btn_delete.clicked.connect(self._delete)
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_export.clicked.connect(self._export)
        right = card()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 10, 14, 12)
        rl.addWidget(section_label(t("workspace.details")))
        rl.addWidget(self.preview, 2)
        rl.addWidget(self.details, 1)
        rl.addWidget(self.btn_open)
        row = QHBoxLayout()
        row.addWidget(self.btn_folder)
        row.addWidget(self.btn_export)
        rl.addLayout(row)
        rl.addWidget(self.btn_delete)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([820, 420])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        self.refresh()

    def set_live(self, folder: Optional[Path]) -> None:
        self.live_folder = Path(folder).resolve() if folder else None
        self.refresh()

    def refresh(self) -> None:
        keep = self._selected().folder if self._selected() else None
        self.sessions = list_sessions(self.root)
        self.table.setRowCount(len(self.sessions))
        status = {"ok": t("archive.status_ok"), "incomplete": t("archive.status_incomplete"),
                  "broken": t("archive.status_broken")}
        for r, s in enumerate(self.sessions):
            live = self._is_live(s)
            name = QTableWidgetItem(f"{s.participant_id}\n{s.folder.name}")
            pm = load_pixmap(s.last_photo)
            if pm is not None:
                name.setIcon(QIcon(pm.scaled(THUMB, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                             Qt.TransformationMode.SmoothTransformation)))
            vals = [hms(s.duration_s), ago(s.started), s.condition, s.runs,
                    t("workspace.status_live") if live else status.get(s.status, s.status)]
            self.table.setItem(r, 0, name)
            for c, v in enumerate(vals, start=1):
                self.table.setItem(r, c, QTableWidgetItem(str(v)))
        self._apply_filter(self.filter.text())
        if keep is not None:
            for r, s in enumerate(self.sessions):
                if s.folder == keep:
                    self.table.selectRow(r)
        self._show_details()

    def _apply_filter(self, text: str) -> None:
        q = text.strip().lower()
        for r, s in enumerate(self.sessions):
            hay = f"{s.participant_id} {s.condition} {s.folder.name} {s.llm_client}".lower()
            self.table.setRowHidden(r, bool(q) and q not in hay)

    def _selected(self) -> Optional[SessionInfo]:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        r = rows[0].row()
        return self.sessions[r] if 0 <= r < len(self.sessions) else None

    def _is_live(self, s: SessionInfo) -> bool:
        return self.live_folder is not None and s.folder.resolve() == self.live_folder

    def _show_details(self) -> None:
        s = self._selected()
        for b in (self.btn_open, self.btn_folder, self.btn_export):
            b.setEnabled(s is not None and s.status != "broken")
        self.btn_delete.setEnabled(s is not None and not self._is_live(s))
        if s is None:
            self.preview.set_image(None, t("workspace.select_recording"))
            self.details.setText("")
            return
        self.preview.set_image(s.last_photo, t("workspace.no_photos"))
        started = f"{s.started:%Y-%m-%d %H:%M}" if s.started else "–"
        self.details.setText(t("workspace.recording_details", pid=s.participant_id, started=started,
                               condition=s.condition, llm=s.llm_client or "–", runs=s.runs,
                               duration=hms(s.duration_s), folder=s.folder.name))

    def _open(self) -> None:
        s = self._selected()
        if s is not None and s.status != "broken":
            self.open_requested.emit(s.folder)

    def _export(self) -> None:
        s = self._selected()
        export_dir(s.folder if s else None, self)

    def _open_folder(self) -> None:
        s = self._selected()
        if s is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(s.folder)))

    def _study_export(self) -> None:
        folders = [s.folder for s in self.sessions if s.status != "broken" and not self._is_live(s)]
        if not folders:
            QMessageBox.information(self, t("workspace.study_export"), t("workspace.study_export_none"))
            return
        try:
            xlsx, n, skipped = export_study(folders, self.exports_root)
        except Exception as exc:  # noqa: BLE001 - shown to the experimenter
            QMessageBox.critical(self, t("workspace.study_export_failed"), str(exc))
            return
        text = t("workspace.study_export_done", n=n, path=xlsx)
        if skipped:
            text += "\n\n" + "\n".join(skipped[:10])
        QMessageBox.information(self, t("workspace.study_export"), text)

    def _delete(self) -> None:
        s = self._selected()
        if s is None or self._is_live(s):
            return
        answer = QMessageBox.warning(
            self, t("workspace.delete_title"), t("workspace.delete_confirm", pid=s.participant_id, folder=s.folder.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_session(self.root, s.folder)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, t("workspace.delete_title"), t("workspace.delete_failed", error=exc))
            self.refresh()
            return
        self.deleted.emit(s.folder)
        self.refresh()
