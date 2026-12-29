"""Session setup (experimenter, Workspace -> Live): settings on the left, hardware status on the right.

The selected gaze source and board camera run as soon as they are chosen (so their status and the
camera preview are visible); "Start session" is enabled only while gaze samples arrive. On start
both are handed to the session. The task is chosen here and brings its engine along (config.yaml -> tasks). The participant's part is the intake screen (ui/intake_screen.py).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QSize, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from gaze_app.common.i18n import section, t
from gaze_app.devices.camera import CAMERA_NAMES, CameraSource, list_cameras, make_camera
from gaze_app.devices.gaze_source import GazeSource
from gaze_app.entities import InstructionSet
from gaze_app.engines.factory import CLIENT_NAMES
from gaze_app.engines.vision_engine import VISION_NAMES
from gaze_app.ui.icons import set_button_icon
from gaze_app.ui.style import C
from gaze_app.ui.workspace_widgets import Tile, plain

GAZE_SOURCES: tuple[str, ...] = ("mouse", "gazepoint", "mock")


def _choice(texts: str, names: tuple[str, ...]) -> QComboBox:
    """Drop-down with readable names; the internal name is the item data."""
    cb = QComboBox()
    for name in names:
        cb.addItem(section(f"cockpit.{texts}").get(name, name), name)
    return cb


SourceFactory = Callable[[str], GazeSource]
TaskList = Callable[[], list[tuple[Path, InstructionSet, str]]]     # file, set, deciding engine


class SessionConfigBox(QWidget):
    """Pre-flight settings. start_requested(config dict, running GazeSource, CameraSource)."""
    start_requested = Signal(object, object, object)

    def __init__(self, source_factory: SourceFactory, tasks: TaskList, camera_cfg=None,
                 gamification: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source_factory = source_factory
        self.tasks = tasks
        self.camera_cfg = camera_cfg
        self.source: Optional[GazeSource] = None
        self.camera: Optional[CameraSource] = None
        self._source_error = ""
        self._camera_error = ""
        self._session_active = False

        self.task_combo = QComboBox()
        self.gaze_combo = _choice("gaze_sources", GAZE_SOURCES)
        self.llm_combo = _choice("llm_clients", CLIENT_NAMES)
        self.camera_combo = _choice("cameras", CAMERA_NAMES)
        self.device_combo = QComboBox()
        self.checker_combo = _choice("checkers", VISION_NAMES)
        self.gamify_check = QCheckBox(t("cockpit.gamification"))
        self.gamify_check.setChecked(gamification)
        self.st_tracker = Tile(t("cockpit.tracker"), "gaze")
        self.st_data = Tile(t("cockpit.gaze_data"), "live")
        self.st_rate = Tile(t("cockpit.sample_rate"), "chart")
        self.st_camera = Tile(t("workspace.camera"), "camera")
        self.problem = plain("", "problem")
        self.problem.hide()
        self.start_btn = QPushButton("  " + t("cockpit.start_session"))
        self.start_btn.setObjectName("start")
        set_button_icon(self.start_btn, "play", "#ffffff", disabled=C["zinc_400"])
        self.start_btn.setIconSize(QSize(18, 18))
        self.start_btn.clicked.connect(self._on_start)

        cam_row = QHBoxLayout()
        cam_row.setSpacing(6)
        cam_row.addWidget(self.camera_combo, 1)
        cam_row.addWidget(self.device_combo, 1)
        settings = QGridLayout()
        settings.setHorizontalSpacing(16)
        settings.setVerticalSpacing(4)
        for i, (name, field) in enumerate(((t("cockpit.gaze_source"), self.gaze_combo), (t("cockpit.llm"), self.llm_combo),
                                           (t("workspace.camera"), cam_row), (t("workspace.checker"), self.checker_combo))):
            row, col = 3 * (i // 2) + 3, i % 2
            settings.addWidget(QLabel(name), row, col)
            if isinstance(field, QHBoxLayout):
                settings.addLayout(field, row + 1, col)
            else:
                settings.addWidget(field, row + 1, col)
        settings.addWidget(QLabel(t("cockpit.task")), 0, 0)
        settings.addWidget(self.task_combo, 1, 0, 1, 2)
        for gap in (2, 5):
            settings.setRowMinimumHeight(gap, 6)
        settings.setColumnStretch(0, 1)
        settings.setColumnStretch(1, 1)
        actions = QHBoxLayout()
        actions.addWidget(self.gamify_check)
        actions.addStretch(1)
        actions.addWidget(self.start_btn)
        left = QVBoxLayout()
        left.setSpacing(14)
        left.addLayout(settings)
        left.addLayout(actions)

        status = QGridLayout()                       # fills the full height next to the settings
        status.setSpacing(8)
        for i, tile in enumerate((self.st_tracker, self.st_data, self.st_rate, self.st_camera)):
            tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            status.addWidget(tile, i // 2, i % 2)
        columns = QHBoxLayout()
        columns.setSpacing(24)
        columns.addLayout(left, 1)
        columns.addLayout(status, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(columns)
        lay.addWidget(self.problem)

        self.gaze_combo.currentIndexChanged.connect(self._switch_source)
        self.camera_combo.currentIndexChanged.connect(self._switch_camera)
        self.device_combo.currentIndexChanged.connect(self._switch_camera)
        self._fill_devices()
        self._fill_tasks()
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._switch_source()
        self._switch_camera()

    def config(self) -> dict[str, Any]:
        return {"condition": "gaze", "task": self.task_combo.currentData(), "gaze_source_name": self.gaze_combo.currentData(),
                "llm_client": self.llm_combo.currentData(), "gamification": self.gamify_check.isChecked(),
                "camera": self.camera_combo.currentData(),
                "camera_device": max(0, self.device_combo.currentIndex()),
                "checker": self.checker_combo.currentData()}

    def set_session_active(self, active: bool) -> None:
        """Lock the controls while a session runs; restart the source preview afterwards."""
        self._session_active = active
        for w in (self.task_combo, self.gaze_combo, self.llm_combo, self.gamify_check, self.camera_combo,
                  self.device_combo, self.checker_combo):
            w.setEnabled(not active)
        if not active and self.source is None:
            self._switch_source()
        if not active and self.camera is None:
            self._switch_camera()
        self._refresh()

    # --- task --------------------------------------------------------------------------------
    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._fill_tasks()                           # the sets may have been edited in Enrichments

    def _fill_tasks(self) -> None:
        chosen = self.task_combo.currentText()
        self.task_combo.clear()
        for path, iset, decider in self.tasks():
            self.task_combo.addItem(f"{iset.title}  ·  {t(f'decision.engines.{decider}')}", (path, iset))
        self.task_combo.setCurrentIndex(max(0, self.task_combo.findText(chosen)))

    # --- camera ------------------------------------------------------------------------------
    def _fill_devices(self) -> None:
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        try:
            names = list_cameras()
        except Exception:  # noqa: BLE001 - multimedia backend unavailable
            names = []
        self.device_combo.addItems(names or [t("workspace.no_cameras")])
        if self.camera_cfg is not None and self.camera_cfg.device_index < len(names):
            self.device_combo.setCurrentIndex(self.camera_cfg.device_index)
        self.device_combo.blockSignals(False)

    def stop_camera(self) -> None:
        if self.camera is not None:
            try:
                self.camera.stop()
            finally:
                self.camera.deleteLater()
                self.camera = None

    def _switch_camera(self) -> None:
        if self._session_active or self.camera_cfg is None:
            return
        self.stop_camera()
        self._camera_error = ""
        name = self.camera_combo.currentData()
        self.device_combo.setVisible(name == "usb")
        cfg = self.camera_cfg.model_copy(update={"device_index": max(0, self.device_combo.currentIndex())})
        try:
            self.camera = make_camera(name, cfg)
            self.camera.start()
        except Exception as exc:  # noqa: BLE001 - shown in the pre-flight
            self._camera_error = str(exc)
            self.camera = None
        self._refresh()

    def stop_source(self) -> None:
        if self.source is not None:
            try:
                self.source.stop()
            finally:
                self.source.deleteLater()
                self.source = None

    def _switch_source(self) -> None:
        if self._session_active:
            return
        name = self.gaze_combo.currentData()
        self.stop_source()
        self._source_error = ""
        try:
            self.source = self.source_factory(name)
            self.source.start()
        except Exception as exc:  # noqa: BLE001 - shown in the pre-flight
            self._source_error = f"{name}: {exc}"
            self.source = None
        self._refresh()

    def _refresh(self) -> None:
        if not self._session_active:                 # hidden while a session runs
            st = self.source.status() if self.source is not None else None
            cam = self.camera.status() if self.camera is not None else None
            connected, receiving = bool(st and st.connected), bool(st and st.receiving)
            ok, bad = C["emerald_400"], C["rose_400"]
            self.st_tracker.set(t("cockpit.connected") if connected else t("cockpit.not_connected"), ok if connected else bad)
            self.st_data.set(t("cockpit.receiving") if receiving else t("cockpit.no_data"), ok if receiving else bad)
            self.st_rate.set(f"{st.rate_hz:.0f} Hz" if receiving else "–")
            off = self.camera_combo.currentData() == "off"
            ready = bool(cam and cam.ready)
            self.st_camera.set(t("cockpit.off") if off else t("cockpit.ready") if ready else t("cockpit.not_ready"),
                               None if off else ok if ready else bad)
            problem = self._source_error or (st.message if st and not receiving else "") or self._camera_error \
                or (cam.message if cam and not off and not ready else "")
            self.problem.setText(problem)
            self.problem.setVisible(bool(problem))
            self.start_btn.setEnabled(receiving and self.task_combo.count() > 0)
        else:
            self.start_btn.setEnabled(False)

    def _on_start(self) -> None:
        if self.source is None or self._session_active:
            return
        config = self.config()
        source, self.source = self.source, None   # hand ownership to the session
        camera, self.camera = self.camera, None
        self.start_requested.emit(config, source, camera)
