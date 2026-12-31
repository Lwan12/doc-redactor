"""Locate the Tesseract executable without contacting the network."""

from __future__ import annotations

import ctypes
import os
import shlex
import shutil
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path
from secrets import token_hex

TESSERACT_HINT = (
    "未找到 Tesseract OCR。图片脱敏需要 tesseract，并带上 chi_sim 与 eng 语言数据。"
    "请安装后加入 PATH，或设置环境变量 TESSERACT_CMD 指向可执行文件。"
    "示例：TESSERACT_CMD=/path/to/tesseract"
)

_TSV_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
    "left\ttop\twidth\theight\tconf\ttext\n"
)
_LIB_LOCK = threading.Lock()
_LIB_CACHE: dict[str, object | None] = {}
_TESS_LOCAL = threading.local()
_DEFAULT_DPI = 70
_DEFAULT_PSM = 3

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
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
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


class _TessApiHandle:
    """Owns one TessBaseAPI pointer and releases it on GC."""

    def __init__(self, lib, api_ptr) -> None:
        self._lib = lib
        self._api = api_ptr
        self.whitelist: str = ""

    @property
    def ptr(self):
        return self._api

    def __del__(self) -> None:
        api = getattr(self, "_api", None)
        lib = getattr(self, "_lib", None)
        if api and lib:
            try:
                lib.TessBaseAPIDelete(api)
            except Exception:
                pass
            self._api = None


def _is_pytesseract_monkeypatched(pytesseract) -> bool:
    mod = getattr(pytesseract, "pytesseract", None)
    if mod is None:
        return True
    fn = getattr(pytesseract, "image_to_data", None)
    mod_fn = getattr(mod, "image_to_data", None)
    if fn is None or mod_fn is None or fn is not mod_fn:
        return True
    if getattr(fn, "__module__", None) != "pytesseract.pytesseract" or getattr(fn, "__qualname__", None) != "image_to_data":
        return True
    run_fn = getattr(mod, "run_tesseract", None)
    if run_fn is None:
        return True
    if getattr(run_fn, "__module__", None) != "pytesseract.pytesseract" or getattr(run_fn, "__qualname__", None) != "run_tesseract":
        return True
    return False


def _candidate_lib_paths(command: str) -> list[Path | str]:
    binary = Path(command).resolve()
    parent = binary.parent
    if sys.platform == "darwin":
        names = ("libtesseract.5.dylib", "libtesseract.dylib")
    elif sys.platform == "win32":
        names = ("libtesseract-5.dll", "tesseract5.dll")
    else:
        names = ("libtesseract.so.5", "libtesseract.so")
    candidates: list[Path | str] = []
    for base in (parent, parent.parent / "lib", Path("/opt/homebrew/lib"), Path("/usr/local/lib")):
        for name in names:
            path = base / name
            if path.is_file():
                candidates.append(path)
    candidates.extend(names)
    return candidates


def _load_libtesseract(command: str):
    key = str(Path(command).resolve())
    with _LIB_LOCK:
        if key in _LIB_CACHE:
            return _LIB_CACHE[key]
        lib = None
        for candidate in _candidate_lib_paths(command):
            try:
                loaded = ctypes.CDLL(str(candidate))
                # Verify required symbols and bind signatures once.
                loaded.TessBaseAPICreate.argtypes = []
                loaded.TessBaseAPICreate.restype = ctypes.c_void_p
                loaded.TessBaseAPIDelete.argtypes = [ctypes.c_void_p]
                loaded.TessBaseAPIDelete.restype = None
                loaded.TessBaseAPIInit3.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
                loaded.TessBaseAPIInit3.restype = ctypes.c_int
                loaded.TessBaseAPISetImage.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_char_p,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                ]
                loaded.TessBaseAPISetImage.restype = None
                loaded.TessBaseAPISetSourceResolution.argtypes = [ctypes.c_void_p, ctypes.c_int]
                loaded.TessBaseAPISetSourceResolution.restype = None
                loaded.TessBaseAPISetPageSegMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
                loaded.TessBaseAPISetPageSegMode.restype = None
                loaded.TessBaseAPISetVariable.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
                loaded.TessBaseAPISetVariable.restype = ctypes.c_int
                loaded.TessBaseAPIGetTsvText.argtypes = [ctypes.c_void_p, ctypes.c_int]
                loaded.TessBaseAPIGetTsvText.restype = ctypes.c_void_p
                loaded.TessDeleteText.argtypes = [ctypes.c_void_p]
                loaded.TessDeleteText.restype = None
                loaded.TessBaseAPIClear.argtypes = [ctypes.c_void_p]
                loaded.TessBaseAPIClear.restype = None
                clear_ac = getattr(loaded, "TessBaseAPIClearAdaptiveClassifier", None)
                if clear_ac is not None:
                    clear_ac.argtypes = [ctypes.c_void_p]
                    clear_ac.restype = None
                lib = loaded
                break
            except Exception:
                continue
        _LIB_CACHE[key] = lib
        return lib


