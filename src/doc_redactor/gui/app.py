"""Main window: three screens, scan thread, screenshot hooks."""

from __future__ import annotations

import copy
from enum import Enum
import inspect
import json
import os
import queue
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from tkinter import filedialog, ttk
import tkinter as tk

from doc_redactor.backpath import (
    STEP_FILES,
    STEP_RESULT,
    STEP_RULES,
    STEP_SCAN,
    ScanTicket,
    allocate_batch_dir,
    apply_unchecks,
    bump_generation,
    capture_unchecks,
    decide_close,
    decide_leave,
    decide_written,
    discard_scan_results,
    files_signature,
    hit_list_payload,
    is_current,
    is_write_failure,
    merge_kept,
    protect_written,
    retain_editor_draft,
    rules_signature,
    session_signature,
    step_clickable,
    unchecked_count,
    without_paths,
    write_allowed,
)
from doc_redactor.gui.dialogs import confirm_dialog, prompt_dialog, radio_dialog, show_toast
try:
    from doc_redactor.gui.dialogs import show_notice_toast
except ImportError:  # pragma: no cover - fallback until dialogs.show_notice_toast is merged
    show_notice_toast = None
from doc_redactor.gui.main_view import MainView
from doc_redactor.gui.result_view import RESULT_THREE_COLUMN_WIDTH, ResultView
from doc_redactor.gui.rules_view import RulesView
from doc_redactor.gui.theme import BG_PAGE, setup_style, marker_for
from doc_redactor.pattern_guess import (
    MODE_ADVANCED,
    MODE_EXAMPLES,
    MODE_PLACEHOLDER,
    MODE_TEMPLATE,
    evaluate_rule_form,
    infer_input_mode,
    strip_pattern_wrapper,
)
from doc_redactor.persist import (
    MSG_BAD_BODY,
    MSG_BAD_FILE,
    MSG_BAD_TITLE,
    MSG_EXPORT_BODY,
    MSG_OPENED,
    MSG_RESET_CONFIRM,
    MSG_RESET_DONE,
    MSG_RESET_SAME,
    MSG_RESET_TITLE,
    atomic_write,
    changed_from_defaults,
    check_output_dir,
    default_output_dir,
    load_session,
    reset_body,
    reveal_directory,
    save_session,
    settings_dir,
)
from doc_redactor.export_style import certificate_export
from doc_redactor.output_names import MSG_PREFIX_CLEANED, sanitize_output_prefix
from doc_redactor.ruleset import (
    CAP_BUILTIN_LOCKED,
    CAP_CUSTOM_PATTERN,
    CAP_DETECTOR,
    CAP_WORDLIST,
    ID18_NAME,
    KIND_PATTERN,
    KIND_WORDLIST,
    LETTER_DIGIT_INNER,
    LETTER_DIGIT_NAME,
    PROTOCOL_LIST_NAME,
    QR_NAME,
    SAMPLE_WORDLIST_DEFAULTS,
    UNDO_TTL_SECONDS,
    Rule,
    RuleSet,
    add_words,
    apply_library_toggle,
    birth_date_rule,
    common_library,
    default_library_checked,
    library_item_to_rule,
    rule_capability,
    word_dup_message,
)
from doc_redactor.scan import (
    KIND_BY_SUFFIX,
    KIND_PDF,
    LocatedHit,
    MSG_ALREADY_WRITTEN,
    CellPlace,
    FileScan,
    blocked_write_results,
    dialog_filetypes,
    disable_cell,
    output_dir_unwritable,
    scan_paths,
    set_file_hf_confirmed,
    size_label,
    write_scans,
)
try:
    from doc_redactor.scan import toggle_cell
except ImportError:  # pragma: no cover - fallback until scan.toggle_cell is merged
    toggle_cell = None

_EXPORT_CHOICES = (("全部规则", "all"), ("只导出勾选的几条", "enabled"))
_SHOOT_OUTPUT_DIR = r"D:\脱敏输出"
_SUPPORTED_FILES_HINT = "支持 Word（.docx）、PDF、图片（.png/.jpg/.jpeg）和表格（.xlsx/.xls/.csv）。"
_CONFIGURE_HYSTERESIS_PX = 24
_CONFIGURE_DEBOUNCE_MS = 100
_WORD_UNDO_STACK_MAX = 20


