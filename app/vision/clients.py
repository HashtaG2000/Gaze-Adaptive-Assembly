"""Vision clients: compare(prompt, schema, reference, photo) -> raw JSON text.

    ollama   local model via Ollama (no key; e.g. qwen2.5vl:7b, gemma3:4b, llama3.2-vision)
    mock     no model: grey-scale pixel similarity of both images (deterministic, for tests;
             it does not understand the assembly)

Images are passed as JPEG bytes (already downscaled). Errors raise LLMError.
"""
from __future__ import annotations

import base64
import json
from typing import Any, Optional, Protocol

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from app.config import AppConfig
from app.llm.client import LLMError
from app.llm.ollama_client import ollama_chat

VISION_NAMES = ("off", "mock", "ollama")


class VisionClient(Protocol):
    name: str

    def compare(self, prompt: str, schema: dict[str, Any], reference: bytes, photo: bytes) -> str:
        ...


class OllamaVision:
    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg.llm.ollama
        self.model = cfg.verification.ollama_model
        self.timeout = cfg.verification.timeout_s
        self.name = f"ollama:{self.model}"

    def compare(self, prompt: str, schema: dict[str, Any], reference: bytes, photo: bytes) -> str:
        return ollama_chat(self.cfg, self.model, prompt + "\n(Image 1 = REFERENCE, image 2 = PHOTO.)", schema,
                           self.timeout, [base64.b64encode(reference).decode(), base64.b64encode(photo).decode()])


def grey_thumbnail(data: bytes, size: int = 64) -> np.ndarray:
    img = QImage.fromData(data)
    if img.isNull():
        raise LLMError("image could not be decoded")
    img = img.convertToFormat(QImage.Format.Format_Grayscale8).scaled(
        size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    line = img.bytesPerLine()
    arr = np.frombuffer(img.constBits(), dtype=np.uint8, count=line * size).reshape(size, line)
    return arr[:, :size].astype(float) / 255.0


def block_similarity(reference: bytes, photo: bytes, grid: int = 8) -> float:
    """1 - the largest mean grey difference over a grid x grid split of both thumbnails.
    A single missing brick is a strong local difference, which a whole-image mean would hide."""
    diff = np.abs(grey_thumbnail(reference) - grey_thumbnail(photo))
    size = diff.shape[0] // grid
    blocks = diff[: size * grid, : size * grid].reshape(grid, size, grid, size).mean(axis=(1, 3))
    return float(1.0 - blocks.max())


class MockVision:
    """Pixel comparison, NOT understanding (it cannot tell a rotated brick from a shadow):
    block similarity against mock_similarity. Deterministic - for tests and dry runs only."""
    name = "mock"

    def __init__(self, cfg: AppConfig) -> None:
        self.need = cfg.verification.mock_similarity

    def compare(self, prompt: str, schema: dict[str, Any], reference: bytes, photo: bytes) -> str:
        sim = block_similarity(reference, photo)
        tol = max(1e-6, 1.0 - self.need)                 # allowed block difference
        diff = 1.0 - sim
        if diff <= tol:
            verdict, conf = "correct", 1.0 - 0.5 * diff / tol
        else:
            verdict, conf = "error", 0.5 + 4.0 * (diff - tol)
        return json.dumps({"verdict": verdict, "confidence": round(max(0.0, min(1.0, conf)), 3),
                           "reason": f"[mock] block similarity {sim:.2f} (needs {self.need:.2f} for correct)"})


def make_vision_client(name: str, cfg: AppConfig) -> Optional[VisionClient]:
    if name == "off":
        return None
    if name == "mock":
        return MockVision(cfg)
    if name == "ollama":
        return OllamaVision(cfg)
    raise ValueError(f"unknown checker {name!r}")