def _resolve_tessdata_dir(command: str, lang: str = "") -> Path | None:
    env_prefix = os.environ.get("TESSDATA_PREFIX", "").strip()
    if env_prefix:
        path = Path(env_prefix)
        return path if path.is_dir() else None
    binary = Path(command).resolve()
    candidates = (
        binary.parent / "tessdata",
        binary.parent.parent / "share" / "tessdata",
        Path("/opt/homebrew/share/tessdata"),
        Path("/usr/local/share/tessdata"),
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tesseract-ocr/4.00/tessdata"),
        Path("/usr/share/tessdata"),
    )
    existing = [candidate for candidate in candidates if candidate.is_dir()]
    if not existing:
        return None
    requested = [part.strip() for part in str(lang or "").split("+") if part.strip()]
    if not requested:
        return existing[0]
    best_dir = existing[0]
    best_count = -1
    for candidate in existing:
        count = sum(1 for part in requested if (candidate / f"{part}.traineddata").is_file())
        if count == len(requested):
            return candidate
        if count > best_count:
            best_count = count
            best_dir = candidate
    return best_dir


def _resolve_languages(tessdata_dir: Path, lang: str) -> str | None:
    requested = [part.strip() for part in str(lang or "").split("+") if part.strip()]
    if not requested:
        return None
    present = [part for part in requested if (tessdata_dir / f"{part}.traineddata").is_file()]
    if not present:
        return None
    return "+".join(present)


def _parse_ocr_config(config: str) -> tuple[int, str] | None:
    psm = _DEFAULT_PSM
    whitelist = ""
    if not config or not config.strip():
        return psm, whitelist
    try:
        tokens = shlex.split(config, posix=(sys.platform != "win32"))
    except ValueError:
        return None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--psm" and i + 1 < len(tokens):
            try:
                psm = int(tokens[i + 1])
            except ValueError:
                return None
            i += 2
        elif tok.startswith("--psm="):
            try:
                psm = int(tok.split("=", 1)[1])
            except ValueError:
                return None
            i += 1
        elif tok == "-c" and i + 1 < len(tokens):
            kv = tokens[i + 1]
            if kv.startswith("tessedit_char_whitelist="):
                whitelist = kv.split("=", 1)[1]
                i += 2
            else:
                return None
        elif tok.startswith("tessedit_char_whitelist="):
            whitelist = tok.split("=", 1)[1]
            i += 1
        else:
            return None
    return psm, whitelist


def _get_thread_api(lib, tessdata_dir: Path, resolved_lang: str) -> _TessApiHandle | None:
    apis = getattr(_TESS_LOCAL, "apis", None)
    if apis is None:
        apis = {}
        _TESS_LOCAL.apis = apis
    key = (str(tessdata_dir), resolved_lang)
    handle = apis.get(key)
    if handle is not None:
        return handle
    api_ptr = lib.TessBaseAPICreate()
    if not api_ptr:
        return None
    rc = lib.TessBaseAPIInit3(
        api_ptr,
        os.fsencode(str(tessdata_dir)),
        resolved_lang.encode("utf-8"),
    )
    if rc != 0:
        lib.TessBaseAPIDelete(api_ptr)
        return None
    set_var = getattr(lib, "TessBaseAPISetVariable", None)
    if set_var is not None:
        try:
            set_var(api_ptr, b"debug_file", os.devnull.encode())
            set_var(api_ptr, b"tessedit_create_tsv", b"1")
        except Exception:
            pass
    handle = _TessApiHandle(lib, api_ptr)
    apis[key] = handle
    return handle


