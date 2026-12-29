"""Board and reference images as JPEG bytes for the vision model."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage

from gaze_app.entities.ports import LLMError

MAX_INPUT_BYTES = 40 * 1024 * 1024


def load_jpeg(path: Path, max_px: int) -> bytes:
    """Read an image (size-limited), downscale to max_px on its longest side, return JPEG bytes."""
    path = Path(path)
    if not path.is_file():
        raise LLMError(f"image missing: {path.name}")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise LLMError(f"image too large: {path.name}")
    img = QImage(str(path))
    if img.isNull():
        raise LLMError(f"image unreadable: {path.name}")
    if max(img.width(), img.height()) > max_px:
        img = img.scaled(max_px, max_px, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG", 88)
    buf.close()
    return bytes(data)
