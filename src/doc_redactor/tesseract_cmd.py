"""Locate the Tesseract executable without contacting the network."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path
from secrets import token_hex

TESSERACT_HINT = (
    "未找到 Tesseract OCR。图片脱敏需要 tesseract，并带上 chi_sim 与 eng 语言数据。"
    "请安装后加入 PATH，或设置环境变量 TESSERACT_CMD 指向可执行文件。"
    "示例：TESSERACT_CMD=/path/to/tesseract"
)

def find_tesseract() -> str | None:
    """Search TESSERACT_CMD, then the exe directory and _MEIPASS, then PATH."""
    env = os.environ.get("TESSERACT_CMD", "").strip()
    if env:
        found = _existing_command(env)
        if found:
            return found
    for candidate in _bundled_candidates():
        if candidate.is_file():
            return str(candidate)
    return shutil.which("tesseract")


def configure_tesseract() -> str | None:
    """Point pytesseract at the discovered binary.

    On Windows, bundled language data is selected in each OCR child's own
    environment and working directory. The app's cwd is never changed.
    """
    command = find_tesseract()
    if not command:
        return None
    import pytesseract

    # The child cwd can differ from ours, so never leave the executable relative.
    command = str(Path(command).resolve())
    pytesseract.pytesseract.tesseract_cmd = command
    tessdata = Path(command).parent / "tessdata"
    if sys.platform == "win32":
        _install_windows_ocr_adapter(pytesseract.pytesseract)
    elif tessdata.is_dir():
        os.environ["TESSDATA_PREFIX"] = str(tessdata)
    return command


class _WindowlessSubprocess:
    """Scope console suppression to pytesseract, including its version query."""

    def __init__(self, original, flag: int) -> None:
        self._original = original
        self._flag = flag

    def __getattr__(self, name):
        attr = getattr(self._original, name)
        if name in {"Popen", "check_output", "run"}:
            return partial(self._start, attr)
        return attr

    def _start(self, launch, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | self._flag
        return launch(*args, **kwargs)


def _install_windows_ocr_adapter(module) -> None:
    """Adapt the pinned pytesseract 0.3.13 OCR subprocess kwargs, once.

    It has no public per-call cwd/env option. Preserve its pipes, startupinfo
    and timeout handling. The version and language queries call subprocess
    directly, so all process launches use the same windowless adapter.
    """
    original = module.subprocess_args
    if getattr(original, "_doc_redactor_windows_ocr", False):
        _install_windows_image_staging(module)
        return
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if no_window:
        module.subprocess = _WindowlessSubprocess(module.subprocess, no_window)

    def child_args(include_stdout=True):
        kwargs = original(include_stdout)
        folder = Path(module.tesseract_cmd).parent
        if (folder / "tessdata").is_dir():
            # Tesseract 5.5.3 passes getenv(TESSDATA_PREFIX) to std::filesystem.
            # Its Windows build can reject a Chinese absolute path. A relative
            # ASCII path avoids that conversion, even when folder is Chinese.
            kwargs["cwd"] = str(folder)
            env = kwargs.get("env")
            kwargs["env"] = dict(os.environ if env is None else env)
            kwargs["env"]["TESSDATA_PREFIX"] = "tessdata"
        return kwargs

    child_args._doc_redactor_windows_ocr = True
    module.subprocess_args = child_args
    _install_windows_image_staging(module)


def _install_windows_image_staging(module) -> None:
    """pytesseract 0.3.13 writes the picture under the system temp directory and
    passes that absolute path on the command line. Tesseract 5.5.3 feeds the
    path to ``std::filesystem``, which rejects a Chinese absolute path with
    ``Illegal byte sequence``.
    """
    original = getattr(module, "run_tesseract", None)
    if original is None or getattr(original, "_doc_redactor_windows_ocr", False):
        return

    def run_tesseract(
        input_filename,
        output_filename_base,
        extension,
        lang,
        config="",
        nice=0,
        timeout=0,
    ):
        folder = Path(module.tesseract_cmd).parent
        if not (folder / "tessdata").is_dir():
            return original(
                input_filename,
                output_filename_base,
                extension,
                lang,
                config,
                nice,
                timeout,
            )
        suffix = Path(input_filename).suffix
        if not suffix.isascii():
            suffix = ".png"
        token = token_hex(8)
        staged_name = f"ocrin-{token}{suffix}"
        staged = folder / staged_name
        output_name = f"ocrout-{token}"
        extensions = [part for part in str(extension).split() if part] or ["txt"]
        shutil.copyfile(input_filename, staged)
        try:
            original(staged_name, output_name, extension, lang, config, nice, timeout)
            for ext in extensions:
                produced = folder / f"{output_name}.{ext}"
                if produced.is_file():
                    shutil.move(str(produced), f"{output_filename_base}.{ext}")
        finally:
            staged.unlink(missing_ok=True)
            for ext in extensions:
                (folder / f"{output_name}.{ext}").unlink(missing_ok=True)

    run_tesseract._doc_redactor_windows_ocr = True
    module.run_tesseract = run_tesseract


def require_tesseract() -> str:
    command = configure_tesseract()
    if not command:
        raise RuntimeError(TESSERACT_HINT)
    return command


def _existing_command(value: str) -> str | None:
    path = Path(value)
    if path.is_file():
        return str(path)
    found = shutil.which(value)
    return found


def _bundled_candidates() -> list[Path]:
    names = ("tesseract.exe", "tesseract")
    bases: list[Path] = []
    executable = getattr(sys, "executable", "")
    if executable:
        bases.append(Path(executable).resolve().parent / "tesseract")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(Path(meipass) / "tesseract")
    candidates: list[Path] = []
    for base in bases:
        for name in names:
            candidates.append(base / name)
    return candidates