def _prepare_image_bytes(image) -> tuple[bytes, int, int, int, int | None] | None:
    from PIL import Image

    if not isinstance(image, Image.Image):
        try:
            import numpy as np

            if isinstance(image, np.ndarray):
                image = Image.fromarray(image)
            else:
                return None
        except Exception:
            return None
    dpi_val: int | None = None
    dpi_info = image.info.get("dpi")
    if isinstance(dpi_info, (tuple, list)) and dpi_info:
        try:
            cand = int(round(float(dpi_info[0])))
            if cand >= 70:
                dpi_val = cand
        except (TypeError, ValueError):
            pass
    if "A" in image.getbands():
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, (0, 0), image.getchannel("A"))
        work = background
    elif image.mode in ("L", "RGB"):
        work = image
    else:
        work = image.convert("RGB")
    width, height = work.size
    if width <= 0 or height <= 0:
        return None
    bpp = 1 if work.mode == "L" else 3
    return work.tobytes(), width, height, bpp, dpi_val


def ocr_image_to_data(image, *, lang: str, config: str = "") -> dict:
    """Fast per-thread libtesseract image_to_data with full pytesseract fallback."""
    import pytesseract

    def _fallback() -> dict:
        kwargs = {"lang": lang, "output_type": pytesseract.Output.DICT}
        if config:
            kwargs["config"] = config
        return pytesseract.image_to_data(image, **kwargs)

    if _is_pytesseract_monkeypatched(pytesseract):
        return _fallback()
    parsed = _parse_ocr_config(config)
    if parsed is None:
        return _fallback()
    command = find_tesseract()
    if not command or not Path(command).is_file():
        return _fallback()
    tessdata_dir = _resolve_tessdata_dir(command, lang)
    if tessdata_dir is None:
        return _fallback()
    if sys.platform == "win32" and not str(tessdata_dir).isascii():
        return _fallback()
    resolved_lang = _resolve_languages(tessdata_dir, lang)
    if resolved_lang is None:
        return _fallback()
    lib = _load_libtesseract(command)
    if lib is None:
        return _fallback()
    prepared = _prepare_image_bytes(image)
    if prepared is None:
        return _fallback()

    psm, whitelist = parsed
    raw_bytes, width, height, bpp, dpi_val = prepared
    try:
        handle = _get_thread_api(lib, tessdata_dir, resolved_lang)
        if handle is None:
            return _fallback()
        api = handle.ptr
        try:
            lib.TessBaseAPISetPageSegMode(api, psm)
            if whitelist != handle.whitelist:
                lib.TessBaseAPISetVariable(api, b"tessedit_char_whitelist", whitelist.encode("utf-8"))
                handle.whitelist = whitelist
            lib.TessBaseAPISetImage(api, raw_bytes, width, height, bpp, width * bpp)
            if dpi_val is not None:
                lib.TessBaseAPISetSourceResolution(api, dpi_val)
            ptr = lib.TessBaseAPIGetTsvText(api, 0)
            if not ptr:
                return _fallback()
            try:
                raw_tsv = ctypes.cast(ptr, ctypes.c_char_p).value
            finally:
                lib.TessDeleteText(ptr)
            if raw_tsv is None:
                return _fallback()
            tsv = _TSV_HEADER + raw_tsv.decode("utf-8").replace("\r\n", "\n")
            return pytesseract.pytesseract.file_to_dict(tsv, "\t", -1)
        finally:
            lib.TessBaseAPIClear(api)
            clear_ac = getattr(lib, "TessBaseAPIClearAdaptiveClassifier", None)
            if clear_ac is not None:
                try:
                    clear_ac(api)
                except Exception:
                    pass
    except Exception:
        return _fallback()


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
