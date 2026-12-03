"""Locate packaged data files (models) without contacting the network."""

from __future__ import annotations

import sys
from pathlib import Path

YUNET_FILENAME = "face_detection_yunet_2023mar.onnx"
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
YUNET_SIZE = 232589


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def bundled_roots() -> list[Path]:
    """Directories that may hold packaged data, including a frozen onedir build."""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        # Frozen onedir: prefer the bundle so a source tree beside the exe is not used.
        roots.append(Path(meipass))
        roots.append(Path(meipass) / "doc_redactor")
    roots.append(package_dir())
    executable = getattr(sys, "executable", "")
    if executable:
        folder = Path(executable).resolve().parent
        roots.append(folder)
        roots.append(folder / "doc_redactor")
    # Unique, stable order.
    seen: set[Path] = set()
    out: list[Path] = []
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        out.append(root)
    return out


def resolve_data(*parts: str) -> Path | None:
    for root in bundled_roots():
        candidate = root.joinpath(*parts)
        if candidate.is_file():
            return candidate
    return None


def yunet_model_path() -> Path:
    found = resolve_data("models", YUNET_FILENAME)
    if found is None:
        raise FileNotFoundError(
            "未找到随包的证件照检测模型。请使用完整安装或 Windows 免安装包。"
        )
    return found
