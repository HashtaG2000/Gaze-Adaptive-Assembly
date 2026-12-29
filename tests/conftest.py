import gc
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg*=false")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    from gaze_app.ui.gui_gc import GuiGarbageCollector
    app = QApplication.instance() or QApplication([])
    GuiGarbageCollector(100, app)          # as in gaze_app/main.py
    yield app
    gc.collect()                           # windows go before the application does, not after it