def _safe_int(value, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _widget_alive(widget) -> bool:
    if widget is None:
        return False
    exists = getattr(widget, "winfo_exists", None)
    if callable(exists):
        try:
            return bool(exists())
        except tk.TclError:
            return False
    return True


def _invoke_drag_cb(cb, event=None) -> None:
    if not callable(cb):
        return
    try:
        sig = inspect.signature(cb)
        accepts_arg = any(
            p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_arg = False
    try:
        if accepts_arg:
            cb(event)
        else:
            cb()
    except Exception:
        pass


def _sync_word_undo_fields(form: dict) -> None:
    stack = form.get("snap_stack")
    if isinstance(stack, list) and stack:
        form["snap"] = stack[-1][0]
        form["snap_at"] = stack[-1][1]
    else:
        form["snap"] = None
        form["snap_at"] = None


def _norm_path_key(path: Path) -> str:
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    return os.path.normcase(resolved)


def create_root():
    dnd = None
    try:
        from tkinterdnd2 import DND_FILES, TkinterDnD

        root = TkinterDnD.Tk()
        dnd = DND_FILES
    except Exception:
        root = tk.Tk()
    return root, dnd


def _windows_client_area():
    from ctypes import byref, windll
    from ctypes.wintypes import RECT

    user32 = windll.user32
    area = RECT()
    if not user32.SystemParametersInfoW(0x0030, 0, byref(area), 0):  # SPI_GETWORKAREA
        return None
    padded_border = user32.GetSystemMetrics(92)  # SM_CXPADDEDBORDER
    frame_x = user32.GetSystemMetrics(32) + padded_border  # SM_CXSIZEFRAME
    frame_y = user32.GetSystemMetrics(33) + padded_border  # SM_CYSIZEFRAME
    caption = user32.GetSystemMetrics(4)  # SM_CYCAPTION
    return area.right - area.left - 2 * frame_x, area.bottom - area.top - 2 * frame_y - caption, area.left, area.top


def _desktop_client_area(root: tk.Tk):
    if sys.platform == "win32":
        return _windows_client_area()
    try:
        screen_w = int(root.winfo_screenwidth())
        screen_h = int(root.winfo_screenheight())
    except Exception:
        return None
    if screen_w <= 0 or screen_h <= 0:
        return None
    if sys.platform == "darwin":
        return max(1, screen_w), max(1, screen_h - 80), 0, 25
    return max(1, screen_w), max(1, screen_h - 80), 0, 0


class AppPhase(str, Enum):
    FILES = "files"
    RULES = "rules"
    SCANNING = "scanning"
    RESULT_PREVIEW = "result_preview"
    WRITING = "writing"
    RESULT_WRITTEN = "result_written"
    RULES_MGMT = "rules_mgmt"


class App:
    writing: bool = False
    write_progress: tuple[int, int, str] = (0, 0, "")
    file_add_notice: tuple[str, str] | None = None
    write_generation: int = 0
    _scan_queue: queue.Queue | None = None
    _write_queue: queue.Queue | None = None
    _write_cancel: Event | None = None
    _scan_poll_job = None
    _write_poll_job = None
    _output_check_job = None
    _configure_job = None
    _scan_spinner_job = None
    scan_progress_visible: bool = True
    scan_started_at: float | None = None
    scan_current_file: str = ""
    scan_detail: str = ""
    _last_scan_tick_sec: int = -1
    _persist_job = None
    _persist_dirty: bool = False
    _output_check_gen: int = 0
    _output_check_inflight: int | None = None
    _output_check_queue: queue.Queue | None = None
    _output_poll_job = None
    _folder_queue: queue.Queue | None = None
    _folder_poll_job = None
    _folder_scanning: bool = False
    _folder_gen: int = 0
    _editor_drafts: dict | None = None
    _file_undo = None
    _file_undo_job = None
    _uncheck_files_sig: str | None = None
    _uncheck_rules_sig: str | None = None
    _undo_toast = None
    _notice_toast = None
    _closing: bool = False
    shoot: bool = False

    @property
    def toast(self):
        undo = self._undo_toast
        if undo is not None and not _widget_alive(undo):
            self._undo_toast = None
            undo = None
        notice = self._notice_toast
        if notice is not None and not _widget_alive(notice):
            self._notice_toast = None
            notice = None
        return undo or notice

    @toast.setter
    def toast(self, value) -> None:
        if value is None:
            self._undo_toast = None
            self._notice_toast = None
        else:
            self._notice_toast = value

    @property
    def phase(self) -> AppPhase:
        if getattr(self, "writing", False):
            return AppPhase.WRITING
        if getattr(self, "running", False):
            return AppPhase.SCANNING
        screen = getattr(self, "screen", "main")
        if screen == "rules":
            return AppPhase.RULES_MGMT
        if screen == "result":
            return AppPhase.RESULT_WRITTEN if getattr(self, "written", False) else AppPhase.RESULT_PREVIEW
        if getattr(self, "main_step", 0) == 1:
            return AppPhase.RULES
        return AppPhase.FILES

    def __init__(self, root: tk.Tk, dnd_type=None, *, shoot: bool = False) -> None:
        self.root = root
        self.dnd_type = dnd_type
        self.dnd_ok = dnd_type is not None
        self.shoot = shoot
        self.fonts = setup_style(root)
        root.title("文档脱敏工具")
        width, height = 1440, 900
        position = ""
        client_area = _desktop_client_area(root)
        if client_area:
            available_width, available_height, left, top = client_area
            width = max(1, min(1440, int(available_width)))
            height = max(1, min(900, int(available_height)))
            position = f"+{int(left)}+{int(top)}"
        root.minsize(min(960, width), min(640, height))
        root.geometry(f"{width}x{height}{position}")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Configure>", self._on_configure)
        root.bind("<Left>", self._on_preview_key)
        root.bind("<Right>", self._on_preview_key)
        root.bind("<Prior>", self._on_preview_key)
        root.bind("<Next>", self._on_preview_key)
        root.bind("<Home>", self._on_preview_key)
        root.bind("<End>", self._on_preview_key)
        root.bind("<Escape>", self._on_preview_key)
        root.bind("<Delete>", self._on_preview_key)
        root.bind("<BackSpace>", self._on_preview_key)
        root.bind("<Control-z>", self._on_preview_key)
        root.bind("<Control-Z>", self._on_preview_key)
        root.bind("<Control-y>", self._on_preview_key)
        root.bind("<Control-Y>", self._on_preview_key)
        root.bind("<Control-Shift-z>", self._on_preview_key)
        root.bind("<Control-Shift-Z>", self._on_preview_key)
        for _cmd_seq in (
            "<Command-z>",
            "<Command-Z>",
            "<Command-y>",
            "<Command-Y>",
            "<Command-Shift-z>",
            "<Command-Shift-Z>",
        ):
            try:
                root.bind(_cmd_seq, self._on_preview_key)
            except tk.TclError:
                pass

        self.files: list[Path] = []
        self.file_sizes: list[str] = []
        self.file_status: list[str] = []
        self.file_selected: set[str] = set()
        self.main_step = 0
        self.reached = 0
        self.from_result = False
        self.uncheck_memory = None
        self._uncheck_files_sig: str | None = None
        self._uncheck_rules_sig: str | None = None
        self.note_cleared = False
        self.write_errors: dict[str, str] = {}
        self.write_notes: dict[str, str] = {}
        self.batch_dir: Path | None = None
        self.kept_outputs: list[Path] = []
        self.pin_step_tip = None
        self.output_display: str | None = None
        self._step_tip = None
        self._step_tip_pinned = False
        self.first_run_hint = False
        self.save_failed = False
        self.corrupt_name = None
        self.settings_open_msg = None
        self.ruleset = RuleSet()
        self.lib_checked = default_library_checked()
        # Screenshots use a fictional drive letter so the picture does not show this machine.
        if shoot:
            self.ruleset.seed_defaults()
            self.ruleset = RuleSet.desktop(self.ruleset.rules)
            shown_output = r"D:\脱敏输出"
            shown_prefix = ""
        else:
            loaded = load_session(default_output=str(default_output_dir()))
            self.ruleset = RuleSet.desktop(loaded.rules)
            self.lib_checked = loaded.library_checked
            shown_output = loaded.output_dir
            shown_prefix = loaded.output_prefix
            self.first_run_hint = loaded.first_run
            self.save_failed = loaded.save_failed
            self.corrupt_name = loaded.corrupt_name
        self.output_var = tk.StringVar(value=shown_output)
        self.output_prefix_var = tk.StringVar(value=shown_prefix)
        self.prefix_notice: str | None = None
        self.remove_hf = loaded.remove_hf if not shoot else True
        self.remove_hf_var = tk.BooleanVar(value=self.remove_hf)
        self.add_watermark = loaded.add_watermark if not shoot else False
        self.add_watermark_var = tk.BooleanVar(value=self.add_watermark)
        self.output_error: str | None = None
        self.running = False
        self.writing: bool = False
        self.write_progress: tuple[int, int, str] = (0, 0, "")
        self.file_add_notice: tuple[str, str] | None = None
        self.cancelled = False
        self.written = False
        self.scans: list[FileScan] = []
        self._hit_index: dict[int, LocatedHit] = {}
        self._hit_scan_index: dict[int, int] = {}
        self._hit_index_key: tuple | None = None
        self.selected: int | str = 0
        self.preview_mode = "orig"
        self.hide_text = False
        self.selected_cat: str | None = None
        self.current_hit: int | None = None
        self.pdf_page = 0
        self.sheet_tab = 0
        self.pdf_view = "auto"
        self.zoom_mode = "适应窗口"
        self.draw_mode = False
        self._manual_undo: list = []
        self._manual_redo: list = []
        self.narrow = False
        self.screen = "main"
        self.rules_page = "list"
        self.rule_form: dict = _empty_rule_form()
        self.word_form: dict = _empty_word_form()
        self.builtin_form: dict = _empty_builtin_form()
        self.detector_form: dict = {"index": None}
        self.rules_return_to_main: bool = False
        self.import_preview = None
        self.cancel_event: Event | None = None
        self.scan_generation = 0
        self.write_generation: int = 0
        self._scan_queue: queue.Queue | None = None
        self._write_queue: queue.Queue | None = None
        self._write_cancel: Event | None = None
        self._scan_poll_job = None
        self._write_poll_job = None
        self._output_check_job = None
        self._configure_job = None
        self._scan_spinner_job = None
        self.scan_progress_visible: bool = True
        self.scan_started_at: float | None = None
        self.scan_current_file: str = ""
        self.scan_detail: str = ""
        self._last_scan_tick_sec: int = -1
        self._persist_job = None
        self._persist_dirty: bool = False
        self._output_check_gen: int = 0
        self._output_check_inflight: int | None = None
        self._output_check_queue: queue.Queue | None = None
        self._output_poll_job = None
        self._folder_queue: queue.Queue | None = None
        self._folder_poll_job = None
        self._folder_scanning: bool = False
        self._folder_gen: int = 0
        self._editor_drafts: dict = {}
        self._file_undo = None
        self._file_undo_job = None
        self._closing: bool = False
        self._undo_toast = None
        self._notice_toast = None
        self._undo_job = None
        self._word_undo_job = None
        self._drop_bound = set()

        self.container = ttk.Frame(root)
        self.container.pack(fill="both", expand=True)
        self.main_view = MainView(self)
        self.result_view = ResultView(self)
        self.rules_view = RulesView(self)
        self.show("main")
        if not shoot:
            self._check_output()
            if self.corrupt_name:
                self.root.after_idle(self._show_corrupt_dialog)

    def show(self, name: str) -> None:
        self.screen = name
        self.reached = max(self.reached, self.current_step())
        self.main_view.hide()
        self.result_view.hide()
        self.rules_view.hide()
        if name == "main":
            self.main_view.present()
        elif name == "result":
            self.result_view.present()
        else:
            self.rules_view.present()

    def drop_step_tip(self) -> None:
        tip = getattr(self, "_step_tip", None)
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass
            self._step_tip = None
        self._step_tip_pinned = False

    def refresh(self) -> None:
        if getattr(self, "_refreshing", False):
            return
        self._refreshing = True
        try:
            if self.screen == "main":
                self.main_view.refresh()
            elif self.screen == "result":
                self.result_view.refresh()
            else:
                self.rules_view.refresh()
        finally:
            self._refreshing = False

    def bind_drop(self, widget, on_drag_enter=None, on_drag_leave=None) -> None:
        if not self.dnd_ok or id(widget) in self._drop_bound:
            return
        try:
            widget.drop_target_register(self.dnd_type)

            def on_drop(event):
                _invoke_drag_cb(on_drag_leave, event)
                paths = self.root.tk.splitlist(event.data)
                self.add_files(paths)
                return getattr(event, "action", None)

            widget.dnd_bind("<<Drop>>", on_drop)
            if callable(on_drag_enter):
                def _on_enter(event):
                    _invoke_drag_cb(on_drag_enter, event)
                    return getattr(event, "action", None)

                try:
                    widget.dnd_bind("<<DropEnter>>", _on_enter)
                except Exception:
                    pass
            if callable(on_drag_leave):
                def _on_leave(event):
                    _invoke_drag_cb(on_drag_leave, event)

                try:
                    widget.dnd_bind("<<DropLeave>>", _on_leave)
                except Exception:
                    pass
            self._drop_bound.add(id(widget))
        except Exception:
            self.dnd_ok = False
            try:
                self.root.after_idle(self.refresh)
            except (AttributeError, tk.TclError):
                pass

    def _cancel_job(self, attr: str) -> None:
        job = getattr(self, attr, None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def add_files(self, paths) -> None:
        if self.running or self.writing:
            return
        existing = {_norm_path_key(p) for p in self.files}
        added = 0
        skipped_unsupported = 0
        skipped_dup = 0
        skipped_missing = 0
        unsupported_exts: set[str] = set()
        for raw in paths:
            path = Path(str(raw).strip("{}"))
            if not path.is_file():
                skipped_missing += 1
                continue
            suffix = path.suffix.lower()
            if suffix not in KIND_BY_SUFFIX:
                skipped_unsupported += 1
                unsupported_exts.add(suffix or "无扩展名")
                continue
            key = _norm_path_key(path)
            if key in existing:
                skipped_dup += 1
                continue
            existing.add(key)
            self.files.append(path)
            self.file_sizes.append(size_label(path))
            self.file_status.append("pending")
            added += 1
        if added > 0:
            self.cancelled = False
        exts = "、".join(sorted(unsupported_exts))
        if skipped_unsupported and added == 0:
            self.file_add_notice = (
                "warn",
                f"未添加：{skipped_unsupported} 个文件格式暂不支持（{exts}）。{_SUPPORTED_FILES_HINT}",
            )
        elif skipped_unsupported and added > 0:
            self.file_add_notice = (
                "warn",
                f"已添加 {added} 个文件，忽略 {skipped_unsupported} 个不支持的文件（{exts}）。",
            )
        elif skipped_dup and added == 0:
            self.file_add_notice = ("info", f"所选 {skipped_dup} 个文件已在列表中，未重复添加。")
        elif added == 0:
            self.file_add_notice = ("info", f"没有找到支持的文件。{_SUPPORTED_FILES_HINT}")
        else:
            self.file_add_notice = None
        self.refresh()

    def dismiss_file_add_notice(self) -> None:
        self.file_add_notice = None
        self.refresh()

    def toggle_file_selected(self, path: Path) -> None:
        key = str(path)
        if key in self.file_selected:
            self.file_selected.remove(key)
        else:
            self.file_selected.add(key)
        updater = getattr(self.main_view, "update_file_selection", None)
        if not (callable(updater) and updater()):
            self.refresh()

    def remove_paths(self, drop: set[str]) -> None:
        if self.running or self.writing:
            return
        before_files = list(self.files)
        before_sizes = list(self.file_sizes)
        before_status = list(self.file_status)
        kept_files, kept_sizes, kept_status = without_paths(
            self.files, self.file_sizes, self.file_status, drop
        )
        removed = len(before_files) - len(kept_files)
        self.files, self.file_sizes, self.file_status = kept_files, kept_sizes, kept_status
        self.file_selected -= drop
        if removed > 0:
            self._file_undo = (before_files, before_sizes, before_status, time.monotonic())
            self._arm_file_undo_expiry()
            self.refresh()
            self._show_toast(
                f"已移除 {removed} 个文件。10 分钟内可撤销。",
                self.undo_remove_files,
            )
            return
        self.refresh()

    def remove_selected_files(self) -> None:
        if self.running or self.writing:
            return
        if self.file_selected:
            self.remove_paths(set(self.file_selected))

    def _arm_file_undo_expiry(self) -> None:
        self._cancel_job("_file_undo_job")
        try:
            self._file_undo_job = self.root.after(int(UNDO_TTL_SECONDS * 1000), self._expire_file_undo)
        except (AttributeError, tk.TclError):
            self._file_undo_job = None

    def _expire_file_undo(self) -> None:
        self._file_undo_job = None
        self._file_undo = None
        self._destroy_toast("_undo_toast")

    def undo_remove_files(self) -> bool:
        if self.running or self.writing:
            return False
        snap = getattr(self, "_file_undo", None)
        if snap is None:
            return False
        files, sizes, status, saved_at = snap
        self._cancel_job("_file_undo_job")
        self._file_undo = None
        if time.monotonic() - float(saved_at) > UNDO_TTL_SECONDS:
            self._destroy_toast("_undo_toast")
            return False
        self.files = list(files)
        self.file_sizes = list(sizes)
        self.file_status = list(status)
        self.file_selected = set()
        self._destroy_toast("_undo_toast")
        self.refresh()
        return True

    def go_rules_step(self) -> None:
        self.validate_output_now()
        if not self.files or self.output_error:
            return
        self.apply_prefix_input()
        self._persist_dirty = True
        self.flush_persist()
        self.main_step = 1
        self.cancelled = False
        self.show("main")

    def current_step(self) -> int:
        if self.screen == "result":
            return STEP_RESULT
        if self.running:
            return STEP_SCAN
        if self.main_step == 1:
            return STEP_RULES
        return STEP_FILES

    def on_step(self, index: int) -> None:
        if not step_clickable(
            target=index, current=self.current_step(), reached=self.reached, running=self.running or self.writing
        ):
            return
        self.request_leave(index)

    def signature_matches_memory(self) -> bool:
        if self.uncheck_memory is None:
            return True
        return session_signature(self.files, self.ruleset.rules, self.remove_hf) == self.uncheck_memory.signature

    def signature_diff_flags(self) -> tuple[bool, bool]:
        if (
            self.uncheck_memory is None
            or self._uncheck_files_sig is None
            or self._uncheck_rules_sig is None
        ):
            return (False, False)
        files_changed = files_signature(self.files) != self._uncheck_files_sig
        rules_sig = rules_signature(self.ruleset.rules) + "||hf=" + str(bool(self.remove_hf))
        rules_changed = rules_sig != self._uncheck_rules_sig
        return (files_changed, rules_changed)

    def remembered_unchecks(self) -> int:
        if self.uncheck_memory is None:
            return 0
        return len(self.uncheck_memory.keys)

    def output_label(self) -> str:
        if self.output_display:
            return self.output_display
        if self.batch_dir is not None:
            return str(self.batch_dir)
        parent = Path(self.output_var.get().strip() or ".")
        return str(allocate_batch_dir(parent, datetime.now()))

    def request_leave(self, target) -> bool:
        """Step bar and back buttons share this. Stay leaves the preview alone."""
        if self.writing:
            return False
        decision = decide_leave(
            on_result=self.screen == "result",
            written=self.written,
            has_preview=bool(self.scans),
            unchecked=unchecked_count(self.scans),
        )
        if decision.prompt:
            choice = confirm_dialog(
                self.root,
                decision.title,
                decision.body,
                [
                    (decision.stay, "stay", False),
                    (decision.confirm, "leave", True),
                ],
            )
            if choice != "leave":
                return False
        if decision.clear_preview:
            self._clear_preview()
        self._go(target)
        return True

    def _clear_preview(self) -> None:
        signature = session_signature(self.files, self.ruleset.rules, self.remove_hf)
        self.uncheck_memory = capture_unchecks(self.scans, signature)
        self._uncheck_files_sig = files_signature(self.files)
        self._uncheck_rules_sig = rules_signature(self.ruleset.rules) + "||hf=" + str(bool(self.remove_hf))
        self.scans = []
        self.from_result = True
        self.note_cleared = False
        self.written = False
        self.write_errors = {}
        self.write_notes = {}
        self.file_status = ["pending"] * len(self.files)
        self.kept_outputs = protect_written(self.kept_outputs)

    def _go(self, target) -> None:
        if target == STEP_FILES:
            self.cancelled = False
            self.main_step = 0
            self.show("main")
        elif target == STEP_RULES:
            self.cancelled = False
            self.main_step = 1
            self.show("main")
        elif target == STEP_SCAN:
            self.cancelled = False
            self.main_step = 1
            self.show("main")
            self.start_scan()
        elif target == "rules":
            self.cancelled = False
            self.main_step = 1
            self.rules_return_to_main = False
            self.rules_page = "list"
            self.show("rules")

    def leave_to_rules(self) -> None:
        if self.screen == "result":
            self.request_leave("rules")
        else:
            self.show_rules()

    def browse_files(self) -> None:
        if self.running or self.writing:
            return
        selected = filedialog.askopenfilenames(title="选择文件", filetypes=dialog_filetypes())
        if selected:
            self.add_files(selected)

    def browse_folder(self) -> None:
        if self.running or self.writing:
            return
        chosen = filedialog.askdirectory(title="选择文件夹")
        if not chosen:
            return
        folder = Path(chosen)
        self._cancel_job("_folder_poll_job")
        self._folder_gen += 1
        gen = self._folder_gen
        fq: queue.Queue = queue.Queue()
        self._folder_queue = fq
        self._folder_scanning = True
        self.file_add_notice = ("info", "正在扫描文件夹，请稍候…")
        self.refresh()

        def worker(folder: Path = folder, gen: int = gen, fq: queue.Queue = fq) -> None:
            try:
                found = [
                    path
                    for path in sorted(folder.rglob("*"))
                    if path.suffix.lower() in KIND_BY_SUFFIX and path.is_file()
                ]
            except Exception as exc:
                fq.put(("error", gen, str(exc)))
            else:
                fq.put(("done", gen, found))

        try:
            self._folder_poll_job = self.root.after(30, self._poll_folder_queue)
        except tk.TclError:
            self._folder_poll_job = None
        Thread(target=worker, daemon=True).start()

    def _poll_folder_queue(self) -> None:
        self._folder_poll_job = None
        q = self._folder_queue
        if q is None:
            return
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            kind, gen = item[0], item[1]
            if gen != self._folder_gen:
                continue
            self._folder_scanning = False
            self._folder_queue = None
            if self.running or self.writing:
                return
            if kind == "error":
                self.file_add_notice = ("warn", "扫描这个文件夹时出错，请检查访问权限后重试。")
                self.refresh()
                return
            found = item[2]
            if not found:
                self.file_add_notice = (
                    "info",
                    f"这个文件夹里没有找到支持的文件。{_SUPPORTED_FILES_HINT}",
                )
                self.refresh()
                return
            self.add_files(found)
            return
        if self._folder_scanning and self._folder_queue is q:
            try:
                self._folder_poll_job = self.root.after(30, self._poll_folder_queue)
            except tk.TclError:
                pass

    def clear_files(self) -> None:
        if self.running or self.writing:
            return
        if not self.files:
            self.file_selected = set()
            self.refresh()
            return
        self._file_undo = (list(self.files), list(self.file_sizes), list(self.file_status), time.monotonic())
        self.files, self.file_sizes, self.file_status = [], [], []
        self.file_selected = set()
        self._arm_file_undo_expiry()
        self.refresh()
        self._show_toast("已清空列表（未删除电脑上的文件）。10 分钟内可撤销。", self.undo_remove_files)

    def browse_output(self) -> None:
        chosen = filedialog.askdirectory(title="选择输出目录")
        if chosen:
            self.output_var.set(chosen)
            self._cancel_job("_output_check_job")
            self._cancel_job("_output_poll_job")
            self._output_check_gen += 1
            self._output_check_inflight = None
            self._check_output()
            self.persist_now()
            self.refresh()

    def _check_output(self) -> None:
        raw = self.output_var.get()
        if self.shoot and raw == _SHOOT_OUTPUT_DIR:
            return
        self.output_error = check_output_dir(raw).error

    def schedule_output_check(self, delay_ms: int = 300) -> None:
        self._cancel_job("_output_check_job")
        self._output_check_gen += 1
        self._output_check_inflight = None
        if delay_ms <= 0:
            self._start_output_check()
            return
        try:
            self._output_check_job = self.root.after(delay_ms, self._start_output_check)
        except tk.TclError:
            self._output_check_job = None

    def _start_output_check(self) -> None:
        self._output_check_job = None
        raw = self.output_var.get()
        if self.shoot and raw == _SHOOT_OUTPUT_DIR:
            return
        self._output_check_gen += 1
        gen = self._output_check_gen
        self._output_check_inflight = gen
        if self._output_check_queue is None:
            self._output_check_queue = queue.Queue()
        q = self._output_check_queue

        def worker(raw: str = raw, gen: int = gen, q: queue.Queue = q) -> None:
            try:
                err = check_output_dir(raw).error
            except Exception:
                err = None
            q.put((gen, err))

        self._cancel_job("_output_poll_job")
        try:
            self._output_poll_job = self.root.after(30, self._poll_output_queue)
        except tk.TclError:
            self._output_poll_job = None
        Thread(target=worker, daemon=True).start()

    def _poll_output_queue(self) -> None:
        self._output_poll_job = None
        q = self._output_check_queue
        if q is None:
            return
        applied = False
        new_error = self.output_error
        while True:
            try:
                gen, err = q.get_nowait()
            except queue.Empty:
                break
            if gen != self._output_check_gen:
                continue
            new_error = err
            applied = True
        if applied:
            self._output_check_inflight = None
            prev_error = self.output_error
            self.output_error = new_error
            updater = getattr(self.main_view, "update_output_error", None)
            if callable(updater) and updater():
                return
            if self.output_error != prev_error:
                self.refresh()
            return
        if self._output_check_inflight == self._output_check_gen and self._output_check_queue is q:
            try:
                self._output_poll_job = self.root.after(30, self._poll_output_queue)
            except tk.TclError:
                pass

    def validate_output_now(self) -> None:
        self._cancel_job("_output_check_job")
        self._cancel_job("_output_poll_job")
        self._output_check_gen += 1
        self._output_check_inflight = None
        prev_error = self.output_error
        self._check_output()
        updater = getattr(self.main_view, "update_output_error", None)
        if callable(updater) and updater():
            return
        if self.output_error != prev_error:
            self.refresh()

    def set_remove_hf(self, value: bool) -> None:
        self.remove_hf = bool(value)
        if hasattr(self, "remove_hf_var"):
            self.remove_hf_var.set(self.remove_hf)
        self.schedule_persist()
        self.refresh()

    def set_add_watermark(self, value: bool) -> None:
        self.add_watermark = bool(value)
        if hasattr(self, "add_watermark_var"):
            self.add_watermark_var.set(self.add_watermark)
        self.schedule_persist()
        self.refresh()

    def toggle_file_hf(self, scan) -> None:  # noqa: D401
        """Per-file box on the result page. Not remembered, and not a rule change."""
        already_written = self.written and str(scan.path) not in self.write_errors
        if already_written or self.writing or not scan.hf_found:
            return
        scan.hf_keep = not scan.hf_keep
        self.refresh()

    def toggle_file_hf_confirm(self, scan) -> None:
        """「确认删除 / 撤销确认」 for one file's blocks found by repetition.
        Not remembered, not a rule change; nothing changes once written."""
        if self.writing:
            return
        already_written = self.written and str(scan.path) not in self.write_errors
        set_file_hf_confirmed(scan, not scan.hf_confirmed, written=already_written)
        self.refresh()

    def apply_prefix_input(self, *, update_notice: bool = True) -> str:
        """Sanitize the prefix field, update the box, and maybe set a short notice.

        ``persist_now`` calls this with ``update_notice=False`` so a just-shown
        「已去掉…」 tip is not cleared by a second sanitize of the already-clean value.
        """
        raw = self.output_prefix_var.get()
        cleaned, removed = sanitize_output_prefix(raw)
        if cleaned != raw:
            self.output_prefix_var.set(cleaned)
        if update_notice:
            self.prefix_notice = MSG_PREFIX_CLEANED if removed else None
        return cleaned

    def persist_now(self) -> None:
        self._cancel_job("_persist_job")
        self._persist_dirty = False
        if self.shoot:
            return
        prev_failed = bool(getattr(self, "save_failed", False))
        prefix = self.apply_prefix_input(update_notice=False)
        ok = save_session(
            self.ruleset.rules,
            self.lib_checked,
            self.output_var.get().strip() or str(default_output_dir()),
            remove_hf=self.remove_hf,
            add_watermark=self.add_watermark,
            output_prefix=prefix,
        )
        self.save_failed = not ok
        if (
            self.save_failed != prev_failed
            and not getattr(self, "_closing", False)
            and hasattr(self, "main_view")
        ):
            self.refresh()

    def schedule_persist(self, delay_ms: int = 250) -> None:
        if self.shoot:
            return
        self._persist_dirty = True
        self._cancel_job("_persist_job")
        try:
            self._persist_job = self.root.after(delay_ms, self.flush_persist)
        except (AttributeError, tk.TclError):
            self._persist_job = None
            self.flush_persist()

    def flush_persist(self) -> None:
        self._cancel_job("_persist_job")
        if not getattr(self, "_persist_dirty", False):
            return
        self._persist_dirty = False
        self.persist_now()

    def dismiss_first_run(self) -> None:
        self.first_run_hint = False
        self.refresh()

    def open_settings_location(self) -> None:
        result = reveal_directory(settings_dir())
        if result.copied:
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(result.path)
            except tk.TclError:
                pass
        self.settings_open_msg = result.message
        if self.screen == "rules":
            self.refresh()

    def _show_corrupt_dialog(self) -> None:
        name = self.corrupt_name
        extra = MSG_BAD_FILE.format(name=name) if name else None
        status_var = tk.StringVar(value="")

        def on_stay(_v) -> None:
            self.open_settings_location()
            status_var.set(self.settings_open_msg or "")

        prompt_dialog(
            self.root,
            MSG_BAD_TITLE,
            MSG_BAD_BODY,
            [("打开保存位置", "open", "normal"), ("知道了", "ok", "primary")],
            extra=extra,
            extra_mono=True,
            fonts=self.fonts,
            focus="ok",
            stay_values=("open",),
            on_stay=on_stay,
            status_var=status_var,
        )

    def ask_restore_defaults(self) -> None:
        n, x = changed_from_defaults(self.ruleset.rules, desktop=True)
        if n == 0:
            prompt_dialog(
                self.root,
                MSG_RESET_TITLE,
                MSG_RESET_SAME,
                [("知道了", "ok", "default")],
                fonts=self.fonts,
                focus="ok",
            )
            return
        choice = prompt_dialog(
            self.root,
            MSG_RESET_TITLE,
            reset_body(n, x),
            [("取消", "cancel", "default"), (MSG_RESET_CONFIRM, "reset", "danger")],
            fonts=self.fonts,
            focus="cancel",
        )
        if choice != "reset":
            return
        meta = {"lib_checked": list(self.lib_checked), "remove_hf": self.remove_hf}
        self.ruleset.restore_defaults(label=MSG_RESET_DONE, desktop=True, meta=meta)
        self._drafts().clear()
        self.lib_checked = default_library_checked()
        self.remove_hf = True
        self.remove_hf_var.set(True)
        self.persist_now()
        self._arm_undo_expiry()
        self.refresh()

    def toggle_rule(self, index: int, enabled: bool) -> None:
        if 0 <= index < len(self.ruleset.rules):
            self.ruleset.set_enabled(index, enabled)
            self.schedule_persist()
            if self.screen == "rules" and self.rules_page == "list":
                updater = getattr(self.rules_view, "update_list_row", None)
                if callable(updater) and updater(index):
                    return
            if self.screen == "main" and self.main_step == 1:
                updater = getattr(self.main_view, "update_rule_toggles", None)
                if callable(updater) and updater():
                    return
            self.refresh()

    def show_rules(self) -> None:
        self.rules_return_to_main = False
        self.rules_page = "list"
        self.show("rules")

    def show_rules_page(self, page: str) -> None:
        self.rules_page = page
        self.show("rules")

    def _exit_rule_editor(self) -> None:
        if self.rules_return_to_main:
            self.rules_return_to_main = False
            self.rules_page = "list"
            self.main_step = 1
            self.show("main")
            return
        self.rules_page = "list"
        self.refresh()

    def _drafts(self) -> dict:
        if self._editor_drafts is None:
            self._editor_drafts = {}
        return self._editor_drafts

    def _fresh_rule_form(self, index: int | None) -> dict:
        if isinstance(index, int) and 0 <= index < len(self.ruleset.rules):
            rule = self.ruleset.rules[index]
            if rule_capability(rule).tier == CAP_CUSTOM_PATTERN:
                mode = infer_input_mode(rule)
                inner = strip_pattern_wrapper(rule.pattern) if mode == MODE_ADVANCED else None
                form = _empty_rule_form()
                form.update(
                    {
                        "index": index,
                        "name": rule.name,
                        "input_mode": mode,
                        "examples": "\n".join(rule.examples),
                        "placeholder": rule.placeholder,
                        "case_sensitive": rule.case_sensitive,
                        "replacement": rule.replacement_text(),
                        "template": mode == MODE_TEMPLATE,
                        "advanced": inner,
                        "adv_open": mode == MODE_ADVANCED,
                    }
                )
                return form
        return _empty_rule_form()

    def _fresh_word_form(self, index: int | None) -> dict:
        if isinstance(index, int) and 0 <= index < len(self.ruleset.rules):
            rule = self.ruleset.rules[index]
            if rule_capability(rule).tier == CAP_WORDLIST:
                return {
                    "index": index,
                    "name": rule.name,
                    "words": list(rule.terms),
                    "sel": [],
                    "incoming": "",
                    "message": None,
                    "snap": None,
                    "snap_at": None,
                    "snap_stack": [],
                    "case_sensitive": False if rule.name == PROTOCOL_LIST_NAME else bool(rule.case_sensitive),
                    "test": "",
                    "kind": "plan" if rule.name == PROTOCOL_LIST_NAME else "words",
                    "replacement": rule.replacement_text(),
                }
        return _empty_word_form()

    def _stash_editor_draft(self) -> None:
        rv = getattr(self, "rules_view", None)
        if rv is not None and hasattr(rv, "flush_pending_edits"):
            try:
                rv.flush_pending_edits()
            except tk.TclError:
                pass
        page = self.rules_page
        drafts = self._drafts()
        if page == "edit":
            self.rule_form = retain_editor_draft(self.rule_form)
            index = self.rule_form.get("index")
            baseline = self._fresh_rule_form(index)
            if _form_has_unsaved_edits("edit", self.rule_form, baseline):
                snap = copy.deepcopy(self.rule_form)
                snap.pop("_draft_restored", None)
                drafts[("edit", index)] = snap
            else:
                drafts.pop(("edit", index), None)
        elif page == "words":
            self.word_form = retain_editor_draft(self.word_form)
            index = self.word_form.get("index")
            baseline = self._fresh_word_form(index)
            if _form_has_unsaved_edits("words", self.word_form, baseline):
                snap = copy.deepcopy(self.word_form)
                snap.pop("_draft_restored", None)
                drafts[("words", index)] = snap
            else:
                drafts.pop(("words", index), None)

    def discard_editor_draft(self) -> None:
        page = self.rules_page
        drafts = self._drafts()
        if page == "edit":
            index = self.rule_form.get("index")
            drafts.pop(("edit", index), None)
            self.rule_form = self._fresh_rule_form(index)
            self.refresh()
        elif page == "words":
            index = self.word_form.get("index")
            drafts.pop(("words", index), None)
            self.word_form = self._fresh_word_form(index)
            self.refresh()

    def rules_back(self) -> None:
        if self.rules_page != "list":
            self._stash_editor_draft()
            self._exit_rule_editor()
            return
        self.rules_return_to_main = False
        self.main_step = 1 if self.files else 0
        self.show("main")

    def new_rule(self) -> None:
        key = ("edit", None)
        drafts = self._drafts()
        if key in drafts:
            self.rule_form = copy.deepcopy(drafts[key])
            self.rule_form["_draft_restored"] = True
        else:
            self.rule_form = _empty_rule_form()
        self.rules_page = "edit"
        self.refresh()

    def new_words(self) -> None:
        key = ("words", None)
        drafts = self._drafts()
        if key in drafts:
            self.word_form = copy.deepcopy(drafts[key])
            self.word_form["_draft_restored"] = True
        else:
            self.word_form = _empty_word_form()
        self.rules_page = "words"
        self.refresh()

    def edit_rule(self, index: int) -> None:
        if not (0 <= index < len(self.ruleset.rules)):
            return
        rule = self.ruleset.rules[index]
        cap = rule_capability(rule)
        drafts = self._drafts()
        if cap.tier == CAP_WORDLIST:
            key = ("words", index)
            if key in drafts:
                self.word_form = copy.deepcopy(drafts[key])
                self.word_form["index"] = index
                self.word_form["_draft_restored"] = True
            else:
                self.word_form = self._fresh_word_form(index)
            self.rules_page = "words"
            self.refresh()
            return
        if cap.tier == CAP_DETECTOR:
            self.detector_form = {"index": index}
            self.rules_page = "detector"
            self.refresh()
            return
        if cap.tier == CAP_BUILTIN_LOCKED:
            self.builtin_form = {
                "index": index,
                "replacement": rule.replacement_text(),
                "test": "",
                "preview_mode": "orig",
            }
            self.rules_page = "builtin"
            self.refresh()
            return
        if cap.tier == CAP_CUSTOM_PATTERN:
            key = ("edit", index)
            if key in drafts:
                self.rule_form = copy.deepcopy(drafts[key])
                self.rule_form["index"] = index
                self.rule_form["_draft_restored"] = True
            else:
                self.rule_form = self._fresh_rule_form(index)
            self.rules_page = "edit"
            self.refresh()

    def edit_rule_by_name(self, name: str, *, return_to_main: bool = False) -> None:
        index = self.ruleset.find_index(name)
        if index is None:
            return
        self.rules_return_to_main = bool(return_to_main)
        self.edit_rule(index)
        self.show("rules")

    def save_builtin_rule(self) -> None:
        index = self.builtin_form.get("index")
        if index is None or not (0 <= index < len(self.ruleset.rules)):
            return
        replacement = (self.builtin_form.get("replacement") or "").strip()
        self.ruleset.update_replacement(index, replacement)
        self.persist_now()
        self._arm_undo_expiry()
        self._exit_rule_editor()

    def toggle_detector_in_form(self, enabled: bool) -> None:
        index = self.detector_form.get("index")
        if index is None or not (0 <= index < len(self.ruleset.rules)):
            return
        self.ruleset.set_enabled(index, bool(enabled))
        self.persist_now()
        self.refresh()

    def reset_single_rule(self, index: int) -> None:
        if not self.ruleset.reset_rule(index, desktop=True):
            return
        drafts = self._drafts()
        drafts.pop(("edit", index), None)
        drafts.pop(("words", index), None)
        self.persist_now()
        self._arm_undo_expiry()
        reloaded = (
            (self.rules_page == "builtin" and self.builtin_form.get("index") == index)
            or (self.rules_page == "words" and self.word_form.get("index") == index)
            or (self.rules_page == "edit" and self.rule_form.get("index") == index)
            or (self.rules_page == "detector" and self.detector_form.get("index") == index)
        )
        if reloaded:
            self.edit_rule(index)
        else:
            self.refresh()
        label = self.ruleset.undo_label()
        if label:
            self._show_toast(label, self.undo_rules)

    def clear_sample_words(self) -> None:
        form = self.word_form
        name = (form.get("name") or "").strip()
        defaults = {w.strip().lower() for w in SAMPLE_WORDLIST_DEFAULTS.get(name, ())}
        if not defaults:
            return
        words = list(form.get("words") or [])
        remaining = [w for w in words if w.strip().lower() not in defaults]
        if len(remaining) == len(words):
            return
        self._push_word_undo(form, words)
        form["words"] = remaining
        form["sel"] = []
        form["message"] = ("n", "已清除示例词，请添加你的真实名称。10 分钟内可撤销。")
        self.refresh()

    def _destroy_toast(self, attr: str) -> None:
        toast = getattr(self, attr, None)
        if toast is not None:
            try:
                toast.destroy()
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def _measure_footer_height(self) -> int:
        candidates = []
        screen = getattr(self, "screen", "main")
        if screen == "main":
            mv = getattr(self, "main_view", None)
            if mv is not None:
                if getattr(self, "main_step", 0) == 0:
                    anchor = getattr(mv, "_next_btn", None)
                    if anchor is not None:
                        try:
                            candidates.append(anchor.master.master.master)
                        except AttributeError:
                            pass
                else:
                    inner = getattr(mv, "_scan_inner", None)
                    if inner is not None:
                        try:
                            candidates.append(inner.master)
                        except AttributeError:
                            pass
        for foot in candidates:
            if not _widget_alive(foot):
                continue
            try:
                if not foot.winfo_ismapped():
                    continue
                h = int(foot.winfo_height())
                if h <= 1:
                    h = int(foot.winfo_reqheight())
                if 40 <= h <= 240:
                    return h
            except (tk.TclError, TypeError, ValueError):
                continue
        return 0

    def _toast_y_offset(self, *, above_undo: bool = False) -> int:
        is_step1 = getattr(self, "screen", "main") == "main" and getattr(self, "main_step", 0) == 0
        default_y = -92 if is_step1 else -68
        footer_h = self._measure_footer_height()
        base_y = min(default_y, -(footer_h + 10)) if footer_h > 0 else default_y
        if above_undo and _widget_alive(self._undo_toast):
            try:
                undo_h = int(self._undo_toast.winfo_reqheight())
            except (tk.TclError, AttributeError, TypeError, ValueError):
                undo_h = 40
            return base_y - max(40, undo_h) - 8
        return base_y

    def _show_toast(self, text: str, undo_cmd=None, *, delay_ms: int | None = None) -> None:
        if undo_cmd is not None:
            self._destroy_toast("_undo_toast")
            y_offset = self._toast_y_offset(above_undo=False)
            created: list = []

            def on_undo_close() -> None:
                if created and self._undo_toast is created[0]:
                    self._undo_toast = None

            base_kwargs = {"delay_ms": delay_ms} if delay_ms is not None else {}
            try:
                toast = show_toast(
                    self.root,
                    text,
                    undo_cmd,
                    y_offset=y_offset,
                    on_close=on_undo_close,
                    **base_kwargs,
                )
            except TypeError:
                toast = show_toast(self.root, text, undo_cmd, **base_kwargs)
                try:
                    toast.place_configure(y=y_offset)
                except tk.TclError:
                    pass
            created.append(toast)
            self._undo_toast = toast
            if _widget_alive(self._notice_toast):
                try:
                    self._notice_toast.place_configure(y=self._toast_y_offset(above_undo=True))
                except tk.TclError:
                    pass
            return

        self._destroy_toast("_notice_toast")
        y_offset = self._toast_y_offset(above_undo=True)
        created_notice: list = []

        def on_notice_close() -> None:
            if created_notice and self._notice_toast is created_notice[0]:
                self._notice_toast = None

        if show_notice_toast is not None:
            notice_kwargs = {"delay_ms": delay_ms} if delay_ms is not None else {}
            try:
                toast = show_notice_toast(
                    self.root,
                    text,
                    y_offset=y_offset,
                    on_close=on_notice_close,
                    **notice_kwargs,
                )
            except TypeError:
                toast = show_notice_toast(self.root, text, **notice_kwargs)
                try:
                    toast.place_configure(y=y_offset)
                except tk.TclError:
                    pass
            created_notice.append(toast)
            self._notice_toast = toast
            return

        from doc_redactor.gui.theme import INK

        toast = tk.Frame(self.root, bg=INK, padx=12, pady=8)
        tk.Label(toast, text=text, bg=INK, fg="#ffffff", wraplength=380, justify="left").pack(side="left")

        def hide() -> None:
            try:
                toast.destroy()
            except tk.TclError:
                pass
            on_notice_close()

        ttk.Button(toast, text="知道了", command=hide).pack(side="left", padx=(12, 0))
        toast.place(relx=1, rely=1, x=-16, y=y_offset, anchor="se")
        toast.after(delay_ms if delay_ms is not None else 6000, hide)
        created_notice.append(toast)
        self._notice_toast = toast

    def delete_rule(self, index: int) -> None:
        if not (0 <= index < len(self.ruleset.rules)):
            return
        cap = rule_capability(self.ruleset.rules[index])
        if not cap.can_delete:
            reason = cap.delete_lock_reason or "这条规则为系统必选，不能删除；如需暂不使用请在列表取消勾选。"
            self._show_toast(reason)
            return
        rule = self.ruleset.delete(index)
        self._drafts().clear()
        self.persist_now()
        self.refresh()
        self._show_toast(
            f"已删除「{rule.name}」。10 分钟内可撤销。",
            self.undo_rules,
        )
        self._arm_undo_expiry()

    def _arm_undo_expiry(self) -> None:
        if self._undo_job is not None:
            try:
                self.root.after_cancel(self._undo_job)
            except tk.TclError:
                pass
        self._undo_job = self.root.after(int(UNDO_TTL_SECONDS * 1000), self._expire_undo)

    def _expire_undo(self) -> None:
        self._undo_job = None
        self.ruleset.undo_label()
        self._destroy_toast("_undo_toast")
        if self.screen == "rules":
            self.refresh()

    def undo_rules(self) -> None:
        ok, meta = self.ruleset.undo_with_meta()
        if ok:
            self._drafts().clear()
        if ok and isinstance(meta, dict):
            if "lib_checked" in meta:
                self.lib_checked = list(meta["lib_checked"])
            if "remove_hf" in meta:
                self.remove_hf = bool(meta["remove_hf"])
                self.remove_hf_var.set(self.remove_hf)
        self.persist_now()
        if self._undo_job is not None:
            try:
                self.root.after_cancel(self._undo_job)
            except tk.TclError:
                pass
            self._undo_job = None
        self._destroy_toast("_undo_toast")
        if self.screen == "rules" and self.rules_page in {"builtin", "words", "edit", "detector"}:
            active_form = {
                "builtin": self.builtin_form,
                "words": self.word_form,
                "edit": self.rule_form,
                "detector": self.detector_form,
            }[self.rules_page]
            idx = active_form.get("index")
            if isinstance(idx, int) and 0 <= idx < len(self.ruleset.rules):
                self.edit_rule(idx)
                return
            self.rules_page = "list"
        self.refresh()

    def cancel_rule_edit(self) -> None:
        self._stash_editor_draft()
        self._exit_rule_editor()

    def save_rule(self) -> None:
        form = self.rule_form
        index = form.get("index")
        existing = None
        if index is not None:
            if not (0 <= index < len(self.ruleset.rules)):
                return
            existing = self.ruleset.rules[index]
            existing_cap = rule_capability(existing)
            if not existing_cap.can_edit_matching:
                return
            if not existing_cap.can_edit_name:
                form["name"] = existing.name
        name = form.get("name", "").strip()
        if index is None and form.get("overwrite") and name:
            target_idx = self.ruleset.find_index(name)
            if target_idx is not None and not rule_capability(self.ruleset.rules[target_idx]).can_edit_matching:
                return
        mode = _effective_rule_input_mode(form)
        ev = evaluate_rule_form(
            name=form.get("name", ""),
            examples_text=form.get("examples", ""),
            placeholder=form.get("placeholder", ""),
            test_text=form.get("test", ""),
            existing_names=self.ruleset.names(),
            overwrite=bool(form.get("overwrite")),
            case_sensitive=bool(form.get("case_sensitive")),
            template=form.get("template_kind") if (mode == MODE_TEMPLATE or form.get("template")) else None,
            template_letters=_safe_int(form.get("letters"), 3),
            template_sep=form.get("sep", "-"),
            template_digits=_safe_int(form.get("digits"), 4),
            template_digits2=_safe_int(form.get("digits2"), 0),
            advanced=form.get("advanced"),
            input_mode=mode,
            editing_name=None if existing is None else existing.name,
        )
        if not ev.can_save:
            self.refresh()
            return
        raw_examples = [line.strip() for line in form.get("examples", "").splitlines() if line.strip()]
        if mode == MODE_EXAMPLES:
            examples = raw_examples
            placeholder = ""
        elif mode == MODE_PLACEHOLDER:
            examples = []
            placeholder = (form.get("placeholder") or "").strip()
        elif mode == MODE_TEMPLATE:
            examples = []
            placeholder = ""
        else:
            examples = raw_examples
            placeholder = ""
        enabled = existing.enabled if existing is not None else True
        extra_flags = existing.extra_flags if existing is not None else 0
        rule = Rule(
            name=name,
            kind=KIND_PATTERN,
            enabled=enabled,
            examples=examples,
            placeholder=placeholder,
            pattern=ev.pattern,
            case_sensitive=bool(form.get("case_sensitive")),
            extra_flags=extra_flags,
            replacement=form.get("replacement") or "",
        )
        if index is not None:
            self.ruleset.replace(index, rule)
        else:
            self.ruleset.add(rule, overwrite=bool(form.get("overwrite")))
        self._drafts().pop(("edit", index), None)
        form.pop("_draft_restored", None)
        self.persist_now()
        self._exit_rule_editor()

    def _push_word_undo(self, form: dict, words: list[str]) -> None:
        now = time.monotonic()
        stack = form.get("snap_stack")
        if not isinstance(stack, list):
            stack = []
            if form.get("snap") is not None:
                legacy_at = form.get("snap_at")
                ts = float(legacy_at) if legacy_at is not None else now
                if now - ts < UNDO_TTL_SECONDS:
                    stack.append((list(form["snap"]), ts))
            form["snap_stack"] = stack
        stack[:] = [entry for entry in stack if now - float(entry[1]) < UNDO_TTL_SECONDS]
        stack.append((list(words), now))
        if len(stack) > _WORD_UNDO_STACK_MAX:
            del stack[:-_WORD_UNDO_STACK_MAX]
        _sync_word_undo_fields(form)
        self._arm_word_undo_expiry()

    def add_word_lines(self, raw: str) -> None:
        form = self.word_form
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            form["message"] = ("n", "请先写要加的词，每行一个。")
            self.refresh()
            return
        self._push_word_undo(form, list(form.get("words") or []))
        merged, added, skipped = add_words(form.get("words") or [], lines, case_sensitive=bool(form.get("case_sensitive")))
        form["words"] = merged
        if skipped:
            form["message"] = ("warn", word_dup_message(skipped, added))
            form["incoming"] = "\n".join(skipped) if skipped else ""
        else:
            form["message"] = ("ok", word_dup_message(skipped, added))
            form["incoming"] = ""
        self.refresh()

    def delete_selected_words(self) -> None:
        form = self.word_form
        sel = set(form.get("sel") or [])
        if not sel:
            return
        words = list(form.get("words") or [])
        self._push_word_undo(form, words)
        n = len(sel)
        form["words"] = [w for i, w in enumerate(words) if i not in sel]
        form["sel"] = []
        form["message"] = ("n", f"已删除 {n} 个词。10 分钟内可撤销。")
        self.refresh()

    def _arm_word_undo_expiry(self, delay_ms: int | None = None) -> None:
        self._cancel_job("_word_undo_job")
        if delay_ms is None:
            form = self.word_form
            stack = form.get("snap_stack")
            if isinstance(stack, list) and stack:
                remaining = UNDO_TTL_SECONDS - (time.monotonic() - float(stack[0][1]))
                delay_ms = max(1, int(remaining * 1000))
            else:
                delay_ms = int(UNDO_TTL_SECONDS * 1000)
        try:
            self._word_undo_job = self.root.after(max(1, int(delay_ms)), self._expire_word_undo)
        except (AttributeError, tk.TclError):
            self._word_undo_job = None

    def _expire_word_undo(self) -> None:
        self._word_undo_job = None
        form = self.word_form
        now = time.monotonic()
        stack = form.get("snap_stack")
        if isinstance(stack, list):
            stack[:] = [entry for entry in stack if now - float(entry[1]) < UNDO_TTL_SECONDS]
            _sync_word_undo_fields(form)
            if stack:
                remaining = UNDO_TTL_SECONDS - (now - float(stack[0][1]))
                self._arm_word_undo_expiry(max(1, int(remaining * 1000)))
        else:
            snap_at = form.get("snap_at")
            if snap_at is None or now - float(snap_at) >= UNDO_TTL_SECONDS:
                form["snap"] = None
                form["snap_at"] = None
        if self.screen == "rules" and self.rules_page == "words":
            self.refresh()

    def undo_words(self) -> None:
        form = self.word_form
        now = time.monotonic()
        restored: list[str] | None = None
        stack = form.get("snap_stack")
        if isinstance(stack, list) and stack:
            while stack:
                words_snap, saved_at = stack.pop()
                if now - float(saved_at) < UNDO_TTL_SECONDS:
                    restored = list(words_snap)
                    break
            stack[:] = [entry for entry in stack if now - float(entry[1]) < UNDO_TTL_SECONDS]
            _sync_word_undo_fields(form)
        elif form.get("snap") is not None:
            saved_at = form.get("snap_at")
            if saved_at is None or now - float(saved_at) < UNDO_TTL_SECONDS:
                restored = list(form["snap"])
            form["snap"] = None
            form["snap_at"] = None
        else:
            return
        if restored is None:
            self._cancel_job("_word_undo_job")
            if self.screen == "rules" and self.rules_page == "words":
                self.refresh()
            return
        form["words"] = restored
        form["sel"] = []
        form["message"] = ("n", "已撤销上一步。")
        if isinstance(stack, list) and stack:
            remaining = UNDO_TTL_SECONDS - (now - float(stack[0][1]))
            self._arm_word_undo_expiry(max(1, int(remaining * 1000)))
        else:
            self._cancel_job("_word_undo_job")
        self.refresh()

    def import_word_file(self) -> None:
        path = filedialog.askopenfilename(title="从文本文件导入", filetypes=[("文本", "*.txt *.csv"), ("所有文件", "*.*")])
        if not path:
            return
        file_path = Path(path)
        text: str | None = None
        try:
            text = file_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = file_path.read_text(encoding="gb18030")
            except (OSError, UnicodeDecodeError):
                text = None
        except OSError:
            text = None
        if text is None:
            self.word_form["message"] = (
                "err",
                "这个词表文件读不了，请确认为 UTF-8 或 GBK 编码的文本/CSV 文件。",
            )
            self.refresh()
            return
        self.add_word_lines(text)

    def save_words(self) -> None:
        form = self.word_form
        index = form.get("index")
        existing = (
            self.ruleset.rules[index]
            if isinstance(index, int) and 0 <= index < len(self.ruleset.rules)
            else None
        )
        if existing is not None and not rule_capability(existing).can_edit_name:
            form["name"] = existing.name
        name = (form.get("name") or "").strip()
        words = form.get("words") or []
        if not name:
            form["message"] = ("err", "请先填写词表名。")
            self.refresh()
            return
        if any(
            (index is None or i != index) and existing_rule.name == name
            for i, existing_rule in enumerate(self.ruleset.rules)
        ):
            form["message"] = ("err", f"已经有一条叫「{name}」的规则了。请换个名字。")
            self.refresh()
            return
        if not words:
            form["message"] = ("err", "词表里还没有词，请先添加至少一个词。")
            self.refresh()
            return
        if name == PROTOCOL_LIST_NAME:
            form["case_sensitive"] = False
        rule = Rule(
            name=name,
            kind=KIND_WORDLIST,
            enabled=True,
            terms=list(words),
            case_sensitive=bool(form.get("case_sensitive")),
            replacement=form.get("replacement") or "",
        )
        if index is None:
            self.ruleset.add(rule)
        else:
            self.ruleset.replace(index, rule)
        self._drafts().pop(("words", index), None)
        form.pop("_draft_restored", None)
        self.persist_now()
        self._exit_rule_editor()

    def show_library(self) -> None:
        items = common_library()
        if len(self.lib_checked) != len(items):
            self.lib_checked = default_library_checked()
        self.rules_page = "lib"
        self.refresh()

    def toggle_library(self, index: int) -> None:
        items = common_library()
        self.lib_checked = apply_library_toggle(items, self.lib_checked, index)
        self.schedule_persist()
        self.refresh()

    def add_library(self) -> None:
        added = self.ruleset.add_from_library(common_library(), self.lib_checked)
        if added > 0:
            self.persist_now()
            self._arm_undo_expiry()
        self.rules_page = "list"
        self.refresh()
        if added == 0:
            self._show_toast("所选规则都已在「我的规则」里，没有重复添加。")
        else:
            self._show_toast(f"已添加 {added} 条规则到「我的规则」。", self.undo_rules)

    def browse_import(self) -> None:
        path = filedialog.askopenfilename(title="导入规则", filetypes=[("YAML", "*.yaml *.yml"), ("所有文件", "*.*")])
        if not path:
            return
        self.import_preview = self.ruleset.preview_import(path)
        self.rules_page = "import"
        self.refresh()

    def confirm_import(self) -> None:
        if self.import_preview is None:
            return
        self.ruleset.apply_import(self.import_preview)
        self._drafts().clear()
        self.persist_now()
        self.rules_page = "list"
        self.refresh()

    def export_rules_dialog(self) -> None:
        choice = radio_dialog(
            self.root,
            "导出规则",
            MSG_EXPORT_BODY,
            list(_EXPORT_CHOICES),
            default="all",
            ok_label="导出…",
            cancel_label="取消",
        )
        if not choice:
            return
        path = filedialog.asksaveasfilename(
            title="导出规则",
            defaultextension=".yaml",
            filetypes=[("YAML", "*.yaml *.yml")],
        )
        if not path:
            return
        try:
            self.ruleset.save(path, only_enabled=(choice == "enabled"))
        except OSError:
            self._show_toast("规则文件没能导出，请检查目录写入权限或更换保存位置。")
        else:
            self._show_toast("已导出规则文件。")

    def start_scan(self) -> None:
        if self.running or self.writing or not self.files or not self.ruleset.enabled_rules():
            return
        self.flush_persist()
        self._check_output()
        if self.output_error:
            self.refresh()
            return
        self._cancel_job("_scan_poll_job")
        self._cancel_job("_scan_spinner_job")
        self.scan_generation = bump_generation(self.scan_generation)
        ticket = ScanTicket(self.scan_generation)
        cancel_event = Event()
        scan_queue: queue.Queue = queue.Queue()
        paths = list(self.files)
        self.cancel_event = cancel_event
        self._scan_queue = scan_queue
        self.running = True
        self.cancelled = False
        self.written = False
        self.write_errors = {}
        self.write_notes = {}
        self.note_cleared = False
        self.main_step = 1
        self.file_status = ["pending"] * len(self.files)
        self.scan_started_at = time.monotonic()
        self.scan_current_file = paths[0].name if paths else ""
        self.scan_detail = ""
        self._last_scan_tick_sec = 0
        if not self.shoot:
            self.scan_progress_visible = False
            try:
                self._scan_spinner_job = self.root.after(150, self._reveal_scan_progress)
            except (AttributeError, tk.TclError):
                self._scan_spinner_job = None
                self.scan_progress_visible = True
        else:
            self.scan_progress_visible = True
        self.show("main")
        engine = self.ruleset.to_engine()
        remove_hf = self.remove_hf

        def worker(
            cancel_event: Event = cancel_event,
            scan_queue: queue.Queue = scan_queue,
            ticket: ScanTicket = ticket,
        ) -> None:
            def progress(index, path, status):
                mapped = {"running": "running", "ok": "scanned", "nohit": "scanned", "fail": "fail"}.get(status, status)
                name = Path(path).name if path else ""
                scan_queue.put(("progress", ticket, index, mapped, name))

            def detail(index, path, text):
                name = Path(path).name if path else ""
                scan_queue.put(("detail", ticket, index, name, str(text or "")))

            scan_kwargs = {
                "cancel": cancel_event,
                "progress": progress,
                "remove_hf": remove_hf,
            }
            try:
                sig = inspect.signature(scan_paths)
                if "detail" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    scan_kwargs["detail"] = detail
            except (TypeError, ValueError):
                scan_kwargs["detail"] = detail

            try:
                results = scan_paths(paths, engine, **scan_kwargs)
            except Exception as exc:
                scan_queue.put(("error", ticket, str(exc)))
            else:
                scan_queue.put(("done", ticket, results))

        try:
            self._scan_poll_job = self.root.after(30, self._poll_scan_queue)
        except tk.TclError:
            self._scan_poll_job = None
        Thread(target=worker, daemon=True).start()

    def _poll_scan_queue(self) -> None:
        self._scan_poll_job = None
        q = self._scan_queue
        if q is None:
            return
        progressed = False
        finished = False
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            ticket = item[1]
            if not is_current(ticket, self.scan_generation):
                continue
            if kind == "progress":
                index, mapped = item[2], item[3]
                name = item[4] if len(item) > 4 else ""
                if 0 <= index < len(self.file_status):
                    self.file_status[index] = mapped
                    finished_name = name or (self.files[index].name if 0 <= index < len(self.files) else "")
                    if mapped == "running":
                        if finished_name:
                            self.scan_current_file = finished_name
                        self.scan_detail = ""
                    elif mapped in {"scanned", "fail"}:
                        if not self.scan_current_file or self.scan_current_file == finished_name:
                            next_running = next(
                                (
                                    self.files[i].name
                                    for i, st in enumerate(self.file_status)
                                    if st == "running" and i < len(self.files)
                                ),
                                "",
                            )
                            self.scan_current_file = next_running
                            self.scan_detail = ""
                    progressed = True
            elif kind == "detail":
                index, name, detail_text = item[2], item[3], item[4]
                if name:
                    self.scan_current_file = name
                elif 0 <= index < len(self.files):
                    self.scan_current_file = self.files[index].name
                self.scan_detail = detail_text
                progressed = True
            elif kind == "done":
                results = item[2]
                finished = True
                self._scan_queue = None
                self._scan_done(results, ticket)
                return
            elif kind == "error":
                finished = True
                self._scan_queue = None
                self._scan_error(ticket)
                return
        if self.running and self.scan_started_at is not None:
            elapsed_sec = int(max(0.0, time.monotonic() - self.scan_started_at))
            if elapsed_sec != self._last_scan_tick_sec:
                self._last_scan_tick_sec = elapsed_sec
                progressed = True
        if progressed:
            updater = getattr(self.main_view, "update_scan_progress", None)
            if not (callable(updater) and updater()):
                self.refresh()
        if self.running and not finished and self._scan_queue is q:
            try:
                self._scan_poll_job = self.root.after(30, self._poll_scan_queue)
            except tk.TclError:
                pass

    def _reveal_scan_progress(self) -> None:
        self._scan_spinner_job = None
        if self.running and not self.scan_progress_visible:
            self.scan_progress_visible = True
            self.refresh()

    def _clear_scan_progress_state(self) -> None:
        self._cancel_job("_scan_spinner_job")
        self.scan_progress_visible = True
        self.scan_started_at = None
        self.scan_current_file = ""
        self.scan_detail = ""
        self._last_scan_tick_sec = -1

    def _scan_error(self, ticket: ScanTicket) -> None:
        if not is_current(ticket, self.scan_generation):
            return
        self.running = False
        self.cancelled = True
        self._clear_scan_progress_state()
        self.scans = discard_scan_results(self.scans)
        self.file_status = ["cancelled" for _ in self.file_status]
        self.main_step = 1
        self.refresh()
        self._show_toast("扫描过程出错，已停止扫描。请检查文件后重试。")

    def cancel_scan(self) -> None:
        self.scan_generation = bump_generation(self.scan_generation)
        if self.cancel_event is not None:
            self.cancel_event.set()
        self._cancel_job("_scan_poll_job")
        self._scan_queue = None
        self.running = False
        self.cancelled = True
        self._clear_scan_progress_state()
        self.scans = discard_scan_results(self.scans)
        self.file_status = ["cancelled" for _ in self.file_status]
        self.main_step = 1
        self.refresh()

    def _scan_done(self, results: list[FileScan], ticket: ScanTicket) -> None:
        if not is_current(ticket, self.scan_generation):
            return
        if self.cancelled:
            self._clear_scan_progress_state()
            self.scans = discard_scan_results(results)
            return
        self.running = False
        self._clear_scan_progress_state()
        signature = session_signature(self.files, self.ruleset.rules, self.remove_hf)
        outcome = apply_unchecks(results, self.uncheck_memory, signature)
        self.note_cleared = outcome == "cleared"
        self.uncheck_memory = None
        self._uncheck_files_sig = None
        self._uncheck_rules_sig = None
        self.from_result = False
        self.scans = results
        self.file_status = [
            "fail" if s.status == "fail" else ("scanned" if s.status != "cancelled" else "cancelled") for s in results
        ]
        self.selected = 0 if results else "all"
        self.preview_mode = "orig"
        self.hide_text = False
        self.selected_cat = None
        self.current_hit = None
        self.pdf_page = 0
        self.sheet_tab = 0
        self.pdf_view = "auto"
        self.zoom_mode = "适应窗口"
        self.draw_mode = False
        self._manual_undo: list = []
        self._manual_redo: list = []
        self.written = False
        self.write_errors = {}
        self.write_notes = {}
        self.batch_dir = None
        self.show("result")

    def back_to_files(self) -> None:
        self.request_leave(STEP_FILES)

    def back_to_rules(self) -> None:
        self.request_leave(STEP_RULES)

    def category_order(self) -> list[str]:
        names = []
        for rule in self.ruleset.rules:
            if rule.name not in names:
                names.append(rule.name)
        for scan in self.scans:
            for hit in scan.hits:
                if hit.category not in names:
                    names.append(hit.category)
        return names

    def marker(self, category: str) -> str:
        order = self.category_order()
        try:
            return marker_for(order.index(category))
        except ValueError:
            return "①"

    def _ensure_hit_index(self) -> tuple[dict[int, LocatedHit], dict[int, int]]:
        scans = self.scans
        key = tuple(
            (id(s), id(s.hits), len(s.hits), s.hits[0].hit_id if s.hits else 0, s.hits[-1].hit_id if s.hits else 0)
            for s in scans
        )
        if getattr(self, "_hit_index_key", None) != key:
            hit_index: dict[int, LocatedHit] = {}
            scan_index: dict[int, int] = {}
            for i, scan in enumerate(scans):
                for hit in scan.hits:
                    hid = hit.hit_id
                    if hid not in hit_index:
                        hit_index[hid] = hit
                        scan_index[hid] = i
            self._hit_index = hit_index
            self._hit_scan_index = scan_index
            self._hit_index_key = key
        return self._hit_index, self._hit_scan_index

    def hit_by_id(self, hit_id: int | None):
        if hit_id is None:
            return None
        hit_index, _scan_index = self._ensure_hit_index()
        hit = hit_index.get(hit_id)
        if hit is not None and hit.hit_id == hit_id:
            return hit
        # Safe fallback if hits or hit_id were mutated in place unexpectedly.
        for scan in self.scans:
            for item in scan.hits:
                if item.hit_id == hit_id:
                    self._hit_index_key = None
                    return item
        return None

    def toggle_hit(self, hit_id: int) -> None:
        hit = self.hit_by_id(hit_id)
        if hit is None or self.written or self.writing:
            return
        place = hit.place
        if isinstance(place, CellPlace):
            for scan in self.scans:
                if any(item.hit_id == hit_id for item in scan.hits):
                    if toggle_cell is not None:
                        toggle_cell(scan, place.sheet, place.column, place.row)
                    else:
                        cell_hits = [
                            item
                            for item in scan.hits
                            if isinstance(item.place, CellPlace)
                            and item.place.sheet == place.sheet
                            and item.place.column == place.column
                            and item.place.row == place.row
                        ]
                        target_enabled = not any(item.enabled for item in cell_hits)
                        for item in cell_hits:
                            item.enabled = target_enabled
                    return
            return
        hit.enabled = not hit.enabled

    def jump_to_hit(self, hit_id: int) -> None:
        hit_index, scan_index = self._ensure_hit_index()
        hit = hit_index.get(hit_id)
        idx = scan_index.get(hit_id)
        if (
            hit is not None
            and idx is not None
            and hit.hit_id == hit_id
            and 0 <= idx < len(self.scans)
        ):
            scan = self.scans[idx]
            self.selected = idx
            self.current_hit = hit_id
            if (
                scan.kind == KIND_PDF and isinstance(hit.page, int) and hit.page >= 0
            ) or hit.unit.startswith("page:"):
                self.pdf_page = int(hit.page)
            if hit.place is not None:
                self.sheet_tab = hit.place.sheet
            return
        for i, scan in enumerate(self.scans):
            for item in scan.hits:
                if item.hit_id == hit_id:
                    self._hit_index_key = None
                    self.selected = i
                    self.current_hit = hit_id
                    if (
                        scan.kind == KIND_PDF and isinstance(item.page, int) and item.page >= 0
                    ) or item.unit.startswith("page:"):
                        self.pdf_page = int(item.page)
                    if item.place is not None:
                        self.sheet_tab = item.place.sheet
                    return


    def _focus_is_entry(self) -> bool:
        try:
            widget = self.root.focus_get()
        except tk.TclError:
            return False
        if widget is None:
            return False
        return isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Combobox, ttk.Spinbox))

    def _focus_blocks_nav(self) -> bool:
        try:
            widget = self.root.focus_get()
        except tk.TclError:
            return False
        if widget is None:
            return False
        return isinstance(
            widget,
            (
                ttk.Treeview,
                ttk.Button,
                ttk.Checkbutton,
                ttk.Radiobutton,
                tk.Button,
                tk.Checkbutton,
                tk.Radiobutton,
            ),
        )

    def _on_preview_key(self, event) -> str | None:
        if self.screen != "result" or self._focus_is_entry():
            return None
        key = getattr(event, "keysym", "")
        state = int(getattr(event, "state", 0) or 0)
        mod = bool((state & 0x4) or (state & 0x8))
        shift = bool(state & 0x1)
        if mod and key.lower() == "z":
            if shift:
                self.redo_manual()
            else:
                self.undo_manual()
            return "break"
        if mod and key.lower() == "y":
            self.redo_manual()
            return "break"
        if key == "Escape":
            if self.draw_mode:
                self.draw_mode = False
                self.refresh()
            return "break"
        if self._focus_blocks_nav():
            return None
        if key in {"Left", "Prior"}:
            self.turn_page(-1)
            return "break"
        if key in {"Right", "Next"}:
            self.turn_page(1)
            return "break"
        if key == "Home":
            self.pdf_page = 0
            self.refresh()
            return "break"
        if key == "End":
            scan = self.current_scan()
            if scan is not None and scan.pages:
                self.pdf_page = len(scan.pages) - 1
                self.refresh()
            return "break"
        if key in {"Delete", "BackSpace"}:
            self.delete_current_manual()
            return "break"
        return None

    def current_scan(self):
        if isinstance(self.selected, int) and 0 <= self.selected < len(self.scans):
            return self.scans[self.selected]
        if self.scans and self.selected == 0:
            return self.scans[0]
        return None

    def turn_page(self, delta: int) -> None:
        scan = self.current_scan()
        if scan is None or not scan.pages:
            return
        nxt = max(0, min(len(scan.pages) - 1, self.pdf_page + delta))
        if nxt != self.pdf_page:
            self.pdf_page = nxt
            self.refresh()

    def toggle_draw_mode(self) -> None:
        if self.written or self.writing:
            return
        self.draw_mode = not self.draw_mode
        self.refresh()

    def set_zoom_mode(self, value: str) -> None:
        self.zoom_mode = value
        self.refresh()

    def set_pdf_view(self, value: str) -> None:
        self.pdf_view = value
        self.refresh()

    def _push_manual(self, scan, before: list) -> None:
        self._manual_undo.append((scan, before, list(scan.hits)))
        if len(self._manual_undo) > 30:
            self._manual_undo.pop(0)
        self._manual_redo.clear()

    def _next_hit_id(self) -> int:
        used = [hit.hit_id for scan in self.scans for hit in scan.hits]
        return max(used, default=0) + 1

    def add_manual_hit(self, scan, *, page: int, boxes, rects, unit: str) -> None:
        if self.written or self.writing:
            return
        from doc_redactor.ruleset import MANUAL_NAME

        before = list(scan.hits)
        used = [hit for hit in scan.hits if hit.category == MANUAL_NAME]
        index = len(used) + 1
        next_id = self._next_hit_id()
        hit = LocatedHit(
            hit_id=next_id,
            category=MANUAL_NAME,
            text=f"{MANUAL_NAME} #{index}",
            location=f"第 {page + 1} 页 · {MANUAL_NAME} #{index}",
            unit=unit,
            boxes=list(boxes),
            rects=list(rects),
            page=page,
        )
        scan.hits.append(hit)
        self._push_manual(scan, before)
        self.current_hit = hit.hit_id
        self.refresh()

    def delete_current_manual(self) -> None:
        if self.written or self.writing or self.current_hit is None:
            return
        from doc_redactor.ruleset import MANUAL_NAME

        for scan in self.scans:
            for hit in list(scan.hits):
                if hit.hit_id == self.current_hit and hit.category == MANUAL_NAME:
                    before = list(scan.hits)
                    scan.hits.remove(hit)
                    self._push_manual(scan, before)
                    self.current_hit = None
                    self.refresh()
                    return

    def clear_page_manual(self, scan, page: int) -> None:
        if self.written or self.writing:
            return
        from doc_redactor.ruleset import MANUAL_NAME

        before = list(scan.hits)
        remain = [hit for hit in scan.hits if not (hit.category == MANUAL_NAME and hit.page == page)]
        if len(remain) == len(scan.hits):
            return
        removed_ids = {hit.hit_id for hit in before} - {hit.hit_id for hit in remain}
        scan.hits[:] = remain
        self._push_manual(scan, before)
        if self.current_hit in removed_ids:
            self.current_hit = None
        self.refresh()

    def _sync_after_manual_history(self, scan, before: list, after: list) -> None:
        for i, item in enumerate(self.scans):
            if item is scan:
                self.selected = i
                break
        before_ids = {h.hit_id for h in before}
        after_ids = {h.hit_id for h in after}
        changed_ids = before_ids ^ after_ids
        for h in (*after, *before):
            if h.hit_id in changed_ids:
                page = getattr(h, "page", None)
                if isinstance(page, int) and page >= 0:
                    if getattr(scan, "pages", None):
                        self.pdf_page = max(0, min(len(scan.pages) - 1, page))
                    else:
                        self.pdf_page = page
                    break
        if self.current_hit is not None and not any(h.hit_id == self.current_hit for h in scan.hits):
            self.current_hit = None

    def undo_manual(self) -> None:
        if self.written or self.writing or not self._manual_undo:
            return
        scan, before, after = self._manual_undo.pop()
        self._manual_redo.append((scan, before, after))
        scan.hits[:] = list(before)
        self._sync_after_manual_history(scan, before, after)
        self.refresh()

    def redo_manual(self) -> None:
        if self.written or self.writing or not self._manual_redo:
            return
        scan, before, after = self._manual_redo.pop()
        self._manual_undo.append((scan, before, after))
        scan.hits[:] = list(after)
        self._sync_after_manual_history(scan, before, after)
        self.refresh()

    def clear_manual_history(self) -> None:
        self._manual_undo.clear()
        self._manual_redo.clear()
        self.draw_mode = False

    def remove_scan(self, scan: FileScan) -> None:
        if self.writing:
            return
        if scan in self.scans:
            self.scans.remove(scan)
        key = str(scan.path)
        self.write_errors.pop(key, None)
        self.write_notes.pop(key, None)
        self._manual_undo = [item for item in self._manual_undo if item[0] is not scan]
        self._manual_redo = [item for item in self._manual_redo if item[0] is not scan]
        self.selected = "all" if self.scans else 0
        self.selected_cat = None
        self.pdf_page = 0
        self.sheet_tab = 0
        self.current_hit = None
        self.refresh()

    def written_file_count(self) -> int:
        total = 0
        for scan in self.scans:
            if scan.status == "fail" or str(scan.path) in self.write_errors:
                continue
            if int(getattr(scan, "unlocated_count", 0) or 0) > 0:
                continue
            if getattr(scan, "blocked_reason", None):
                continue
            if scan.can_export(classify=True):
                total += 1
        return total

    def hf_written_count(self) -> int:
        return sum(
            1
            for scan in self.scans
            if scan.hf_active and not scan.hf_warning and scan.status != "fail" and str(scan.path) not in self.write_errors
        )

    def write_failure_rows(self) -> list[tuple[str, str]]:
        rows = []
        for scan in self.scans:
            reason = self.write_errors.get(str(scan.path))
            if reason:
                rows.append((scan.path.name, reason))
        return rows

    def restore_all_hits(self) -> None:
        if self.written or self.writing:
            return
        for scan in self.scans:
            for hit in scan.hits:
                hit.enabled = True
        self.refresh()

    def _prepare_write_targets(self, *, retry: bool) -> tuple[Path, list[FileScan]] | None:
        if retry:
            if not self.write_errors or self.batch_dir is None:
                return None
            batch = self.batch_dir
            # A leftover or a failed check would only fail again (and a file
            # that could not be deleted must not pass as "already written").
            from doc_redactor.verify_output import is_final_failure

            targets = [
                scan
                for scan in self.scans
                if str(scan.path) in self.write_errors and not is_final_failure(self.write_errors[str(scan.path)])
            ]
        else:
            parent = Path(self.output_var.get().strip() or ".")
            batch = allocate_batch_dir(parent, datetime.now())
            targets = list(self.scans)
        if not targets:
            return None
        return batch, targets

    def _apply_write_results(self, batch: Path, targets: list[FileScan], results: list) -> None:
        new_paths = []
        for scan, item in zip(targets, results):
            key = str(scan.path)
            scan.hf_warning = getattr(item, "hf_warning", None)
            # Writing can discover another image that cannot be OCR-checked.
            # Keep that warning on the scan as well as the write result, so
            # the preview and every subsequent refresh retain partial status.
            skipped = getattr(item, "skipped_images", None)
            if skipped:
                previous = list(getattr(scan, "skipped_images", []) or [])
                for image in skipped:
                    if image not in previous:
                        previous.append(dict(image))
                scan.skipped_images = previous
            if is_write_failure(scan, item):
                self.write_errors[key] = item.error or "没写出"
                self.write_notes.pop(key, None)
            else:
                self.write_errors.pop(key, None)
                if item.dest is not None:
                    new_paths.append(item.dest)
                if item.note:
                    self.write_notes[key] = item.note
                else:
                    self.write_notes.pop(key, None)
        self.kept_outputs = merge_kept(self.kept_outputs, new_paths)
        self.batch_dir = batch
        self.output_display = None
        self.written = decide_written(self.written, results)
        if self.written:
            self.clear_manual_history()

    @certificate_export()
    def write_files(self, *, retry: bool = False) -> None:
        """Each write gets a new timestamp folder. Retry stays in that folder and skips successes."""
        if self.writing or self.running or not write_allowed(has_fresh_scans=bool(self.scans)):
            return
        self.flush_persist()
        prepared = self._prepare_write_targets(retry=retry)
        if prepared is None:
            return
        batch, targets = prepared
        # A fresh write always gets a new timestamp folder, so it never meets an
        # existing file. Retry stays in that folder and still does not overwrite.
        try:
            results = write_scans(
                targets,
                batch,
                replacements=self.ruleset.replacements(),
                overwrite=False,
                sequence=False,
                engine=self.ruleset.to_engine(),
                add_watermark=self.add_watermark,
                classify=True,
                prefix=self.apply_prefix_input() if hasattr(self, "output_prefix_var") else "",
            )
        except OSError as exc:
            results = blocked_write_results(targets, output_dir_unwritable(exc))
        except ValueError as exc:
            message = str(exc)
            if not message.startswith("输出文件夹不能写入"):
                message = "输出文件夹不能写入：无法创建"
            results = blocked_write_results(targets, message)
        self._apply_write_results(batch, targets, results)
        self.refresh()

    def start_write(self, *, retry: bool = False) -> None:
        if self.writing or self.running or not write_allowed(has_fresh_scans=bool(self.scans)):
            return
        if not retry and self.written:
            return
        self.flush_persist()
        prepared = self._prepare_write_targets(retry=retry)
        if prepared is None:
            return
        batch, targets = prepared
        self._cancel_job("_write_poll_job")
        self.write_generation += 1
        gen = self.write_generation
        cancel_event = Event()
        write_queue: queue.Queue = queue.Queue()
        self.writing = True
        self.write_progress = (0, len(targets), targets[0].path.name)
        self._write_cancel = cancel_event
        self._write_queue = write_queue
        replacements = self.ruleset.replacements()
        engine = self.ruleset.to_engine()
        add_watermark = self.add_watermark
        prefix = self.apply_prefix_input() if hasattr(self, "output_prefix_var") else ""
        self.refresh()

        done_count = 0

        def worker(
            gen: int = gen,
            cancel_event: Event = cancel_event,
            write_queue: queue.Queue = write_queue,
        ) -> None:
            nonlocal done_count

            def progress(index, path, status):
                nonlocal done_count
                name = Path(path).name if path else ""
                if status in {"done", "fail", "skipped"}:
                    done_count = max(done_count, int(index) + 1)
                write_queue.put(("progress", gen, done_count, name))

            try:
                with certificate_export():
                    results = write_scans(
                        targets,
                        batch,
                        replacements=replacements,
                        overwrite=False,
                        sequence=False,
                        engine=engine,
                        add_watermark=add_watermark,
                        classify=True,
                        prefix=prefix,
                        cancel=cancel_event,
                        progress=progress,
                    )
            except OSError as exc:
                results = blocked_write_results(targets, output_dir_unwritable(exc))
            except ValueError as exc:
                message = str(exc)
                if not message.startswith("输出文件夹不能写入"):
                    message = "输出文件夹不能写入：无法创建"
                results = blocked_write_results(targets, message)
            except Exception:
                results = blocked_write_results(targets, "写出过程出现意外错误，未能完成。")
            write_queue.put(("done", gen, batch, targets, results))

        try:
            self._write_poll_job = self.root.after(30, self._poll_write_queue)
        except tk.TclError:
            self._write_poll_job = None
        Thread(target=worker, daemon=True).start()

    def _poll_write_queue(self) -> None:
        self._write_poll_job = None
        q = self._write_queue
        if q is None:
            return
        progressed = False
        finished = False
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            gen = item[1]
            if gen != self.write_generation:
                continue
            if kind == "progress":
                done_count, filename = item[2], item[3]
                total = self.write_progress[1]
                self.write_progress = (done_count, total, filename)
                progressed = True
            elif kind == "done":
                batch, targets, results = item[2], item[3], item[4]
                finished = True
                self.writing = False
                self._write_cancel = None
                self._write_queue = None
                self._apply_write_results(batch, targets, results)
                self.refresh()
                return
        if progressed:
            updater = getattr(self.result_view, "update_write_progress", None)
            if not (callable(updater) and updater()):
                self.refresh()
        if self.writing and not finished and self._write_queue is q:
            try:
                self._write_poll_job = self.root.after(30, self._poll_write_queue)
            except tk.TclError:
                pass

    def cancel_write(self) -> None:
        if self._write_cancel is not None:
            self._write_cancel.set()

    def export_hit_list(self) -> None:
        path = filedialog.asksaveasfilename(
            title="导出命中清单",
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )
        if not path:
            return
        payload = hit_list_payload(
            self.scans,
            replacements=self.ruleset.replacements(),
            category_order=[rule.name for rule in self.ruleset.rules],
        )
        try:
            atomic_write(Path(path), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        except OSError:
            self._show_toast("命中清单没能导出，请检查目录写入权限或更换保存位置。")
        else:
            self._show_toast("已导出命中清单。")

    def open_output(self) -> None:
        if self.batch_dir is not None:
            path = self.batch_dir
        else:
            raw = self.output_var.get().strip() if hasattr(self, "output_var") else ""
            path = Path(raw) if raw else default_output_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError:
            self._show_toast("打不开输出文件夹，请检查路径是否存在或是否有访问权限。")

    def on_close(self) -> None:
        if self.running or self.writing:
            body = (
                "正在扫描文件，关闭后将中止扫描且不会写出任何文件。"
                if self.running
                else "正在写出脱敏文件，关闭后将中止尚未完成的文件。"
            )
            choice = confirm_dialog(
                self.root,
                "正在处理中，确认关闭吗？",
                body,
                [("继续处理", "back", False), ("仍然关闭", "close", True)],
            )
            if choice != "close":
                return
        elif decide_close(on_result=self.screen == "result", written=self.written, has_preview=bool(self.scans)):
            choice = confirm_dialog(
                self.root,
                "脱敏文件还没有写出",
                "关闭后，这次的扫描结果和原文预览会清除，要重新扫描才能再写出。",
                [("回去写出", "back", False), ("仍然关闭", "close", True)],
            )
            if choice != "close":
                return
        self._closing = True
        for attr in (
            "_scan_poll_job",
            "_scan_spinner_job",
            "_write_poll_job",
            "_output_poll_job",
            "_folder_poll_job",
            "_output_check_job",
            "_configure_job",
            "_persist_job",
            "_undo_job",
            "_word_undo_job",
            "_file_undo_job",
        ):
            self._cancel_job(attr)
        self.scan_generation = bump_generation(self.scan_generation)
        self.write_generation += 1
        self._output_check_gen += 1
        self._output_check_inflight = None
        self._folder_gen += 1
        if self.cancel_event is not None:
            self.cancel_event.set()
        if self._write_cancel is not None:
            self._write_cancel.set()
        self.flush_persist()
        self._scan_queue = None
        self._write_queue = None
        self._output_check_queue = None
        self._folder_queue = None
        self._folder_scanning = False
        self.running = False
        self.writing = False
        self._clear_scan_progress_state()
        self._file_undo = None
        self.scans = []
        self.root.destroy()

    def _apply_configure_width(self, width: int) -> None:
        self._configure_job = None
        if width <= 1:
            return
        if self.narrow:
            narrow = width < RESULT_THREE_COLUMN_WIDTH + _CONFIGURE_HYSTERESIS_PX
        else:
            narrow = width < RESULT_THREE_COLUMN_WIDTH
        if narrow != self.narrow:
            self.narrow = narrow
            if self.screen == "result":
                self.refresh()

    def _on_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        width = event.width
        if width <= 1:
            return
        if self.narrow:
            narrow = width < RESULT_THREE_COLUMN_WIDTH + _CONFIGURE_HYSTERESIS_PX
        else:
            narrow = width < RESULT_THREE_COLUMN_WIDTH
        if self.shoot:
            self._cancel_job("_configure_job")
            if narrow != self.narrow:
                self.narrow = narrow
                if self.screen == "result":
                    self.refresh()
            return
        if narrow == self.narrow:
            self._cancel_job("_configure_job")
            return
        self._cancel_job("_configure_job")
        try:
            self._configure_job = self.root.after(
                _CONFIGURE_DEBOUNCE_MS,
                lambda w=width: self._apply_configure_width(w),
            )
        except (AttributeError, tk.TclError):
            self._configure_job = None
            self._apply_configure_width(width)

    def apply_shoot_state(self, key: str) -> None:
        from doc_redactor.gui.demo import demo_files, demo_scans
        from doc_redactor.scan import MSG_ENCRYPTED_PDF

        if getattr(self, "_overlay_frame", None) is not None:
            try:
                self._overlay_frame.destroy()
            except tk.TclError:
                pass
            self._overlay_frame = None
        menu = getattr(self.rules_view, "_more_menu", None)
        if menu is not None:
            try:
                menu.unpost()
            except tk.TclError:
                pass
        self.cancelled = False
        self.running = False
        self.writing = False
        self.write_progress = (0, 0, "")
        self.file_add_notice = None
        self.written = False
        self.hide_text = False
        self.preview_mode = "orig"
        self.selected_cat = None
        self.current_hit = None
        self.pdf_page = 0
        self.sheet_tab = 0
        self.pdf_view = "auto"
        self.zoom_mode = "适应窗口"
        self.draw_mode = False
        self._manual_undo: list = []
        self._manual_redo: list = []
        self.output_error = None
        self.first_run_hint = False
        self.save_failed = False
        self.corrupt_name = None
        self.settings_open_msg = None
        self.rules_page = "list"
        self.rule_form = _empty_rule_form()
        self.word_form = _empty_word_form()
        self.builtin_form = _empty_builtin_form()
        self.detector_form = {"index": None}
        self.rules_return_to_main = False
        self.import_preview = None
        self.main_step = 0
        self.reached = 0
        self.from_result = False
        self.uncheck_memory = None
        self._uncheck_files_sig = None
        self._uncheck_rules_sig = None
        self.note_cleared = False
        self.write_errors = {}
        self.write_notes = {}
        self.batch_dir = None
        self.kept_outputs = []
        self.pin_step_tip = None
        self.output_display = None
        self.file_selected = set()
        self.output_var.set(_SHOOT_OUTPUT_DIR)
        for attr in (
            "_output_check_job",
            "_output_poll_job",
            "_scan_poll_job",
            "_scan_spinner_job",
            "_write_poll_job",
            "_folder_poll_job",
            "_configure_job",
            "_persist_job",
            "_file_undo_job",
        ):
            self._cancel_job(attr)
        self._persist_dirty = False
        self._output_check_gen += 1
        self._output_check_inflight = None
        self._output_check_queue = None
        self._folder_gen += 1
        self._folder_queue = None
        self._folder_scanning = False
        self._clear_scan_progress_state()
        self._drafts().clear()
        self._file_undo = None
        self.output_prefix_var.set("")
        self.prefix_notice = None
        self.drop_step_tip()
        self.files = demo_files()
        self.file_sizes = ["86 KB", "1.2 MB", "2.4 MB", "640 KB", "41 KB"]
        self.file_status = ["pending"] * 5
        self.scans = []
        self.selected = 0
        self.ruleset = RuleSet()
        self.ruleset.seed_defaults()
        self.ruleset = RuleSet.desktop(self.ruleset.rules)
        self.lib_checked = [item.default_checked for item in common_library()]
        self._destroy_toast("_undo_toast")
        self._destroy_toast("_notice_toast")

        self.remove_hf = True
        self.remove_hf_var.set(True)
        self.add_watermark = False
        self.add_watermark_var.set(False)
        if key.startswith("res-hf-"):
            from doc_redactor.gui.demo import demo_hf_scans

            mode = {
                "res-hf-auto": "auto",
                "res-hf-auto-ok": "auto",
                "res-hf-auto-undo": "auto",
                "res-hf-all-pend": "auto",
                "res-hf-fixed": "auto",
                "res-hf-fixed-ok": "auto",
                "res-hf-mixed": "mixed",
                "res-hf-mixed-ok": "mixed",
                "res-hf-none": "none",
                "res-hf-none-plain": "none-plain",
            }.get(key, "tag")
            self.scans = demo_hf_scans(mode)
            self.output_display = r"D:\脱敏输出\20261017-2140"
            self.selected = 0 if key in {"res-hf-word", "res-hf-filecancel"} else 1
            if key == "res-hf-all-pend":
                self.selected = "all"
            if key == "res-hf-filecancel":
                self.scans[0].hf_keep = True
            if key in {"res-hf-fixed", "res-hf-fixed-ok"}:
                # #28 r3 m7: two rows of fixed text taken past the outer two.
                from dataclasses import replace as _replace

                from doc_redactor import header_footer as _hf

                plan = self.scans[1].hf_plan
                self.scans[1].hf_plan = _replace(
                    plan,
                    candidates=tuple(
                        _replace(c, fixed_rows=2) if c.source == _hf.SOURCE_REPEAT and c.role == _hf.ROLE_HEADER else c
                        for c in plan.candidates
                    ),
                )
            if key in {"res-hf-auto-ok", "res-hf-mixed-ok", "res-hf-fixed-ok"}:
                set_file_hf_confirmed(self.scans[1], True)
            if key == "res-hf-auto-undo":
                # Confirm, then undo: back to 待确认.
                set_file_hf_confirmed(self.scans[1], True)
                set_file_hf_confirmed(self.scans[1], False)
            if key == "res-hf-after":
                self.preview_mode = "after"
            if key in {"res-hf-zero", "res-hf-zero-written"}:
                # 0 命中，只删页眉页脚（#34 r3 M1）。
                self.scans[1].hits = []
            if key == "res-hf-blocked":
                # 拦下 + 0 命中 + 页眉页脚（merge-r5 M1 / r5b S3 / r5 S2）。
                from doc_redactor.image_redactor import MSG_NO_OCR

                self.scans[1].hits = []
                self.scans[1].blocked_reason = MSG_NO_OCR.format(n=1)
            if key in {"res-hf-written", "res-hf-zero-written"}:
                self.written = True
            self.show("result")
            return
        if key == "main-hf-off":
            self.remove_hf = False
            self.remove_hf_var.set(False)
            self.main_step = 1
            self.show("main")
            return
        if key == "main-empty":
            self.files = []
            self.file_sizes = []
            self.file_status = []
            self.show("main")
            return
        if key == "main-first":
            self.files = []
            self.file_sizes = []
            self.file_status = []
            self.first_run_hint = True
            self.show("main")
            return
        if key == "main-files":
            self.show("main")
            return
        if key == "main-outerr":
            self.output_error = "✕ 这个文件夹不能写入（没有权限，或磁盘已满）。请点「更改…」换一个，例如桌面。"
            self.show("main")
            return
        if key == "main-outmissing":
            from doc_redactor.persist import MSG_OUTPUT_MISSING

            self.output_error = MSG_OUTPUT_MISSING
            self.show("main")
            return
        if key == "main-cfgbad":
            self.files = []
            self.file_sizes = []
            self.file_status = []
            self.show("main")
            self._overlay(
                MSG_BAD_TITLE,
                MSG_BAD_BODY,
                [("打开保存位置", False), ("知道了", True)],
                extra=MSG_BAD_FILE.format(name=r"...\doc-redactor\settings.损坏.20261018-2054.json"),
            )
            return
        if key == "main-running":
            self.running = True
            self.main_step = 1
            self.file_status = ["scanned", "scanned", "running", "pending", "pending"]
            self.show("main")
            return
        if key == "main-cancelled":
            self.cancelled = True
            self.main_step = 1
            self.file_status = ["scanned", "scanned", "cancelled", "cancelled", "cancelled"]
            self.show("main")
            return
        if key == "main-rules":
            self.main_step = 1
            self.pin_step_tip = 0
            self.show("main")
            return
        if key == "main-rules-readiness":
            self.main_step = 1
            plan_i = self.ruleset.find_index(PROTOCOL_LIST_NAME)
            if plan_i is not None:
                self.ruleset.rules[plan_i].terms = []
                self.ruleset.rules[plan_i].enabled = True
            sponsor_i = self.ruleset.find_index("申办方")
            if sponsor_i is not None:
                self.ruleset.rules[sponsor_i].terms = ["Acme Pharma"]
                self.ruleset.rules[sponsor_i].enabled = True
            self.show("main")
            return
        if key == "main-rm":
            self.file_selected = {str(self.files[1]), str(self.files[3])}
            self.show("main")
            return
        if key in {"main-rules-kept", "main-rules-changed"}:
            from doc_redactor.backpath import UncheckMemory, session_signature

            self.main_step = 1
            self.from_result = True
            signature = session_signature(self.files, self.ruleset.rules, self.remove_hf)
            self._uncheck_files_sig = files_signature(self.files)
            self._uncheck_rules_sig = rules_signature(self.ruleset.rules) + "||hf=" + str(bool(self.remove_hf))
            if key == "main-rules-changed":
                signature = "changed"
                self._uncheck_rules_sig = "changed"
            self.uncheck_memory = UncheckMemory(signature=signature, keys=(("kept-1",), ("kept-2",)))
            self.show("main")
            return

        many = key == "res-many"
        nohit = key in {"res-allnohit", "res-nohit"} and key == "res-allnohit"
        all_fail = key == "res-allfail"
        self.scans = demo_scans(many=many, nohit=key == "res-allnohit", all_fail=all_fail)
        self.selected = 0

        if key.startswith("res-"):
            self.output_display = r"D:\脱敏输出\20261017-2140"
            if key == "res-word":
                self.selected = 0
            elif key == "res-word-after":
                self.selected = 0
                self.preview_mode = "after"
            elif key == "res-word-uncheck":
                self.selected = 0
                if self.scans[0].hits:
                    self.scans[0].hits[3].enabled = False
            elif key == "res-pdf":
                self.selected = 1
                self.selected_cat = "项目号"
                self.pdf_page = 1
            elif key == "res-img":
                self.selected = 2
                self.selected_cat = "项目号"
            elif key == "res-hide":
                self.selected = 0
                self.hide_text = True
                self.selected_cat = "项目号"
            elif key == "res-all":
                self.selected = "all"
            elif key == "res-fail":
                self.selected = 3
            elif key == "res-nohit":
                self.selected = 4
            elif key == "res-allnohit":
                self.selected = "all"
            elif key == "res-allfail":
                self.selected = "all"
            elif key == "res-close":
                self.selected = 0
                self.show("result")
                self._overlay(
                    "脱敏文件还没有写出",
                    "关闭后，这次的扫描结果和原文预览会清除，要重新扫描才能再写出。",
                    [("回去写出", False), ("仍然关闭", True)],
                )
                return
            elif key == "res-written":
                self.selected = 0
                self.written = True
            elif key == "res-writing":
                self.selected = 0
                self.writing = True
                self.write_progress = (1, 3, "入组统计报告_V2.pdf")
            elif key == "res-backhint":
                self.selected = 0
                if self.scans[0].hits:
                    self.scans[0].hits[3].enabled = False
                self.show("result")
                from doc_redactor.backpath import back_prompt_body

                self._overlay(
                    "返回修改？",
                    back_prompt_body(unchecked_count(self.scans)),
                    [("留在这里", False), ("返回修改", True)],
                )
                return
            elif key == "res-backwritten":
                self.selected = 0
                self.written = True
            elif key == "res-restore":
                self.selected = 0
                self.selected_cat = "项目号"
                if len(self.scans[0].hits) > 3:
                    self.scans[0].hits[1].enabled = False
                    self.scans[0].hits[3].enabled = False
            elif key == "res-partial":
                self.selected = 2
                self.written = True
                self.write_errors[str(self.scans[2].path)] = "输出文件夹里这个文件正被别的程序占用"
            elif key == "res-leftover":
                from doc_redactor.verify_output import MSG_LEFTOVER

                self.selected = 1
                self.written = True
                self.write_errors[str(self.scans[1].path)] = MSG_LEFTOVER.format(n=2)
            elif key == "res-many":
                self.selected = 1
            elif key == "res-skipped":
                self.selected = 0
                self.written = True
                self.write_notes[str(self.scans[0].path)] = MSG_ALREADY_WRITTEN
            self.show("result")
            return

        # rules
        if key == "rules-list":
            self.show_rules_page("list")
            return
        if key == "rules-deleted":
            deletable = [
                i for i, rule in enumerate(self.ruleset.rules) if rule_capability(rule).can_delete
            ]
            if deletable:
                self.ruleset.delete(deletable[-1])
            self.show_rules_page("list")
            self._show_toast(
                self.ruleset.undo_label() or "已删除。10 分钟内可撤销。",
                self.undo_rules,
            )
            return
        if key == "rule-builtin-id":
            from doc_redactor.idcard import checksum_char

            idx = self.ruleset.find_index(ID18_NAME)
            if idx is None:
                for item in common_library():
                    if item.name == ID18_NAME:
                        self.ruleset.rules.append(library_item_to_rule(item, enabled=True))
                        idx = len(self.ruleset.rules) - 1
                        break
            if idx is not None:
                self.edit_rule(idx)
                body17 = "11010119900101001"
                valid_check = checksum_char(body17)
                bad_check = "0" if valid_check != "0" else "1"
                self.builtin_form["test"] = (
                    f"受试者证件 {body17}{valid_check}，无效号码 {body17}{bad_check}。"
                )
            self.show("rules")
            return
        if key == "rule-builtin-dob":
            idx = self.ruleset.find_index("出生日期")
            if idx is None:
                self.ruleset.rules.append(birth_date_rule())
                idx = len(self.ruleset.rules) - 1
            self.edit_rule(idx)
            self.builtin_form["test"] = "出生年月：1990.05.12，访视日期：2026-09-12。"
            self.show("rules")
            return
        if key == "rule-detector-qr":
            idx = self.ruleset.find_index(QR_NAME)
            if idx is None:
                for item in common_library():
                    if item.name == QR_NAME:
                        self.ruleset.rules.append(library_item_to_rule(item, enabled=True))
                        idx = len(self.ruleset.rules) - 1
                        break
            if idx is not None:
                self.edit_rule(idx)
            self.show("rules")
            return
        if key.startswith("rule-") or key == "rule-new":
            self.rule_form = _empty_rule_form()
            self.rules_page = "edit"
            sample = "本次访视按 AAA-0000-000 方案执行，附件 AAA-0000-000-A3 已归档；旧项目 BBB-0000-000 不再使用。访视日期 2026-09-12。"
            if key == "rule-new":
                self.rule_form["input_mode"] = MODE_EXAMPLES
            elif key == "rule-guessing":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["examples"] = "AAA-0000-000"
                self.rule_form["guessing"] = True
            elif key == "rule-guess":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["name"] = "访视项目号"
                self.rule_form["examples"] = "AAA-0000-000\nBBB-0000-000"
                self.rule_form["test"] = sample
            elif key == "rule-unsure":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["name"] = "访视项目号"
                self.rule_form["examples"] = "AAA-0000-000\n华曜医药\n2026/9/12"
                self.rule_form["test"] = sample
            elif key == "rule-nohit":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["name"] = "访视项目号"
                self.rule_form["examples"] = "AAA-0000-000"
                self.rule_form["test"] = "今天的访视按计划进行，没有新的安全性事件。"
            elif key == "rule-toomany":
                self.rule_form["input_mode"] = MODE_PLACEHOLDER
                self.rule_form["name"] = "访视项目号"
                self.rule_form["placeholder"] = "####"
                self.rule_form["test"] = "入组编号 " + "、".join(str(1001 + i) for i in range(24)) + "，共 24 例。"
            elif key == "rule-invalid":
                self.rule_form["input_mode"] = MODE_ADVANCED
                self.rule_form["name"] = "访视项目号"
                self.rule_form["examples"] = "AAA-0000-000"
                self.rule_form["test"] = sample
                self.rule_form["adv_open"] = True
                self.rule_form["advanced"] = "AAA-(\\d{4}"
            elif key == "rule-dup":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["name"] = "项目号"
                self.rule_form["examples"] = "AAA-0000-000"
                self.rule_form["test"] = sample
            elif key == "rule-placeholder":
                self.rule_form["input_mode"] = MODE_PLACEHOLDER
                self.rule_form["name"] = "访视项目号"
                self.rule_form["placeholder"] = "PROJ-####"
                self.rule_form["test"] = "PROJ-0000 与 PROJ-0001 已归档，AAA-0000-000 不算。"
            elif key == "rule-tpl":
                self.rule_form["input_mode"] = MODE_TEMPLATE
                self.rule_form["name"] = "访视项目号"
                self.rule_form["template"] = True
                self.rule_form["test"] = sample
            elif key == "rule-adv":
                self.rule_form["input_mode"] = MODE_EXAMPLES
                self.rule_form["name"] = "访视项目号"
                self.rule_form["examples"] = "AAA-0000-000\nBBB-0000-000"
                self.rule_form["test"] = sample
                self.rule_form["adv_open"] = True
            elif key == "rule-letters":
                self.rule_form["input_mode"] = MODE_ADVANCED
                self.rule_form["name"] = LETTER_DIGIT_NAME
                self.rule_form["examples"] = "AA-K0000"
                self.rule_form["advanced"] = LETTER_DIGIT_INNER
                self.rule_form["adv_open"] = True
                self.rule_form["test"] = "方案 AAA0000 与 AA-K0000 已归档，ABC-1 太短不算。"
            self.show("rules")
            return
        if key == "rules-lib":
            self.show_library()
            return
        if key == "rules-import":
            from doc_redactor.ruleset import ImportItem, ImportPreview

            self.import_preview = ImportPreview(
                path=Path("我的规则.yaml"),
                items=[
                    ImportItem("项目号", "AAA-0000-000", "dup", action="跳过"),
                    ImportItem("NCT号", "NCT00000000", "dup", action="跳过"),
                    ImportItem("手机号", "138 0000 0000", "new"),
                    ImportItem("邮箱", "name@example.com", "new"),
                    ImportItem("内部编号", "ZX-001", "new"),
                    ImportItem("（没有名字）", "读不出匹配写法", "bad"),
                ],
            )
            self.show_rules_page("import")
            return
        if key == "rules-import-fail":
            from doc_redactor.ruleset import ImportPreview, MSG_IMPORT_FAIL

            self.import_preview = ImportPreview(path=Path("坏文件.txt"), failed=True, message=MSG_IMPORT_FAIL)
            self.show_rules_page("import")
            return
        if key == "rules-export":
            self.show_rules_page("list")
            self._overlay(
                "导出规则",
                MSG_EXPORT_BODY,
                [("取消", False), ("导出…", True)],
                choices=list(_EXPORT_CHOICES),
                choice_default="all",
            )
            return
        if key == "rules-more":
            self.show_rules_page("list")
            self.root.update_idletasks()
            self.rules_view.post_more_menu()
            return
        if key == "rules-more-closed":
            self.show_rules_page("list")
            self.root.update_idletasks()
            self.rules_view.post_more_menu()
            self.root.update()
            self.rules_view._more_menu.unpost()
            self.rules_view._close_menu_gap()
            self.root.update()
            return
        if key == "rules-reset":
            self.ruleset.add(
                Rule(name="内部编号", kind=KIND_PATTERN, pattern=r"ZX-\d+", examples=["ZX-001"], enabled=True)
            )
            self.ruleset.add(
                Rule(
                    name="手机号（中国大陆）",
                    kind=KIND_PATTERN,
                    pattern=r"1[3-9]\d{9}",
                    examples=["138 0000 0000"],
                    enabled=True,
                )
            )
            nct = self.ruleset.find_index("NCT 试验登记号")
            if nct is not None:
                self.ruleset.rules[nct].enabled = False
            n, x = changed_from_defaults(self.ruleset.rules, desktop=True)
            self.show_rules_page("list")
            self._overlay(
                MSG_RESET_TITLE,
                reset_body(n, x),
                [("取消", False), (MSG_RESET_CONFIRM, False)],
                danger=MSG_RESET_CONFIRM,
                focus="取消",
            )
            return
        if key == "rules-reset-same":
            self.show_rules_page("list")
            self._overlay(
                MSG_RESET_TITLE,
                MSG_RESET_SAME,
                [("知道了", False)],
                focus="知道了",
            )
            return
        if key == "rules-reset-done":
            self.ruleset.restore_defaults(label=MSG_RESET_DONE, desktop=True)
            self.show_rules_page("list")
            return
        if key == "rules-savefail":
            self.save_failed = True
            self.show_rules_page("list")
            return
        if key == "rules-opened":
            self.settings_open_msg = MSG_OPENED
            self.show_rules_page("list")
            return
        if key == "words-sample":
            sponsor_i = self.ruleset.find_index("申办方")
            if sponsor_i is not None:
                self.ruleset.rules[sponsor_i].terms = ["Acme Pharma"]
                self.ruleset.rules[sponsor_i].enabled = True
                self.edit_rule(sponsor_i)
            else:
                self.word_form = _empty_word_form()
                self.word_form["name"] = "申办方"
                self.word_form["words"] = ["Acme Pharma"]
                self.word_form["kind"] = "words"
                self.rules_page = "words"
            self.word_form["test"] = "申办方 Acme Pharma 确认。"
            self.show("rules")
            return
        if key.startswith("words-"):
            sponsors = [
                "华曜医药",
                "华曜医药有限公司",
                "华曜",
                "瑞岚生物",
                "北辰制药",
                "Acme Pharma",
            ]
            self.word_form = _empty_word_form()
            sponsor_i = self.ruleset.find_index("申办方")
            self.word_form["index"] = sponsor_i
            self.word_form["name"] = "申办方"
            self.word_form["words"] = list(sponsors)
            self.word_form["kind"] = "words"
            self.word_form["test"] = "监查员已向华曜医药提交访视摘要，华曜医药有限公司已确认。"
            self.rules_page = "words"
            if key == "words-empty":
                self.word_form["index"] = None
                self.word_form["name"] = ""
                self.word_form["words"] = []
                self.word_form["test"] = ""
            elif key == "words-dup":
                self.show("rules")
                self.add_word_lines("华曜医药\n北辰制药\n新词药业")
                return
            elif key == "words-deleted":
                self.word_form["sel"] = [2, 3]
                self.show("rules")
                self.delete_selected_words()
                return
            elif key == "words-added":
                self.show("rules")
                self.add_word_lines("远航生物\n泰和制药")
                return
            self.show("rules")
            return
        if key.startswith("plan-"):
            self.word_form = _empty_word_form()
            plan_i = self.ruleset.find_index(PROTOCOL_LIST_NAME)
            self.word_form["index"] = plan_i
            self.word_form["name"] = PROTOCOL_LIST_NAME
            self.word_form["kind"] = "plan"
            self.word_form["case_sensitive"] = False
            self.rules_page = "words"
            if key == "plan-empty":
                self.word_form["words"] = []
            elif key == "plan-list":
                self.show("rules")
                self.add_word_lines("AAA0000\nAA-K0000\nBBB0000")
                self.word_form["test"] = "本次方案编号 aaa0000（见 AA-K0000），另有 XYZ9999 不在清单里。"
                self.refresh()
                return
            elif key == "plan-dup":
                self.show("rules")
                self.add_word_lines("AAA0000\nAA-K0000")
                self.add_word_lines("aaa0000\nBBB0000")
                self.word_form["test"] = "编号 aaa0000、BBB0000。"
                self.refresh()
                return
            elif key == "plan-deleted":
                self.show("rules")
                self.add_word_lines("AAA0000\nAA-K0000\nBBB0000")
                self.word_form["sel"] = [1]
                self.delete_selected_words()
                self.word_form["test"] = "编号 AAA0000、AA-K0000。"
                self.refresh()
                return
            self.show("rules")
            return
        self.show("main")

    def _overlay(
        self,
        title: str,
        body: str,
        buttons: list[tuple[str, bool]],
        *,
        extra: str | None = None,
        danger: str | None = None,
        focus: str | None = None,
        choices: list[tuple[str, str]] | None = None,
        choice_default: str | None = None,
    ) -> None:
        from doc_redactor.gui.theme import BAD, BG_INSET, BG_SURFACE, INK, INK2, LINE2

        if getattr(self, "_overlay_frame", None) is not None:
            try:
                self._overlay_frame.destroy()
            except tk.TclError:
                pass
        mask = tk.Frame(self.root, bg="#d0d0d0")
        mask.place(relx=0, rely=0, relwidth=1, relheight=1)
        box = tk.Frame(mask, bg=BG_SURFACE, highlightthickness=1, highlightbackground="#62656b")
        box.place(relx=0.5, rely=0.5, anchor="center")
        head = tk.Frame(box, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=BG_INSET, fg=INK, anchor="w").pack(fill="x", padx=14, pady=8)
        tk.Label(box, text=body, bg=BG_SURFACE, fg=INK, justify="left", wraplength=620, anchor="w").pack(
            fill="x", padx=14, pady=(12, 4 if (extra or choices) else 12)
        )
        if choices:
            picked = choice_default if choice_default else choices[0][1]
            if picked not in {value for _label, value in choices}:
                picked = choices[0][1]
            var = tk.StringVar(value=picked)
            self._overlay_choice = var
            radios = tk.Frame(box, bg=BG_SURFACE)
            radios.pack(fill="x", padx=14, pady=(0, 12))
            for label, value in choices:
                ttk.Radiobutton(radios, text=label, value=value, variable=var).pack(anchor="w", pady=1)
        if extra:
            tk.Label(box, text=extra, bg=BG_SURFACE, fg=INK2, justify="left", wraplength=620, anchor="w").pack(
                fill="x", padx=14, pady=(0, 12)
            )
        foot = tk.Frame(box, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        foot.pack(fill="x")
        inner = tk.Frame(foot, bg=BG_SURFACE)
        inner.pack(fill="x", padx=14, pady=8)
        made = []
        for label, primary in reversed(buttons):
            if danger and label == danger:
                btn = tk.Button(
                    inner,
                    text=label,
                    fg=BAD,
                    bg=BG_SURFACE,
                    relief="flat",
                    bd=0,
                    highlightthickness=0,
                    padx=10,
                    pady=4,
                )
            elif focus and label == focus:
                btn = tk.Button(
                    inner,
                    text=label,
                    fg=INK,
                    bg=BG_INSET,
                    relief="solid",
                    bd=1,
                    highlightthickness=2,
                    highlightbackground=INK,
                    highlightcolor=INK,
                    padx=10,
                    pady=2,
                )
            else:
                btn = ttk.Button(inner, text=label, style="Primary.TButton" if primary else "TButton")
            btn.pack(side="right", padx=(8, 0))
            made.append((btn, label))
        self._overlay_frame = mask


_EDIT_DRAFT_FIELDS = (
    "name",
    "input_mode",
    "examples",
    "placeholder",
    "test",
    "template",
    "template_kind",
    "letters",
    "sep",
    "digits",
    "digits2",
    "case_sensitive",
    "replacement",
    "overwrite",
    "advanced",
    "adv_open",
)
_WORD_DRAFT_FIELDS = (
    "name",
    "words",
    "incoming",
    "case_sensitive",
    "test",
    "replacement",
)


def _form_has_unsaved_edits(page: str, form: dict, baseline: dict) -> bool:
    fields = _EDIT_DRAFT_FIELDS if page == "edit" else _WORD_DRAFT_FIELDS
    return any(form.get(field) != baseline.get(field) for field in fields)


def _effective_rule_input_mode(form: dict) -> str:
    mode = form.get("input_mode")
    if mode in {MODE_EXAMPLES, MODE_PLACEHOLDER, MODE_TEMPLATE, MODE_ADVANCED}:
        if form.get("adv_open") and form.get("advanced") is not None:
            return MODE_ADVANCED
        return mode
    if form.get("adv_open") and form.get("advanced") is not None:
        return MODE_ADVANCED
    if form.get("template"):
        return MODE_TEMPLATE
    if (form.get("placeholder") or "").strip() and not (form.get("examples") or "").strip():
        return MODE_PLACEHOLDER
    return MODE_EXAMPLES


def _empty_rule_form() -> dict:
    return {
        "index": None,
        "name": "",
        "input_mode": MODE_EXAMPLES,
        "examples": "",
        "placeholder": "",
        "test": "",
        "template": False,
        "template_kind": "字母+数字编号",
        "letters": 3,
        "sep": "-",
        "digits": 4,
        "digits2": 3,
        "case_sensitive": False,
        "replacement": "",
        "overwrite": False,
        "advanced": None,
        "adv_open": False,
        "guessing": False,
    }


def _empty_builtin_form() -> dict:
    return {
        "index": None,
        "replacement": "",
        "test": "",
        "preview_mode": "orig",
    }


def _empty_word_form() -> dict:
    return {
        "index": None,
        "name": "",
        "words": [],
        "sel": [],
        "incoming": "",
        "message": None,
        "snap": None,
        "snap_at": None,
        "snap_stack": [],
        "case_sensitive": False,
        "test": "",
        "kind": "words",
        "replacement": "",
    }


def run(*, shoot: bool = False) -> None:
    root, dnd = create_root()
    App(root, dnd, shoot=shoot)
    root.mainloop()
