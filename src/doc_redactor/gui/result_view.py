"""Result screen: files, preview, categories, locations, write."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, OrderedDict
from dataclasses import dataclass
import os
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from PIL import Image, ImageTk

from doc_redactor.backpath import (
    MSG_CLEARED_TOP,
    MSG_OUTPUT_HINT,
    MSG_PARTIAL_BOTTOM,
    failed_file_count,
    MSG_PARTIAL_KEEP,
    MSG_RESTORE,
    MSG_WRITTEN_TOP,
    partial_banner,
    unchecked_count,
    unwritten_failure_banner,
    write_allowed,
)
from doc_redactor.gui import hf_text
from doc_redactor.gui.steps import StepBar

HF_GREY = "#e4e6e8"
HF_INK = "#5d6066"
from doc_redactor.gui.dialogs import confirm_dialog
from doc_redactor.gui.theme import (
    action_footer,
    BG_INSET,
    BG_PAGE,
    BG_SURFACE,
    HL,
    HL2,
    INK,
    INK2,
    LINE2,
    MUTED,
    PLACE,
    WARN,
    WARN_BG,
    fit_label,
    marker_for,
    save_failed_banner,
    status_style,
)
from doc_redactor import header_footer as hf
from doc_redactor.engine import redaction_label
from doc_redactor.image_redactor import blocked_advice, partial_image_notice
from doc_redactor.verify_output import is_final_failure
from doc_redactor.pdf_redactor import (
    MSG_PDF_WIDTH,
    ShortPlan,
    fit_notice,
    pdf_fit_counts,
    placeholder_choice,
    placeholder_rect,
)
from doc_redactor.leak_check import MSG_NO_HITS, MSG_NO_HITS_LINE
from doc_redactor.geometry import PREVIEW_DPI, pixmap_box_to_pdf_rect, render_page_pixmap
from doc_redactor.ruleset import MANUAL_NAME
from doc_redactor.detectors import PHOTO_NAME, QR_NAME
from doc_redactor.scan import (
    KIND_IMAGE,
    KIND_PDF,
    KIND_SHEET,
    KIND_WORD,
    CellPlace,
    FileScan,
    column_letter,
    column_mark,
    cycle_column,
    sheet_rows,
    toggle_cell,
)

# Left is the previous page, right is the next page.
PDF_PAGER = (("‹", -1), ("›", 1))
RESULT_THREE_COLUMN_WIDTH = 300 + 560 + 360 + 16 + 24

ZOOM_CHOICES = ("适应窗口", "100%", "150%", "200%")
ZOOM_FACTORS = {"适应窗口": None, "100%": 1.0, "150%": 1.5, "200%": 2.0}
MIN_MANUAL_BOX = 8
CANVAS_LEGEND = (
    "实线框 + ① = 自动命中　　虚线框 +「手」= 手动遮盖　　黄框 = 当前选中　　浅灰框 = 已取消，写出时不涂"
)
MSG_DRAW_MODE_HINT = "正在手动补框：在页面上拖出方框即可遮盖，按 Esc 结束"
PDF_PAGE_CACHE_MAX = 12
SCALED_PHOTO_CACHE_MAX = 8
CANVAS_RESIZE_DEBOUNCE_MS = 80
WRAP_LABEL_DEBOUNCE_MS = 40
HOVER_INTENT_MS = 240
HOVER_HIDE_MS = 120
PDF_PROGRESSIVE_THRESHOLD = 30
PDF_PROGRESSIVE_INITIAL = 15
PDF_PROGRESSIVE_CHUNK = 20
HIT_PICK_TOLERANCE_PX = 6
_ELLIPSIZE_CACHE_MAX = 4096
_ELLIPSIZE_CACHE: dict[tuple, str] = {}
_PDF_FIT_CACHE_MAX = 64
_PDF_FIT_CACHE: OrderedDict[tuple, str] = OrderedDict()
_PREFETCH_LOCK = threading.Lock()
_SHEET_EAGER_CELL_LIMIT = 400
_SHEET_OVERSCAN_ROWS = 15
_SHEET_OVERSCAN_COLS = 4
_SHEET_FALLBACK_VIEW_W = 900
_SHEET_FALLBACK_VIEW_H = 600
_SHEET_RESIZE_DEBOUNCE_MS = 40


@dataclass(frozen=True)
class _PdfPageGeom:
    """Cached page rect and derotation matrix so manual box release avoids reopening the PDF."""

    rect: object
    derotation_matrix: object
    page_count: int


def _write_progress_text(done: int, total: int, cur_name: str) -> str:
    if cur_name:
        return f"正在写出 {done} / {total} 个…（{cur_name}）"
    return f"正在写出 {done} / {total} 个…"


def _wheel_units(delta: int) -> int:
    if delta == 0:
        return 0
    if abs(delta) >= 120:
        return -int(delta / 120)
    return -1 if delta > 0 else 1


def _can_show_canvas(scan: FileScan) -> bool:
    return scan.status != "fail" and scan.kind in {KIND_IMAGE, KIND_PDF}


def _uses_page_canvas(app, scan: FileScan) -> bool:
    if scan.kind != KIND_PDF or scan.status == "fail":
        return False
    mode = getattr(app, "pdf_view", "auto")
    if mode == "text":
        return False
    if mode == "canvas":
        return True
    if getattr(scan, "visual_pages", ()):
        return True
    visual = {QR_NAME, PHOTO_NAME, MANUAL_NAME}
    return any(hit.category in visual for hit in scan.hits)




def clamp_page(index: int, delta: int, count: int) -> int:
    """Page index after moving by delta, kept inside the document."""
    if count <= 0:
        return 0
    return max(0, min(count - 1, index + delta))


def line_visible(text: tk.Text, index: str) -> bool:
    try:
        return bool(text.dlineinfo(index))
    except tk.TclError:
        return False


def line_fully_inside(text: tk.Text, index: str) -> bool:
    """The whole display line is inside the widget, not sliced by its edge."""
    try:
        info = text.dlineinfo(index)
    except tk.TclError:
        return False
    if not info:
        return False
    return info[1] >= 0 and info[1] + info[3] <= text.winfo_height()


# The page marker sits on the first visible line. pady keeps that line a few
# pixels under the widget edge; anything in this band still counts as the top.
_MARKER_TOP = 12


def _strip_pad_lines(text: tk.Text) -> None:
    """Remove any trailing blank padding lines added by ``scroll_page_marker``."""
    ranges = text.tag_ranges("_pad")
    if not ranges:
        return
    state = str(text.cget("state"))
    text.configure(state="normal")
    try:
        for i in range(len(ranges) - 2, -1, -2):
            text.delete(ranges[i], ranges[i + 1])
    finally:
        text.configure(state=state)


def scroll_page_marker(text: tk.Text, index: str, *, to_top: bool) -> None:
    """Put 「—— 第 N 页 ——」 at the top of the preview.

    Page 1 is the start of the text, so it goes back to the top. A later page
    is scrolled to its marker. Tk will not scroll a short tail into empty
    space, which left the previous page's last lines above the marker; blank
    lines tagged ``_pad`` at the end give the marker room to sit on the first
    visible line, and are stripped before every turn so they never accumulate.
    """
    _strip_pad_lines(text)
    if not to_top:
        text.yview(index)
        text.update_idletasks()
        info = _line_box(text, index)
        if info is None or info[1] > _MARKER_TOP:
            height = max(text.winfo_height(), 1)
            if info is not None:
                line_h = max(info[3], 12)
                needed_px = max(info[1], height)
            else:
                top_info = _line_box(text, "@0,0")
                line_h = max(top_info[3], 12) if top_info is not None else 12
                needed_px = height
            needed_lines = max(1, (needed_px + line_h - 1) // line_h + 2)
            state = str(text.cget("state"))
            text.configure(state="normal")
            try:
                text.insert("end-1c", "\n" * needed_lines, ("_pad",))
            finally:
                text.configure(state=state)
            text.yview(index)
            text.update_idletasks()
            info = _line_box(text, index)
            if info is not None and info[1] > _MARKER_TOP:
                extra_lines = max(1, (info[1] + line_h - 1) // line_h + 2)
                state = str(text.cget("state"))
                text.configure(state="normal")
                try:
                    text.insert("end-1c", "\n" * extra_lines, ("_pad",))
                finally:
                    text.configure(state=state)
                text.yview(index)
                text.update_idletasks()
    else:
        text.yview_moveto(0)
        text.update_idletasks()
    info = _line_box(text, index)
    if info is not None and info[1] < 0:
        text.yview_scroll(info[1], "pixels")
        text.update_idletasks()


def _line_box(text: tk.Text, index: str):
    try:
        return text.dlineinfo(index)
    except tk.TclError:
        return None


# Under the preview; ends with 「。」 so a clipped line is easy to spot (#28 r3 m11).
LOCATE_HINT = "点任一处高亮或右边的位置，可以定位。"



class ResultView:
    def __init__(self, app) -> None:
        self.app = app
        self.frame = ttk.Frame(app.container)
        self._photo = None
        self._hit_ranges: dict[str, int] = {}
        self._building = False
        self._saved_scroll: dict[str, float] = {}
        self._last_view_key: tuple | None = None
        self._pdf_page_cache: OrderedDict[tuple, tuple] = OrderedDict()
        self._scaled_photo_cache: OrderedDict[tuple, tuple] = OrderedDict()
        self._canvas_resize_job: str | None = None
        self._sheet_resize_job: str | None = None
        self._prefetch_job: str | None = None
        self._prefetch_poll_job: str | None = None
        self._prefetch_alive: bool = False
        self._prefetch_queue: queue.Queue = queue.Queue()
        self._prefetch_inflight: set[tuple] = set()
        self._prefetch_lock = threading.Lock()
        self._text_chunk_job: str | None = None
        self._tip_show_job: str | None = None
        self._tip_hide_job: str | None = None
        self._tip_place_job: str | None = None
        self._loc_tip_label: tk.Label | None = None
        self._banners_expanded = False
        self._clear_widget_refs()

    def _clear_widget_refs(self) -> None:
        self._pdf_pager = None
        self._preview_text = None
        self._preview_scroll = None
        self._preview_text_revealed = False
        self.loc_tree = None
        self._loc_box = None
        self._sheet_book = None
        self._sheet_canvas = None
        self._sheet_mode = False
        self._file_tree = None
        self._file_tree_ids: list[str] = []
        self._cat_tree = None
        self._cat_list: list[str] = []
        self._cat_row_ids: list[str] = []
        self._cat_total_id: str | None = None
        self._summary_inner = None
        self._summary_enabled_label = None
        self._summary_cancelled_label = None
        self._summary_after_cancelled = None
        self._hf_only_flags: list[bool] = []
        self._right_pane_frame = None
        self._right_fit_cb = None
        self._loc_head_label = None
        self._loc_unwritten_ids: set[int] = set()
        self._loc_tips: dict[str, str] = {}
        self._loc_auto_tip_rows: set[str] = set()
        self._restore_banner = None
        self._restore_btn = None
        self._write_btn = None
        self._export_btn = None
        self._write_progress_bar = None
        self._write_status_label = None
        self._locate_hint_label = None
        self._del_manual_btn = None
        self._undo_manual_btn = None
        self._redo_manual_btn = None
        self._canvas_widget = None
        self._canvas_redraw_overlay = None
        self._text_scan = None
        self._text_replacements = None
        self._text_cats = None
        self._matrix_canvas = None
        self._matrix_labels: dict[tuple[int, int], tk.Label] = {}
        self._matrix_ok_scans: list = []
        self._matrix_cats: list[str] = []
        self._matrix_counted: list[bool] = []

    def _cancel_tip_jobs(self) -> None:
        for attr in ("_tip_show_job", "_tip_hide_job", "_tip_place_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.app.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _cancel_pending_jobs(self) -> None:
        for attr in ("_canvas_resize_job", "_sheet_resize_job", "_prefetch_job", "_prefetch_poll_job", "_text_chunk_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.app.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        self._cancel_tip_jobs()

    def _capture_scroll(self) -> None:
        saved = dict(self._saved_scroll)
        if self._file_tree is not None:
            try:
                if self._file_tree.winfo_exists():
                    saved["file_tree"] = float(self._file_tree.yview()[0])
            except tk.TclError:
                pass
        if self.loc_tree is not None:
            try:
                if self.loc_tree.winfo_exists():
                    saved["loc_tree"] = float(self.loc_tree.yview()[0])
            except tk.TclError:
                pass
        if self._preview_text is not None:
            try:
                if self._preview_text.winfo_exists():
                    y = float(self._preview_text.yview()[0])
                    if self._preview_text_revealed or y > 0.0:
                        saved["preview_text"] = y
            except tk.TclError:
                pass
        if self._canvas_widget is not None:
            try:
                if self._canvas_widget.winfo_exists():
                    saved["canvas_x"] = float(self._canvas_widget.xview()[0])
                    saved["canvas_y"] = float(self._canvas_widget.yview()[0])
            except tk.TclError:
                pass
        if self._sheet_canvas is not None:
            try:
                if self._sheet_canvas.winfo_exists():
                    saved["sheet_x"] = float(self._sheet_canvas.xview()[0])
                    saved["sheet_y"] = float(self._sheet_canvas.yview()[0])
            except tk.TclError:
                pass
        self._saved_scroll = saved

    def _sync_scroll_state(self, scans) -> None:
        app = self.app
        scans_sig = tuple(str(s.path) for s in scans)
        new_key = (scans_sig, app.selected, app.pdf_page, app.sheet_tab, app.selected_cat, app.pdf_view)
        prev = self._last_view_key
        if prev is not None:
            prev_scans_sig, prev_sel, prev_page, prev_tab, prev_cat, prev_pdf_view = prev
            if prev_scans_sig != scans_sig:
                self._saved_scroll.clear()
            else:
                if prev_sel != app.selected:
                    for key in ("loc_tree", "preview_text", "canvas_x", "canvas_y", "sheet_x", "sheet_y"):
                        self._saved_scroll.pop(key, None)
                else:
                    if prev_page != app.pdf_page or prev_pdf_view != app.pdf_view:
                        for key in ("preview_text", "canvas_x", "canvas_y"):
                            self._saved_scroll.pop(key, None)
                    if prev_tab != app.sheet_tab:
                        for key in ("sheet_x", "sheet_y", "loc_tree"):
                            self._saved_scroll.pop(key, None)
                    if prev_cat != app.selected_cat:
                        self._saved_scroll.pop("loc_tree", None)
        self._last_view_key = new_key

    def present(self) -> None:
        self._prefetch_alive = True
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self._prefetch_alive = False
        self._cancel_pending_jobs()
        while True:
            try:
                self._prefetch_queue.get_nowait()
            except queue.Empty:
                break
        self._hide_loc_tip(destroy=True)
        self._saved_scroll.clear()
        self._last_view_key = None
        self._banners_expanded = False
        self.frame.pack_forget()

    def refresh(self) -> None:
        self._cancel_pending_jobs()
        self._hide_loc_tip(destroy=False)
        self._capture_scroll()
        app = self.app
        scans = app.scans
        self._sync_scroll_state(scans)
        self._clear_widget_refs()
        app.drop_step_tip()
        for child in self.frame.winfo_children():
            child.destroy()
        fonts = app.fonts
        writing = bool(getattr(app, "writing", False))
        partial_scans = [s for s in scans if _is_partial_pdf(s)]
        all_fail = bool(scans) and all(s.status == "fail" for s in scans)
        nohit_all = bool(scans) and all(s.status != "fail" and not _has_findings(s) for s in scans) and not any(
            s.status == "fail" for s in scans
        )
        if scans and not any(s.status == "fail" for s in scans) and all(
            s.status == "nohit" or not _has_findings(s) for s in scans
        ):
            nohit_all = True
        if any(_hf_only_write(s, self.app) for s in scans):
            # Header/footer removal still writes these files: not "nothing to write".
            nohit_all = False

        head = tk.Frame(self.frame, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        head.pack(fill="x")
        row = tk.Frame(head, bg=BG_SURFACE)
        row.pack(fill="x", padx=12, pady=4)
        if writing:
            title = "正在写出脱敏文件…"
        else:
            title = "已写出" if app.written else "结果预览，写出前可以逐处取消"
            if partial_scans:
                title = ("已写出 · " if app.written else "") + _partial_title(partial_scans)
        tk.Label(row, text=title, bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="right")
        StepBar(row, app).frame.pack(side="left", fill="x", expand=True)

        if getattr(app, "save_failed", False):
            save_failed_banner(self.frame, app)

        if not all_fail:
            note = tk.Frame(self.frame, bg=BG_INSET)
            note.pack(fill="x")
            tk.Label(
                note,
                text="ⓘ 原文只在这个窗口里临时显示，不会存进任何文件，关闭窗口就清除。",
                bg=BG_INSET,
                fg=INK,
                font=fonts["small"],
            ).pack(side="left", padx=12, pady=3)
            hide = tk.BooleanVar(value=app.hide_text)
            ttk.Checkbutton(
                note,
                text="隐藏原文，只看位置",
                variable=hide,
                command=lambda: self._set_hide(hide.get()),
            ).pack(side="right", padx=12)

        failures = app.write_failure_rows()
        fails = [s for s in scans if s.status == "fail"]
        many = next((s for s in scans if s.too_many), None)
        banners: list[tuple[str, object]] = []
        # Highest severity first: errors -> warnings -> info/written.
        if failures:
            failure_text = partial_banner(failures) if app.written else unwritten_failure_banner(failures)

            def _render_failures(host, _compact: bool = False, _text=failure_text) -> None:
                # Laid out by wrap_lines, so a comma never starts a line.
                _wrap_label(
                    host,
                    _text,
                    bg="#fcecec",
                    fg="#cb2f39",
                    font=fonts["small"],
                ).pack(fill="x", padx=12, pady=6)

            banners.append(("#fcecec", _render_failures))

        if fails and app.selected == "all" and not all_fail and not nohit_all:
            names = "、".join(s.path.name for s in fails)
            first_fail_idx = scans.index(fails[0])

            def _render_fails(host, _compact: bool = False, _count=len(fails), _names=names, _idx=first_fail_idx) -> None:
                tk.Label(
                    host,
                    text=f"✕ 有 {_count} 个文件没能处理（{_names}）。其他文件正常。",
                    bg="#fcecec",
                    fg="#cb2f39",
                    font=fonts["small"],
                ).pack(side="left", padx=12, pady=6)
                ttk.Button(host, text="查看", command=lambda i=_idx: self._select(i)).pack(side="left")

            banners.append(("#fcecec", _render_fails))

        if partial_scans and not app.written:
            partial_text = (
                f"⚠ {len(partial_scans)} 个文件有图片未检查。{MSG_PARTIAL_IMAGES}。"
                "未检查的图片会保留原样，具体位置见文件预览。"
            )

            def _render_partial(host, _compact: bool = False, _text=partial_text) -> None:
                _wrap_label(
                    host,
                    _text,
                    bg=WARN_BG,
                    fg=WARN,
                    font=fonts["small"],
                ).pack(fill="x", padx=12, pady=6)

            banners.append((WARN_BG, _render_partial))

        if many is not None and not all_fail:
            many_text = (
                f"⚠ {many.path.name} 命中了 {len(many.hits)} 处，比平时多很多，"
                "可能把不该遮的也遮了。请看高亮；不影响写出，可直接点「写出」。"
            )

            def _render_many(host, _compact: bool = False, _text=many_text) -> None:
                fit_label(
                    host,
                    _text,
                    bg="#fdf1e5",
                    fg="#c04700",
                    font=fonts["small"],
                ).pack(fill="x", padx=12, pady=6)

            banners.append(("#fdf1e5", _render_many))

        if app.written:
            w_bg, w_fg = (WARN_BG, WARN) if partial_scans else ("#e8f5ed", "#008035")
            written_text = (
                _partial_batch_notice(scans, app)
                if partial_scans
                else "✓ " + MSG_WRITTEN_TOP.format(n=app.written_file_count())
                + ("已删除 " + str(app.hf_written_count()) + " 个文件的页眉页脚。" if app.hf_written_count() else "")
            )

            def _render_written(host, compact: bool = False, _bg=w_bg, _fg=w_fg, _text=written_text) -> None:
                if compact:
                    _wrap_label(host, _text, bg=_bg, fg=_fg, font=fonts["small"]).pack(fill="x", padx=12, pady=6)
                else:
                    tk.Label(
                        host,
                        text=_text,
                        bg=_bg,
                        fg=_fg,
                        font=fonts["small"],
                        wraplength=920,
                        justify="left",
                        anchor="w",
                    ).pack(fill="x", padx=12, pady=6)

            banners.append((w_bg, _render_written))

        if app.note_cleared:
            def _render_cleared(host, compact: bool = False) -> None:
                text_c = "ⓘ " + MSG_CLEARED_TOP
                if compact:
                    _wrap_label(host, text_c, bg=BG_INSET, fg=INK, font=fonts["small"]).pack(fill="x", padx=12, pady=6)
                else:
                    tk.Label(
                        host,
                        text=text_c,
                        bg=BG_INSET,
                        fg=INK,
                        font=fonts["small"],
                        wraplength=920,
                        justify="left",
                        anchor="w",
                    ).pack(fill="x", padx=12, pady=6)

            banners.append((BG_INSET, _render_cleared))

        if len(banners) == 1:
            bg, builder = banners[0]
            bar = tk.Frame(self.frame, bg=bg)
            bar.pack(fill="x")
            builder(bar, False)
        elif len(banners) >= 2:
            bg, builder = banners[0]
            primary = tk.Frame(self.frame, bg=bg)
            primary.pack(fill="x")
            extra_n = len(banners) - 1
            toggle_text = "收起提示 ▴" if self._banners_expanded else f"另 {extra_n} 条提示 ▾"
            ttk.Button(
                primary,
                text=toggle_text,
                command=self._toggle_banners,
                width=0,
                padding=(8, 2),
            ).pack(side="right", padx=(4, 12), pady=4)
            content = tk.Frame(primary, bg=bg)
            content.pack(side="left", fill="x", expand=True)
            builder(content, True)
            if self._banners_expanded:
                for extra_bg, extra_builder in banners[1:]:
                    bar = tk.Frame(self.frame, bg=extra_bg)
                    bar.pack(fill="x")
                    extra_builder(bar, False)

        self._summary(scans, fonts, all_fail)

        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.columnconfigure(0, minsize=160 if app.narrow else 300)
        body.columnconfigure(1, weight=1, minsize=0 if app.narrow else 560)
        body.columnconfigure(2, minsize=320 if app.narrow else 360)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        mid = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        mid.grid(row=0, column=1, sticky="nsew")
        right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        right.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        if app.narrow:
            left.pack_propagate(False)
            right.pack_propagate(False)

        self._file_list(left, scans, fonts)
        if app.selected == "all":
            self._all_preview(mid, scans, fonts, all_fail, nohit_all)
        else:
            self._file_preview(mid, scans[app.selected], fonts)
        self._right_pane(right, scans, fonts)
        # Footer first (side=bottom) so the write bar keeps its height when the
        # preview panes want more than the 640px window.
        self._foot(scans, fonts, all_fail, nohit_all)
        body.pack(fill="both", expand=True, padx=12, pady=(4, 4))

    def _toggle_banners(self) -> None:
        self._banners_expanded = not self._banners_expanded
        self.refresh()

    def _set_hide(self, value: bool) -> None:
        self.app.hide_text = value
        self.refresh()

    def _select(self, value) -> None:
        if getattr(self, "_building", False):
            return
        if self.app.selected == value:
            return
        self.app.selected = value
        self.app.selected_cat = None
        self.app.current_hit = None
        self.app.pdf_page = 0
        self.app.sheet_tab = 0
        self.refresh()

    def _summary(self, scans, fonts, all_fail: bool) -> None:
        bar = tk.Frame(self.frame, bg=BG_SURFACE)
        bar.pack(fill="x")
        inner = tk.Frame(bar, bg=BG_SURFACE)
        inner.pack(fill="x", padx=12, pady=4)
        # Marks the top-bar counts so tests read 失败 N here, not the bottom bar (r2-3).
        inner.top_counts = True
        if all_fail:
            tk.Label(inner, text="0", bg=BG_SURFACE, fg=INK, font=fonts["mono_big"]).pack(side="left")
            tk.Label(inner, text=" 个文件可处理", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
            tk.Label(
                inner,
                text=f"    ✕ {len(scans)} 个文件全部失败",
                bg=BG_SURFACE,
                fg="#cb2f39",
                font=fonts["small"],
            ).pack(side="left")
            return
        enabled = writable_hit_total(scans, written=self.app.written, write_errors=self.app.write_errors)
        cancelled_n = sum(len(s.visible_hits) - s.enabled_count() for s in scans if s.status != "fail")
        # Each file in exactly one bucket, same order as the file list's own
        # status: 失败 > 没法检查 > 部分脱敏 > 有命中 > 无命中.
        # The buckets add up to 共 N (#51 M1 and the top-bar partition).
        buckets = [_top_bucket(s, self.app) for s in scans]
        n_fail = buckets.count("fail")
        n_unchecked = buckets.count("unchecked")
        n_partial = buckets.count("partial")
        n_hit = buckets.count("hit")
        n_no = buckets.count("no")
        n_hf_only = sum(1 for s in scans if _hf_only_write(s, self.app) and not _is_partial_pdf(s))
        self._summary_inner = inner
        self._hf_only_flags = [_hf_only_write(s, self.app) for s in scans]
        # n_fail equals failed_file_count (bottom bar): scan failures plus files not written.
        tk.Label(inner, text=f"共 {len(scans)} 个文件", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        verb = "已替换" if self.app.written else "将替换"
        tk.Label(inner, text=f"    {verb} ", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        enabled_lab = tk.Label(inner, text=str(enabled), bg=BG_SURFACE, fg=INK, font=fonts["mono_big"])
        enabled_lab.pack(side="left")
        self._summary_enabled_label = enabled_lab
        tk.Label(inner, text=" 处", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        if cancelled_n:
            cancelled_lab = tk.Label(
                inner,
                text=f"    （你取消了 {cancelled_n} 处）",
                bg=BG_SURFACE,
                fg="#c04700",
                font=fonts["small"],
            )
            cancelled_lab.pack(side="left")
            self._summary_cancelled_label = cancelled_lab
        hit_lab = tk.Label(inner, text=f"    ✓ 有命中 {n_hit}", bg=BG_SURFACE, fg="#008035", font=fonts["small"])
        hit_lab.pack(side="left")
        self._summary_after_cancelled = hit_lab
        tk.Label(inner, text=f"    — 无命中 {n_no}", bg=BG_SURFACE, fg=MUTED, font=fonts["small"]).pack(side="left")
        if n_hf_only:
            # #34 次项: these 0-hit files are still written (header/footer only).
            tk.Label(
                inner,
                text=f"（其中 {n_hf_only} 份只删页眉页脚{'已' if self.app.written else '将'}写出）",
                bg=BG_SURFACE,
                fg=MUTED,
                font=fonts["small"],
            ).pack(side="left")
        if n_unchecked:
            tk.Label(inner, text=f"    ⚠ 没法检查 {n_unchecked}", bg=BG_SURFACE, fg="#c04700", font=fonts["small"]).pack(
                side="left"
            )
        if n_partial:
            tk.Label(
                inner, text=f"    ⚠ 部分脱敏 {n_partial}", bg=BG_SURFACE, fg=WARN, font=fonts["small"]
            ).pack(side="left")
        tk.Label(inner, text=f"    ✕ 失败 {n_fail}", bg=BG_SURFACE, fg="#cb2f39", font=fonts["small"]).pack(side="left")
        for part, tone in hf_text.top_parts(scans, self.app.remove_hf, self.app.written):
            tk.Label(
                inner,
                text=f"    {part}",
                bg=BG_SURFACE,
                fg=_tone_fg(tone),
                font=fonts["small"],
            ).pack(side="left")

    def _file_list(self, parent, scans, fonts) -> None:
        # Pack the notice first so the tree keeps the remaining height.
        # The filename column is too narrow for the full sentence.
        notices = []
        for scan in scans:
            text = _file_notice(scan, self.app)
            if text:
                notices.append((scan.path.name, text, "info"))
            note, tone = hf_text.file_note_tone(scan, self.app.remove_hf)
            if note:
                notices.append((scan.path.name, note, tone))
        if notices:
            box = tk.Frame(parent, bg=BG_INSET)
            box.pack(side="bottom", fill="x")
            for name, text, *tone in notices:
                _wrap_label(box, name, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
                    fill="x", padx=6, pady=(2, 0)
                )
                fg = _tone_fg(tone[0]) if tone else INK
                _wrap_label(box, text, bg=BG_INSET, fg=fg, font=fonts["small"]).pack(fill="x", padx=6, pady=(0, 2))
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text=f"文件 {len(scans)}", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        # Files.Treeview: a selected row keeps its status colour (#34 次项).
        tree_wrap = tk.Frame(parent, bg=BG_SURFACE)
        tree_wrap.pack(fill="both", expand=True)
        file_scroll = ttk.Scrollbar(tree_wrap, orient="vertical")
        tree = ttk.Treeview(
            tree_wrap,
            columns=("name", "n"),
            show="headings",
            selectmode="browse",
            style="Files.Treeview",
        )
        file_scroll.configure(command=tree.yview)

        scroll_shown = [False]

        def on_file_yscroll(first, last) -> None:
            file_scroll.set(first, last)
            try:
                f, l = float(first), float(last)
            except (TypeError, ValueError):
                return
            needs = not (f <= 0.0 and l >= 1.0)
            if needs == scroll_shown[0]:
                return
            scroll_shown[0] = needs
            try:
                if needs:
                    if tree.winfo_manager() == "pack":
                        file_scroll.pack(side="right", fill="y", before=tree)
                    else:
                        file_scroll.pack(side="right", fill="y")
                else:
                    file_scroll.pack_forget()
            except tk.TclError:
                pass

        tree.configure(yscrollcommand=on_file_yscroll)
        self._file_tree = tree
        tree.heading("name", text="文件")
        tree.heading("n", text="替换数")
        # "⚠ 命中偏多  入组统计报告_V2.pdf" is about 227px in the UI font.
        tree.column("name", width=240, minwidth=220, stretch=True)
        tree.column("n", width=56, minwidth=48, stretch=False, anchor="e")
        tree.tag_configure("ok", foreground="#008035")
        tree.tag_configure("bad", foreground="#cb2f39")
        tree.tag_configure("no", foreground="#6c6c6c")
        tree.tag_configure("warn", foreground="#c04700")
        total = writable_hit_total(scans, written=self.app.written, write_errors=self.app.write_errors)
        all_tag = "warn" if any(_is_partial_pdf(s) for s in scans) else "ok"
        all_id = tree.insert("", "end", values=("▤ 全部文件", total), tags=(all_tag,))
        ids = [all_id]
        hf_rows: dict[str, int] = {}
        writing = bool(getattr(self.app, "writing", False))
        for index, scan in enumerate(scans):
            kind, status_text, tag = _scan_status(scan, self.app)
            icon, text, _ = status_style(kind)
            if kind == "partial":
                icon, text = "⚠", "部分脱敏"
                if not scan.will_write() or (self.app.written and not _partial_written(scan, self.app)):
                    text += "，未写出"
            if kind == "unlocated":
                text = status_text
            # A blocked or refused file writes nothing, so its row adds nothing
            # to 全部文件.
            if counts_toward_write(scan, written=self.app.written, write_errors=self.app.write_errors):
                count = scan.enabled_count()
            else:
                count = "—"
            label = f"{icon} {scan.path.name}"
            if kind in {"skipped", "unlocated", "blocked"}:
                label = f"{icon} {scan.path.name}  {text}"
            elif kind in {"many", "nowrite", "nohit_unwritten", "partial"}:
                label = f"{icon} {text}  {scan.path.name}"
            item = tree.insert("", "end", values=(label, count), tags=(tag,))
            ids.append(item)
            sub = _hf_file_row(scan, self.app)
            if sub is not None:
                # One line under the file: its own 「去掉页眉页脚」 box.
                disabled = _hf_box_disabled(scan, self.app) or writing
                row = tree.insert("", "end", values=(sub, ""), tags=("hf_off" if disabled else "hf",))
                hf_rows[row] = index
        self._file_tree_ids = list(ids)
        tree.tag_configure("hf", foreground=INK)
        tree.tag_configure("hf_off", foreground=PLACE)
        target = ids[0] if self.app.selected == "all" else ids[self.app.selected + 1]
        self._building = True
        try:
            tree.selection_set(target)
        finally:
            self._building = False
        saved_file_y = self._saved_scroll.get("file_tree")
        if saved_file_y is None:
            tree.see(target)
        tree.pack(side="left", fill="both", expand=True)
        if saved_file_y is not None:
            tree.yview_moveto(saved_file_y)
            tree.after_idle(lambda t=tree, y=saved_file_y: t.winfo_exists() and t.yview_moveto(y))

        def on_sel(_e=None):
            if getattr(self, "_building", False):
                return
            sel = tree.selection()
            if not sel:
                return
            if sel[0] in hf_rows:
                # Selecting/navigating an hf_row via arrow keys or selection_set
                # must never mutate scan.hf_keep.
                return
            index = ids.index(sel[0])
            self._select("all" if index == 0 else index - 1)

        def on_click(event):
            row = tree.identify_row(event.y)
            if row in hf_rows:
                index = hf_rows[row]
                scan = scans[index]
                if not _hf_box_disabled(scan, self.app) and not getattr(self.app, "writing", False):
                    self.app.toggle_file_hf(scan)
                return "break"
            return None

        def on_space(_event=None):
            row = tree.focus()
            if not row:
                sel = tree.selection()
                row = sel[0] if sel else ""
            if row in hf_rows:
                index = hf_rows[row]
                scan = scans[index]
                if not _hf_box_disabled(scan, self.app) and not getattr(self.app, "writing", False):
                    self.app.toggle_file_hf(scan)
                return "break"
            return None

        tree.bind("<<TreeviewSelect>>", on_sel)
        tree.bind("<Button-1>", on_click)
        tree.bind("<space>", on_space)

    def _all_preview(self, parent, scans, fonts, all_fail, nohit_all) -> None:
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text="全部文件合计", bg=BG_INSET, fg=INK, font=fonts["bold"]).pack(side="left", padx=10, pady=5)
        body = tk.Frame(parent, bg=BG_SURFACE)
        body.pack(fill="both", expand=True)
        if all_fail:
            _empty_state(
                body,
                "✕",
                f"{len(scans)} 个文件都没能处理",
                "可能是文件放在了网络盘且已断开，或都不是支持的格式。请把文件复制到本机再拖进来。",
                [("回到选文件", self.app.back_to_files, True)],
                fonts,
                bad=True,
            )
            return
        if nohit_all:
            _empty_state(
                body,
                "—",
                "这批文件里没有找到要遮的内容",
                "已完成筛查且未命中的文件会标为【已处理-非敏感】。请核对所选规则，扫描件可能漏识别。",
                [("检查规则", self.app.leave_to_rules, True), ("换一批文件", self.app.back_to_files, False)],
                fonts,
            )
            return
        cats = self.app.category_order()
        ok_scans = [s for s in scans if s.status != "fail"]
        self._category_matrix(body, cats, ok_scans, fonts)

    def _category_matrix(self, parent, cats, ok_scans, fonts) -> None:
        """Category names stay inside the name column. Count columns match the header text."""
        # After a write, a file that was not written keeps its found counts,
        # says 未写出 in the 合计 row, and adds nothing to the totals.
        counted = [not self.app.written or self._counts_toward_write(scan) for scan in ok_scans]
        small = fonts["small"]
        skipped = [scan.path.name for scan, ok in zip(ok_scans, counted) if not ok]
        if skipped:
            note = MSG_MATRIX_UNWRITTEN.format(names="、".join(skipped))
            _wrap_label(parent, note, bg=BG_SURFACE, fg=INK2, font=small).pack(side="bottom", fill="x", padx=8, pady=(0, 4))

        wrap = tk.Frame(parent, bg=BG_SURFACE)
        wrap.pack(fill="both", expand=True, padx=1, pady=2)
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        canvas = tk.Canvas(wrap, bg=BG_SURFACE, highlightthickness=0, bd=0)
        yscroll = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        xscroll = ttk.Scrollbar(wrap, orient="horizontal", command=canvas.xview)
        canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        self._matrix_canvas = canvas

        table = tk.Frame(canvas, bg=BG_SURFACE)
        win_id = canvas.create_window((0, 0), window=table, anchor="nw")
        headers = ["类别"] + [_short_type(scan) for scan in ok_scans] + ["合计"]
        ncols = len(headers)
        grand_est = sum(scan.enabled_count() for scan, ok in zip(ok_scans, counted) if ok)
        count_w = max(
            [small.measure("Word"), small.measure("88")]
            + [small.measure(h) for h in headers[1:]]
            + [small.measure(str(scan.enabled_count())) for scan in ok_scans]
            + [small.measure(str(grand_est))]
        ) + 4
        # 「方案号清单」 fits on one line. Longer names wrap inside this column.
        name_w = small.measure("② 方案号清单") + 8
        min_table_w = name_w + (ncols - 1) * count_w + 4
        table.columnconfigure(0, weight=1, minsize=name_w)
        for col in range(1, ncols):
            table.columnconfigure(col, minsize=count_w, weight=0)
        name_labels: list[tk.Label] = []
        matrix_labels: dict[tuple[int, int], tk.Label] = {}

        def cell(row: int, col: int, text: str, *, header: bool = False, name: bool = False) -> tk.Label:
            bg = BG_INSET if header or row == len(cats) + 1 else BG_SURFACE
            fg = INK2 if header else INK
            lab = tk.Label(
                table,
                text=text,
                bg=bg,
                fg=fg,
                font=small,
                anchor="w" if col == 0 else "center",
                justify="left",
                padx=0,
                pady=1,
                wraplength=(name_w - 4) if name else 0,
            )
            lab.grid(row=row, column=col, sticky="nsew")
            if name:
                name_labels.append(lab)
            matrix_labels[(row, col)] = lab
            return lab

        for col, title in enumerate(headers):
            cell(0, col, title, header=True)
        self._matrix_labels = matrix_labels
        self._matrix_ok_scans = list(ok_scans)
        self._matrix_cats = list(cats)
        self._matrix_counted = list(counted)
        for index, cat in enumerate(cats):
            cell(index + 1, 0, f"{marker_for(index)} {cat}", name=True)
            total = 0
            for file_index, scan in enumerate(ok_scans):
                count = sum(1 for hit in scan.enabled_hits if hit.category == cat)
                if counted[file_index]:
                    total += count
                cell(index + 1, file_index + 1, str(count))
            cell(index + 1, ncols - 1, str(total))
        cell(len(cats) + 1, 0, "合计", name=True)
        grand = 0
        for file_index, scan in enumerate(ok_scans):
            count = scan.enabled_count()
            if counted[file_index]:
                grand += count
                cell(len(cats) + 1, file_index + 1, str(count))
            else:
                cell(len(cats) + 1, file_index + 1, "—")
        cell(len(cats) + 1, ncols - 1, str(grand))

        state = {"busy": False, "x_shown": False, "y_shown": False, "last_key": None}

        def sync(_event=None) -> None:
            if state["busy"] or not (canvas.winfo_exists() and table.winfo_exists()):
                return
            state["busy"] = True
            try:
                cw = canvas.winfo_width()
                ch = canvas.winfo_height()
                if cw <= 1 or ch <= 1:
                    return
                target_w = max(cw, min_table_w)
                req_w = max(min_table_w, table.winfo_reqwidth())
                req_h = table.winfo_reqheight()
                sr_w = max(target_w, req_w)
                sr_h = max(ch, req_h)
                key = (cw, ch, sr_w, req_h)
                if key == state["last_key"]:
                    return
                state["last_key"] = key
                canvas.itemconfigure(win_id, width=target_w)
                canvas.configure(scrollregion=(0, 0, max(1, sr_w), max(1, sr_h)))
                need_x = sr_w > cw + 1
                if need_x != state["x_shown"]:
                    state["x_shown"] = need_x
                    if need_x:
                        xscroll.grid(row=1, column=0, sticky="ew")
                    else:
                        xscroll.grid_remove()
                need_y = req_h > ch + 1
                if need_y != state["y_shown"]:
                    state["y_shown"] = need_y
                    if need_y:
                        yscroll.grid(row=0, column=1, sticky="ns")
                    else:
                        yscroll.grid_remove()
                bbox = table.grid_bbox(0, 0)
                if bbox and bbox[2] >= 40:
                    # Wrap inside the name cell. Wider than the cell clips the last glyph.
                    wrap_w = max(40, bbox[2] - 4)
                    for lab in name_labels:
                        if int(lab.cget("wraplength")) != wrap_w:
                            lab.configure(wraplength=wrap_w)
            except tk.TclError:
                pass
            finally:
                state["busy"] = False

        def on_ywheel(event) -> str:
            units = _wheel_units(getattr(event, "delta", 0))
            if units and state["y_shown"]:
                canvas.yview_scroll(units, "units")
                return "break"
            return ""

        def on_xwheel(event) -> str:
            units = _wheel_units(getattr(event, "delta", 0))
            if units and state["x_shown"]:
                canvas.xview_scroll(units, "units")
                return "break"
            return ""

        for widget in (canvas, table):
            widget.bind("<MouseWheel>", on_ywheel, add="+")
            widget.bind("<Shift-MouseWheel>", on_xwheel, add="+")
            widget.bind("<Button-4>", lambda _e: (canvas.yview_scroll(-1, "units"), "break")[1] if state["y_shown"] else "", add="+")
            widget.bind("<Button-5>", lambda _e: (canvas.yview_scroll(1, "units"), "break")[1] if state["y_shown"] else "", add="+")

        # Grid works out column widths at idle time, after <Configure>; read
        # the cell width then, or the names wrap to the previous width.
        canvas.bind("<Configure>", lambda _e: canvas.after_idle(sync), add="+")
        table.bind("<Configure>", lambda _e: canvas.after_idle(sync), add="+")
        canvas.after_idle(sync)

    def _file_preview(self, parent, scan: FileScan, fonts) -> None:
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        # Filename on its own row. Radios and the PDF pager each get a row too:
        # at 960px the side panes stay wide enough for full names, so the middle
        # column cannot hold "原文高亮" and "第 n / n 页" on one line.
        title_row = tk.Frame(head, bg=BG_INSET)
        title_row.pack(fill="x")
        tk.Label(title_row, text=scan.path.name, bg=BG_INSET, fg=INK, font=fonts["mono_font"]).pack(
            side="left", padx=10, pady=(4, 0)
        )
        tk.Label(
            title_row, text=_type_name(scan.kind), bg=BG_INSET, fg=INK2, font=fonts["small"], relief="solid", bd=1
        ).pack(side="left", pady=(4, 0))
        blocked = _blocked_reason(scan)
        has_prev = (
            scan.status != "fail"
            and not blocked
            and bool(scan.hits or _is_partial_pdf(scan) or _can_show_canvas(scan))
        )
        # Keep the detailed image list scrollable, so a long PDF cannot push
        # the document preview and export controls out of the window.
        partial_notice = _partial_file_notice(scan, self.app) if not blocked else ""
        if partial_notice:
            warning = tk.Frame(head, bg=WARN_BG)
            warning.pack(fill="x", padx=4, pady=(2, 0))
            scroll = ttk.Scrollbar(warning, orient="vertical")
            scroll.pack(side="right", fill="y")
            detail = tk.Text(
                warning, height=3, width=1, wrap="word", relief="flat", bd=0,
                padx=4, pady=3, font=fonts["small"], bg=WARN_BG, fg=WARN,
                yscrollcommand=scroll.set,
            )
            detail.partial_image_warning = True
            detail.insert("1.0", partial_notice)
            detail.configure(state="disabled")
            detail.pack(fill="x")
            scroll.configure(command=detail.yview)
        notice = "" if blocked else _file_notice(scan, self.app)
        if notice:
            _wrap_label(head, notice, bg=BG_INSET, fg=INK, font=fonts["small"]).pack(fill="x", padx=8, pady=(1, 0))
        if has_prev:
            notes = hf_text.preview_notes(scan, self.app.remove_hf)
            for i, line in enumerate(notes):
                _wrap_label(head, line, bg=BG_INSET, fg=INK if i == 0 else INK2, font=fonts["small"]).pack(
                    fill="x", padx=8, pady=(1 if i == 0 else 0, 1 if i == len(notes) - 1 else 0)
                )
            bar = hf_text.confirm_bar(scan, self.app.remove_hf, self.app.written)
            if bar is not None:
                self._confirm_bar(head, scan, bar, fonts)
        if has_prev:
            controls = tk.Frame(head, bg=BG_INSET)
            controls.pack(fill="x")
            mode = tk.StringVar(value=self.app.preview_mode)
            self._preview_mode_var = mode
            if scan.kind == KIND_IMAGE:
                ttk.Radiobutton(
                    controls, text="画框", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                ).pack(side="left", padx=(8, 0))
                ttk.Radiobutton(
                    controls, text="遮盖后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                ).pack(side="left")
            else:
                in_canvas = _uses_page_canvas(self.app, scan)
                if in_canvas:
                    ttk.Radiobutton(
                        controls, text="原图画框", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left", padx=(8, 0))
                    ttk.Radiobutton(
                        controls, text="遮盖后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left")
                else:
                    ttk.Radiobutton(
                        controls, text="原文高亮", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left", padx=(8, 0))
                    ttk.Radiobutton(
                        controls, text="替换后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left")
                if scan.kind == KIND_PDF:
                    ttk.Button(
                        controls,
                        text="切回文字预览" if in_canvas else "页面图版（切换）",
                        command=lambda c=in_canvas: self.app.set_pdf_view("text" if c else "canvas"),
                    ).pack(side="left", padx=8)
            if scan.kind == KIND_SHEET:
                tk.Label(controls, text="公式未改", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
                tk.Label(
                    controls,
                    text="点击高亮单元格可切换是否替换",
                    bg=BG_INSET,
                    fg=MUTED,
                    font=fonts["small"],
                ).pack(side="left", padx=(0, 8))
        if scan.kind == KIND_PDF and has_prev and scan.pages:
            pager = tk.Frame(head, bg=BG_INSET)
            pager.pack(fill="x")
            self._pdf_pager = pager
            # Pack left to right: previous, page label, next.
            for glyph, delta in PDF_PAGER:
                ttk.Button(pager, text=glyph, command=lambda d=delta: self._turn(d), width=2).pack(
                    side="left", padx=(8, 0) if delta < 0 else (0, 4)
                )
                if delta < 0:
                    tk.Label(
                        pager,
                        text=f"第 {self.app.pdf_page + 1} / {len(scan.pages)} 页",
                        bg=BG_INSET,
                        fg=INK,
                        font=fonts["mono_font"],
                    ).pack(side="left", padx=4)

        if has_prev and _can_show_canvas(scan) and (scan.kind == KIND_IMAGE or _uses_page_canvas(self.app, scan)):
            tools = tk.Frame(head, bg=BG_INSET)
            tools.pack(fill="x", pady=(2, 0))
            locked = bool(self.app.written or getattr(self.app, "writing", False))
            draw_active = bool(self.app.draw_mode and not locked)
            draw_label = "完成补框" if draw_active else "手动补框"
            btn_pad = (8, 4) if self.app.narrow else (10, 5)
            hist_pad = (6, 4) if self.app.narrow else (8, 5)
            draw_btn = ttk.Button(
                tools,
                text=draw_label,
                style="Primary.TButton" if draw_active else "TButton",
                command=self.app.toggle_draw_mode,
                width=0,
                padding=btn_pad,
            )
            if locked:
                draw_btn.state(["disabled"])
            draw_btn.pack(side="left", padx=(8, 4))
            cur_hit = self.app.hit_by_id(self.app.current_hit)
            can_del_manual = (
                not locked
                and cur_hit is not None
                and cur_hit.category == MANUAL_NAME
            )
            page_idx = self.app.pdf_page if scan.kind == KIND_PDF else 0
            page_manual_count = sum(
                1 for hit in scan.hits if hit.category == MANUAL_NAME and hit.page == page_idx
            )
            del_btn = ttk.Button(
                tools,
                text="删除此框",
                command=self.app.delete_current_manual,
                width=0,
                padding=btn_pad,
            )
            if not can_del_manual:
                del_btn.state(["disabled"])
            del_btn.pack(side="left", padx=2)
            self._del_manual_btn = del_btn
            clear_btn = ttk.Button(
                tools,
                text="清空本页手框",
                command=lambda s=scan: self._confirm_clear_manual(s),
                width=0,
                padding=btn_pad,
            )
            if locked or page_manual_count == 0:
                clear_btn.state(["disabled"])
            clear_btn.pack(side="left", padx=2)
            can_undo = (not locked) and bool(getattr(self.app, "_manual_undo", ()))
            can_redo = (not locked) and bool(getattr(self.app, "_manual_redo", ()))
            undo_btn = ttk.Button(
                tools,
                text="撤销",
                command=self.app.undo_manual,
                width=0,
                padding=hist_pad,
            )
            if not can_undo:
                undo_btn.state(["disabled"])
            undo_btn.pack(side="left", padx=2)
            self._undo_manual_btn = undo_btn
            redo_btn = ttk.Button(
                tools,
                text="重做",
                command=self.app.redo_manual,
                width=0,
                padding=hist_pad,
            )
            if not can_redo:
                redo_btn.state(["disabled"])
            redo_btn.pack(side="left", padx=2)
            self._redo_manual_btn = redo_btn
            zoom_row = tools
            if self.app.narrow:
                if self._pdf_pager is not None:
                    zoom_row = self._pdf_pager
                else:
                    zoom_row = tk.Frame(head, bg=BG_INSET)
                    zoom_row.pack(fill="x")
            zoom = ttk.Combobox(zoom_row, values=list(ZOOM_CHOICES), state="readonly", width=10)
            zoom.set(self.app.zoom_mode)
            zoom.bind("<<ComboboxSelected>>", lambda e: self.app.set_zoom_mode(zoom.get()))
            zoom.pack(side="right", padx=(0, 8))
            tk.Label(zoom_row, text="缩放", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(side="right")
            if draw_active:
                draw_hint = tk.Frame(head, bg=WARN_BG)
                draw_hint.pack(fill="x", padx=4, pady=(2, 0))
                _wrap_label(
                    draw_hint,
                    MSG_DRAW_MODE_HINT,
                    bg=WARN_BG,
                    fg=WARN,
                    font=fonts["small"],
                ).pack(fill="x", padx=6, pady=3)
            _wrap_label(head, CANVAS_LEGEND, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
                fill="x", padx=8, pady=(0, 2)
            )

        body = tk.Frame(parent, bg=BG_SURFACE)
        if scan.status == "fail":
            body.pack(fill="both", expand=True)
            _empty_state(
                body,
                "✕",
                "打不开这个文件",
                scan.error or "",
                [("从列表移除", lambda: self.app.remove_scan(scan), False)],
                fonts,
                bad=True,
            )
            return
        if blocked:
            body.pack(fill="both", expand=True)
            _empty_state(
                body,
                "⚠",
                MSG_BLOCKED_TITLE,
                f"{blocked}。{blocked_advice(blocked)}。",
                [
                    ("去看规则", self.app.leave_to_rules, False),
                    ("从列表移除", lambda s=scan: self.app.remove_scan(s), False),
                ],
                fonts,
            )
            return
        if not scan.hits and (
            not _is_partial_pdf(scan) or int(getattr(scan, "unlocated_count", 0) or 0) > 0
        ):
            unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
            in_canvas_for_unlocated = (
                unlocated > 0
                and not self.app.written
                and _can_show_canvas(scan)
                and getattr(self.app, "pdf_view", "auto") == "canvas"
            )
            if unlocated > 0 and not in_canvas_for_unlocated:
                body.pack(fill="both", expand=True)
                unloc_btns = []
                if _can_show_canvas(scan) and not self.app.written:
                    unloc_btns.append(("打开页面图版手动补框", lambda: self.app.set_pdf_view("canvas"), True))
                unloc_btns.extend([
                    ("去看规则", self.app.leave_to_rules, False),
                    ("从列表移除", lambda s=scan: self.app.remove_scan(s), False),
                ])
                _empty_state(
                    body,
                    "⚠",
                    f"{unlocated} 处无法定位，未写出",
                    "文字里找到了，但定不到页面上的位置。这个文件不写出，避免原文留下。",
                    unloc_btns,
                    fonts,
                )
                return
            if in_canvas_for_unlocated:
                _wrap_label(
                    body,
                    f"⚠ {unlocated} 处无法定位，未写出。可在页面图版上手动补框，或点上方「切回文字预览」返回提示。",
                    bg=WARN_BG,
                    fg=WARN,
                    font=fonts["small"],
                ).pack(fill="x", padx=8, pady=(4, 0))
            elif _hf_only_write(scan, self.app):
                body.pack(fill="both", expand=True)
                _empty_state(
                    body,
                    "✓" if self.app.written else "—",
                    _hf_only_line(self.app),
                    "所选规则在这个文件里都没有命中，只删除了页眉页脚。"
                    + ("脱敏件已写出。" if self.app.written else "写出时会生成脱敏件。"),
                    [("去看规则", self.app.leave_to_rules, False)],
                    fonts,
                )
                return
            elif self.app.written or not _can_show_canvas(scan):
                body.pack(fill="both", expand=True)
                _empty_state(
                    body,
                    "—",
                    "没有找到要遮的内容",
                    (MSG_NO_HITS_LINE if self.app.write_notes.get(str(scan.path)) == MSG_NO_HITS
                     else "未命中所选规则。请核对规则范围，扫描件可能漏识别。"),
                    [("去看规则", self.app.leave_to_rules, False)],
                    fonts,
                )
                return
            else:
                # Before a write, canvas-capable files still show the page so the user can add manual boxes.
                tk.Label(
                    body,
                    text="未命中所选规则。请检查页面，必要时手动补框。",
                    bg=BG_SURFACE,
                    fg=INK2,
                    font=fonts["small"],
                    wraplength=520,
                    justify="left",
                    anchor="w",
                ).pack(fill="x", padx=8, pady=(4, 0))
        # Pack the locator under the preview before the expanding body, or the
        # 960px middle column clips it.
        foot = tk.Frame(parent, bg=BG_INSET)
        foot.pack(side="bottom", fill="x")
        cur = self.app.hit_by_id(self.app.current_hit)
        if cur is not None:
            hint = f"当前：{cur.location} · {self.app.marker(cur.category)} {cur.category}"
        else:
            hint = LOCATE_HINT
        hint_box = fit_label(foot, hint, bg=BG_INSET, fg=INK2, font=fonts["small"])
        hint_box.pack(fill="x", padx=8, pady=4)
        msg_children = [w for w in hint_box.winfo_children() if w.winfo_class() == "Message"]
        self._locate_hint_label = msg_children[0] if msg_children else None

        body.pack(fill="both", expand=True)
        if scan.kind == KIND_IMAGE:
            self._image_canvas(body, scan)
        elif scan.kind == KIND_SHEET:
            self._sheet_preview(body, scan, fonts)
        elif scan.kind == KIND_PDF and _uses_page_canvas(self.app, scan):
            self._page_canvas(body, scan)
        else:
            self._text_preview(body, scan, fonts)

    def _sheet_preview(self, parent, scan: FileScan, fonts) -> None:
        sheets = list(scan.sheets)
        if not sheets:
            self._text_preview(parent, scan, fonts)
            return
        index = self.app.sheet_tab
        if index < 0 or index >= len(sheets):
            index = 0
            self.app.sheet_tab = 0
        book = ttk.Notebook(parent)
        book.pack(fill="both", expand=True)
        self._sheet_book = book
        pages = []
        for sheet in sheets:
            page = tk.Frame(book, bg=BG_SURFACE)
            book.add(page, text=sheet.title or "表")
            pages.append(page)
        self._sheet_grid(pages[index], scan, sheets[index], fonts)
        self._building = True
        try:
            book.select(index)
        except tk.TclError:
            pass
        finally:
            self._building = False

        def on_tab(_event=None) -> None:
            if getattr(self, "_building", False) or not book.winfo_exists():
                return
            try:
                chosen = book.index(book.select())
            except tk.TclError:
                return
            if chosen == self.app.sheet_tab:
                return
            self.app.sheet_tab = chosen
            self.app.current_hit = None
            self.refresh()

        book.bind("<<NotebookTabChanged>>", on_tab)

    def _sheet_grid(self, parent, scan: FileScan, sheet, fonts) -> None:
        yscroll = ttk.Scrollbar(parent, orient="vertical")
        xscroll = ttk.Scrollbar(parent, orient="horizontal")
        canvas = tk.Canvas(
            parent,
            bg=BG_SURFACE,
            highlightthickness=0,
        )
        # Keep scrollbars permanently packed (matches pre-change layout and avoids Tk livelock).
        yscroll.pack(side="right", fill="y")
        xscroll.pack(side="bottom", fill="x")
        canvas.pack(fill="both", expand=True)
        self._sheet_canvas = canvas
        cells = list(sheet.cells)
        if not cells:
            yscroll.configure(command=canvas.yview)
            xscroll.configure(command=canvas.xview)
            canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set, scrollregion=(0, 0, 1, 1))
            return

        columns = sorted({cell.column for cell in cells})
        rows = sorted({cell.row for cell in cells})
        n_cols = len(columns)
        n_rows = len(rows)
        row_index = {r: j for j, r in enumerate(rows)}
        col_index = {c: i for i, c in enumerate(columns)}
        by_pos = {(cell.column, cell.row): cell for cell in cells}
        hit_map = {h.hit_id: h for h in scan.hits}
        initial_hit_count = len(scan.hits)
        col_hits_by_col: dict[int, list] = {}
        for hit in scan.hits:
            place = hit.place
            if isinstance(place, CellPlace) and place.sheet == sheet.index:
                col_hits_by_col.setdefault(place.column, []).append(hit)

        col_w, row_h = 96, 28
        origin_x, origin_y = 8, 8
        total_w = origin_x + (n_cols + 1) * col_w + 8
        total_h = origin_y + (n_rows + 1) * row_h + 8
        replacements = self.app.ruleset.replacements()
        virtual = (n_rows * n_cols) > _SHEET_EAGER_CELL_LIMIT
        cell_items: dict[tuple[int, int], tuple[int, int | None, int]] = {}
        drawn_window: list[tuple[int, int, int, int] | None] = [None]
        rendering = [False]

        def _col_state(col: int) -> str:
            group = col_hits_by_col.get(col)
            if not group:
                return "off"
            on = sum(1 for h in group if h.enabled)
            if on == len(group):
                return "on"
            if on == 0:
                return "off"
            return "mixed"

        def _draw_cell(column: int, row: int, i: int, j: int) -> None:
            cell = by_pos.get((column, row))
            x = origin_x + (i + 1) * col_w
            y = origin_y + (j + 1) * row_h
            shown, yellow = self._sheet_cell_face(scan, cell, replacements, hit_map=hit_map)
            has_hits = bool(
                cell is not None
                and not cell.formula
                and any(hit_id in hit_map for hit_id in cell.hit_ids)
            )
            fill = HL2 if yellow else BG_SURFACE
            tag = f"c-{column}-{row}"
            if yellow:
                tags = (tag, "hitcell", "yellow")
            elif has_hits:
                tags = (tag, "hitcell")
            else:
                tags = (tag,)
            bg_id = canvas.create_rectangle(x, y, x + col_w, y + row_h, outline=LINE2, fill=fill, tags=tags)
            dash_id: int | None = None
            if has_hits and not yellow:
                dash_id = canvas.create_rectangle(
                    x + 2,
                    y + 2,
                    x + col_w - 2,
                    y + row_h - 2,
                    outline=PLACE,
                    dash=(3, 2),
                    fill="",
                    tags=tags,
                )
            text_id = canvas.create_text(
                x + 6,
                y + row_h / 2,
                text=shown,
                anchor="w",
                fill=(MUTED if has_hits and not yellow else INK),
                font=fonts["small"],
                tags=tags,
            )
            cell_items[(column, row)] = (bg_id, dash_id, text_id)

        def _draw_range(r0: int, r1: int, c0: int, c1: int) -> None:
            canvas.delete("all")
            cell_items.clear()
            if r0 == 0 and c0 == 0:
                canvas.create_rectangle(
                    origin_x, origin_y, origin_x + col_w, origin_y + row_h, outline=LINE2, fill=BG_INSET
                )
            if r0 == 0:
                for i in range(c0, c1):
                    column = columns[i]
                    x = origin_x + (i + 1) * col_w
                    canvas.create_rectangle(
                        x, origin_y, x + col_w, origin_y + row_h, outline=LINE2, fill=BG_INSET
                    )
                    canvas.create_text(
                        x + col_w / 2,
                        origin_y + row_h / 2,
                        text=column_letter(column),
                        fill=INK2,
                        font=fonts["small"],
                    )
            for j in range(r0, r1):
                row = rows[j]
                y = origin_y + (j + 1) * row_h
                if c0 == 0:
                    canvas.create_rectangle(
                        origin_x, y, origin_x + col_w, y + row_h, outline=LINE2, fill=BG_INSET
                    )
                    canvas.create_text(
                        origin_x + col_w / 2,
                        y + row_h / 2,
                        text=str(row + 1),
                        fill=INK2,
                        font=fonts["small"],
                    )
                for i in range(c0, c1):
                    _draw_cell(columns[i], row, i, j)
            drawn_window[0] = (r0, r1, c0, c1)

        def _visible_bounds() -> tuple[int, int, int, int]:
            try:
                vw = int(canvas.winfo_width())
                vh = int(canvas.winfo_height())
            except tk.TclError:
                return 0, min(n_rows, 30), 0, min(n_cols, 12)
            if vw <= 1:
                vw = _SHEET_FALLBACK_VIEW_W
            if vh <= 1:
                vh = _SHEET_FALLBACK_VIEW_H
            try:
                vx0 = max(0.0, float(canvas.xview()[0]) * total_w)
                vy0 = max(0.0, float(canvas.yview()[0]) * total_h)
            except (tk.TclError, IndexError, ValueError):
                vx0 = max(0.0, float(canvas.canvasx(0)))
                vy0 = max(0.0, float(canvas.canvasy(0)))
            vr0 = max(0, int((vy0 - origin_y) // row_h) - 1)
            vr1 = min(n_rows, int((vy0 + vh - origin_y) // row_h) + 1)
            vc0 = max(0, int((vx0 - origin_x) // col_w) - 1)
            vc1 = min(n_cols, int((vx0 + vw - origin_x) // col_w) + 1)
            if vr1 <= vr0:
                vr1 = min(n_rows, vr0 + 1)
            if vc1 <= vc0:
                vc1 = min(n_cols, vc0 + 1)
            return vr0, vr1, vc0, vc1

        def render_visible(*, force: bool = False) -> None:
            if not virtual or rendering[0]:
                return
            try:
                if not canvas.winfo_exists():
                    return
            except tk.TclError:
                return
            vr0, vr1, vc0, vc1 = _visible_bounds()
            cur = drawn_window[0]
            if not force and cur is not None:
                dr0, dr1, dc0, dc1 = cur
                if vr0 >= dr0 and vr1 <= dr1 and vc0 >= dc0 and vc1 <= dc1:
                    return
            r0 = max(0, vr0 - _SHEET_OVERSCAN_ROWS)
            r1 = min(n_rows, vr1 + _SHEET_OVERSCAN_ROWS)
            c0 = max(0, vc0 - _SHEET_OVERSCAN_COLS)
            c1 = min(n_cols, vc1 + _SHEET_OVERSCAN_COLS)
            rendering[0] = True
            try:
                _draw_range(r0, r1, c0, c1)
            finally:
                rendering[0] = False

        canvas.configure(scrollregion=(0, 0, total_w, total_h))
        sx = self._saved_scroll.get("sheet_x")
        sy = self._saved_scroll.get("sheet_y")
        if sx is not None:
            canvas.xview_moveto(sx)
        if sy is not None:
            canvas.yview_moveto(sy)

        if virtual:
            def on_yscroll(first, last) -> None:
                yscroll.set(first, last)
                render_visible()

            def on_xscroll(first, last) -> None:
                xscroll.set(first, last)
                render_visible()

            yscroll.configure(command=canvas.yview)
            xscroll.configure(command=canvas.xview)
            canvas.configure(xscrollcommand=on_xscroll, yscrollcommand=on_yscroll)

            orig_yview_scroll = canvas.yview_scroll
            orig_xview_scroll = canvas.xview_scroll
            orig_yview_moveto = canvas.yview_moveto
            orig_xview_moveto = canvas.xview_moveto

            def wrapped_yview_scroll(*args, **kwargs):
                res = orig_yview_scroll(*args, **kwargs)
                render_visible()
                return res

            def wrapped_xview_scroll(*args, **kwargs):
                res = orig_xview_scroll(*args, **kwargs)
                render_visible()
                return res

            def wrapped_yview_moveto(*args, **kwargs):
                res = orig_yview_moveto(*args, **kwargs)
                render_visible()
                return res

            def wrapped_xview_moveto(*args, **kwargs):
                res = orig_xview_moveto(*args, **kwargs)
                render_visible()
                return res

            canvas.yview_scroll = wrapped_yview_scroll  # type: ignore[method-assign]
            canvas.xview_scroll = wrapped_xview_scroll  # type: ignore[method-assign]
            canvas.yview_moveto = wrapped_yview_moveto  # type: ignore[method-assign]
            canvas.xview_moveto = wrapped_xview_moveto  # type: ignore[method-assign]

            def on_sheet_configure(_event=None) -> None:
                if self._sheet_resize_job is not None:
                    try:
                        self.app.root.after_cancel(self._sheet_resize_job)
                    except tk.TclError:
                        pass
                    self._sheet_resize_job = None

                def _apply_resize() -> None:
                    self._sheet_resize_job = None
                    render_visible()

                try:
                    self._sheet_resize_job = self.app.root.after(_SHEET_RESIZE_DEBOUNCE_MS, _apply_resize)
                except tk.TclError:
                    self._sheet_resize_job = None

            def on_sheet_destroy(_event=None) -> None:
                if self._sheet_resize_job is not None:
                    try:
                        self.app.root.after_cancel(self._sheet_resize_job)
                    except tk.TclError:
                        pass
                    self._sheet_resize_job = None

            canvas.bind("<Configure>", on_sheet_configure)
            canvas.bind("<Destroy>", on_sheet_destroy, add="+")
            render_visible(force=True)
        else:
            yscroll.configure(command=canvas.yview)
            xscroll.configure(command=canvas.xview)
            canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
            _draw_range(0, n_rows, 0, n_cols)

        def on_ywheel(event) -> str:
            units = _wheel_units(getattr(event, "delta", 0))
            if units:
                canvas.yview_scroll(units, "units")
            return "break"

        def on_xwheel(event) -> str:
            units = _wheel_units(getattr(event, "delta", 0))
            if units:
                canvas.xview_scroll(units, "units")
            return "break"

        canvas.bind("<MouseWheel>", on_ywheel)
        canvas.bind("<Shift-MouseWheel>", on_xwheel)
        canvas.bind("<Button-4>", lambda _e: (canvas.yview_scroll(-1, "units"), "break")[1])
        canvas.bind("<Button-5>", lambda _e: (canvas.yview_scroll(1, "units"), "break")[1])
        canvas.bind("<Shift-Button-4>", lambda _e: (canvas.xview_scroll(-1, "units"), "break")[1])
        canvas.bind("<Shift-Button-5>", lambda _e: (canvas.xview_scroll(1, "units"), "break")[1])

        def on_motion(event) -> None:
            if self.app.written or getattr(self.app, "writing", False):
                if str(canvas.cget("cursor")) != "":
                    canvas.configure(cursor="")
                return
            cx = canvas.canvasx(event.x)
            cy = canvas.canvasy(event.y)
            over_hit = False
            for item in canvas.find_overlapping(cx, cy, cx, cy):
                tags = canvas.gettags(item)
                if "yellow" in tags or "hitcell" in tags:
                    over_hit = True
                    break
            want = "hand2" if over_hit else ""
            if str(canvas.cget("cursor")) != want:
                canvas.configure(cursor=want)

        def on_leave(_event) -> None:
            if str(canvas.cget("cursor")) != "":
                canvas.configure(cursor="")

        def _restyle_cell_in_place(col: int, row: int) -> bool:
            cell = by_pos.get((col, row))
            if cell is None:
                return False
            entry = cell_items.get((col, row))
            if entry is None:
                if virtual:
                    render_visible(force=True)
                    return True
                return False
            bg_id, dash_id, text_id = entry
            shown, yellow = self._sheet_cell_face(scan, cell, replacements, hit_map=hit_map)
            tag = f"c-{col}-{row}"
            if yellow:
                tags = (tag, "hitcell", "yellow")
                canvas.itemconfigure(bg_id, fill=HL2, tags=tags)
                if dash_id is not None:
                    canvas.delete(dash_id)
                    dash_id = None
                canvas.itemconfigure(text_id, text=shown, fill=INK, tags=tags)
            else:
                tags = (tag, "hitcell")
                canvas.itemconfigure(bg_id, fill=BG_SURFACE, tags=tags)
                if dash_id is None:
                    i = col_index[col]
                    j = row_index[row]
                    x = origin_x + (i + 1) * col_w
                    y = origin_y + (j + 1) * row_h
                    dash_id = canvas.create_rectangle(
                        x + 2,
                        y + 2,
                        x + col_w - 2,
                        y + row_h - 2,
                        outline=PLACE,
                        dash=(3, 2),
                        fill="",
                        tags=tags,
                    )
                    canvas.tag_lower(dash_id, text_id)
                else:
                    canvas.itemconfigure(dash_id, tags=tags)
                canvas.itemconfigure(text_id, text=shown, fill=MUTED, tags=tags)
            cell_items[(col, row)] = (bg_id, dash_id, text_id)
            return True

        def on_click(event) -> None:
            if self.app.written or getattr(self.app, "writing", False):
                return
            cx = canvas.canvasx(event.x)
            cy = canvas.canvasy(event.y)
            for item in canvas.find_overlapping(cx, cy, cx, cy):
                tags = canvas.gettags(item)
                if "yellow" not in tags and "hitcell" not in tags:
                    continue
                addr = next((tag for tag in tags if tag.startswith("c-")), "")
                parts = addr.split("-")
                if len(parts) != 3:
                    continue
                col, row = int(parts[1]), int(parts[2])
                if len(scan.hits) != initial_hit_count:
                    if toggle_cell(scan, sheet.index, col, row):
                        self.refresh()
                    return
                prev_state = _col_state(col)
                if not toggle_cell(scan, sheet.index, col, row):
                    return
                new_state = _col_state(col)
                try:
                    cell_ok = _restyle_cell_in_place(col, row)
                    tree_ok = self._update_sheet_col_tree(
                        sheet.index,
                        col,
                        row,
                        prev_state,
                        new_state,
                        col_hits_by_col.get(col, []),
                        fonts,
                    )
                    chrome_ok = self._update_counts_and_chrome_in_place()
                except tk.TclError:
                    self.refresh()
                    return
                if not (cell_ok and tree_ok and chrome_ok):
                    self.refresh()
                return

        canvas.bind("<Motion>", on_motion)
        canvas.bind("<Leave>", on_leave)
        canvas.bind("<Button-1>", on_click)

    def _update_sheet_col_tree(
        self,
        sheet_index: int,
        col: int,
        row: int,
        prev_state: str,
        new_state: str,
        col_hits: list,
        fonts,
    ) -> bool:
        app = self.app
        loc = self.loc_tree
        if loc is None or not self._sheet_mode or not loc.winfo_exists():
            return False
        if app.written:
            return False
        col_iid = f"col:{sheet_index}:{col}"
        if not loc.exists(col_iid):
            if app.selected_cat and not any(h.category == app.selected_cat for h in col_hits):
                return True
            return False
        vals = list(loc.item(col_iid, "values"))
        if vals:
            vals[0] = column_mark(new_state)
            loc.item(col_iid, values=tuple(vals))
        if new_state != "mixed":
            for child in loc.get_children(col_iid):
                self._loc_tips.pop(child, None)
                self._loc_auto_tip_rows.discard(child)
                loc.delete(child)
            return True

        cat_index = {c: i for i, c in enumerate(self._cat_list)}
        letter = column_letter(col)

        def _insert_cell_row(target_row: int, cell_hits: list) -> None:
            if app.selected_cat and not any(h.category == app.selected_cat for h in cell_hits):
                return
            cell_iid = f"cell:{sheet_index}:{col}:{target_row}"
            if loc.exists(cell_iid):
                return
            location = f"  {letter}{target_row + 1}"
            category = cell_hits[0].category
            text = " ".join(h.text for h in cell_hits)
            content = "▇▇▇▇" if app.hide_text and text else text
            cat_mark = marker_for(cat_index.get(category, 0)) if category else ""
            shown_loc = ellipsize(location, fonts["small"], int(loc.column("loc", "width")) - CELL_PAD)
            shown = ellipsize(content, fonts["small"], int(loc.column("text", "width")) - CELL_PAD)
            tip_lines = [location]
            if category:
                tip_lines.append(f"类别：{category}（{cat_mark}）")
            if content:
                tip_lines.append(content)
            if shown_loc != location or shown != content or category:
                self._loc_tips[cell_iid] = "\n".join(part for part in tip_lines if part)
            if shown_loc != location or shown != content:
                self._loc_auto_tip_rows.add(cell_iid)
            insert_idx = "end"
            for existing in loc.get_children(col_iid):
                parts = existing.split(":")
                if len(parts) == 4 and int(parts[3]) > target_row:
                    insert_idx = loc.index(existing)
                    break
            loc.insert(col_iid, insert_idx, iid=cell_iid, open=True, values=("", shown_loc, cat_mark, shown))

        loc.item(col_iid, open=True)
        if prev_state == "off":
            by_row: dict[int, list] = {}
            for h in col_hits:
                if isinstance(h.place, CellPlace) and not h.enabled:
                    by_row.setdefault(h.place.row, []).append(h)
            for target_row in sorted(by_row):
                _insert_cell_row(target_row, by_row[target_row])
            return True

        cell_hits = [h for h in col_hits if isinstance(h.place, CellPlace) and h.place.row == row]
        cell_iid = f"cell:{sheet_index}:{col}:{row}"
        if cell_hits and any(h.enabled for h in cell_hits):
            if loc.exists(cell_iid):
                self._loc_tips.pop(cell_iid, None)
                self._loc_auto_tip_rows.discard(cell_iid)
                loc.delete(cell_iid)
        elif cell_hits:
            _insert_cell_row(row, cell_hits)
        return True

    def _sheet_cell_face(
        self, scan: FileScan, cell, replacements: dict[str, str], *, hit_map: dict | None = None
    ) -> tuple[str, bool]:
        if cell is None:
            return "", False
        if cell.formula:
            shown = "▇▇" if self.app.hide_text else cell.text
            return shown, False
        if hit_map is not None:
            hits = [hit for hit_id in cell.hit_ids if (hit := hit_map.get(hit_id)) is not None]
        else:
            hits = [hit for hit_id in cell.hit_ids if (hit := self.app.hit_by_id(hit_id)) is not None]
        yellow = any(hit.enabled for hit in hits)
        if self.app.hide_text and (hits or cell.text):
            return "▇▇", yellow
        if self.app.preview_mode != "after" or not hits:
            return cell.text, yellow
        shown = cell.text
        for hit in sorted((hit for hit in hits if hit.enabled), key=lambda item: item.start, reverse=True):
            label = replacements.get(hit.category) or redaction_label(hit.category)
            if shown[hit.start:hit.end] == hit.text:
                shown = shown[: hit.start] + label + shown[hit.end :]
        return shown, yellow

    def _select_sheet_hit(self, loc, scan: FileScan, *, see: bool = True) -> None:
        hit = self.app.hit_by_id(self.app.current_hit)
        if hit is None:
            return
        candidates = [f"hit:{hit.hit_id}"]
        place = hit.place
        if isinstance(place, CellPlace):
            candidates.insert(0, f"cell:{place.sheet}:{place.column}:{place.row}")
        for iid in candidates:
            if loc.exists(iid):
                self._building = True
                try:
                    loc.selection_set(iid)
                finally:
                    self._building = False
                if see:
                    loc.see(iid)
                return

    def _on_sheet_row(self, scan: FileScan | None, row: str, col: str) -> None:
        if scan is None:
            return
        locked = bool(self.app.written or getattr(self.app, "writing", False))
        if row.startswith("col:"):
            if col == "#1" and not locked:
                _prefix, sheet_s, column_s = row.split(":")
                cycle_column(scan, int(sheet_s), int(column_s))
                self.refresh()
            return
        if row.startswith("cell:"):
            _prefix, sheet_s, column_s, row_s = row.split(":")
            sheet_i, column_i, row_i = int(sheet_s), int(column_s), int(row_s)
            for hit in scan.hits:
                place = hit.place
                if (
                    isinstance(place, CellPlace)
                    and place.sheet == sheet_i
                    and place.column == column_i
                    and place.row == row_i
                ):
                    self.app.current_hit = hit.hit_id
                    self.refresh()
                    return
            return
        if row.startswith("hit:"):
            hid = int(row.split(":", 1)[1])
            if col == "#1":
                if not locked:
                    self.app.toggle_hit(hid)
                    if not self.update_hit_in_place(hid):
                        self.refresh()
                return
            self.app.jump_to_hit(hid)
            self.refresh()

    def _set_mode(self, value: str) -> None:
        self.app.preview_mode = value
        self.refresh()

    def _turn(self, delta: int) -> None:
        scan = self.app.scans[self.app.selected]
        n = len(scan.pages) if scan.pages else 1
        self.app.pdf_page = clamp_page(self.app.pdf_page, delta, n)
        self.refresh()

    def _text_preview(self, parent, scan: FileScan, fonts) -> None:
        host = tk.Frame(parent, bg=BG_SURFACE)
        host.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(host, orient="vertical")
        scroll.pack(side="right", fill="y")
        text = tk.Text(
            host,
            height=6,
            wrap="word",
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            font=fonts["ui"],
            bg=BG_SURFACE,
            fg=INK,
            yscrollcommand=scroll.set,
        )
        text.pack(fill="both", expand=True)
        scroll.configure(command=text.yview)
        self._preview_text = text
        self._preview_scroll = scroll
        text.tag_configure("hit", background=HL, underline=True)
        text.tag_configure("cur", background=HL2, underline=True)
        text.tag_configure("off", foreground=PLACE, underline=True)
        text.tag_configure("redacted", background=BG_INSET, font=fonts["mono_font"])
        text.tag_configure("black", background="#000000", foreground="#000000")
        text.tag_configure("mark", font=fonts["small"])
        text.tag_configure("page", foreground=MUTED, font=fonts["mono_font"])
        text.tag_configure("title", font=fonts["title"])
        # 「去掉页眉页脚」 blocks (方案.md 2.11). Text cannot draw a dashed frame,
        # so the block is grey with strike-through and a framed label.
        text.tag_configure("hf_del", background=HF_GREY, foreground=HF_INK, overstrike=1)
        text.tag_configure("hf_label", background="#ffffff", foreground=INK, font=fonts["bold"], relief="solid", borderwidth=1)
        text.tag_configure("hf_note", background=HF_GREY, foreground=INK2, font=fonts["small"])
        text.tag_configure("hf_gap", font=fonts["small"])
        text.tag_configure("hf_bar", foreground=LINE2)
        text.tag_configure("hf_keep", foreground=INK2, font=fonts["small"], relief="solid", borderwidth=1)
        # 待确认: light orange, no strike-through (dashed frame cannot be drawn in Text).
        text.tag_configure("hf_pend", background=WARN_BG)
        text.tag_lower("hf_pend")
        text.tag_configure("hf_pend_label", background="#ffffff", foreground=WARN, font=fonts["small"], relief="solid", borderwidth=1)
        self._hit_ranges = {}
        cats = {cat: i for i, cat in enumerate(self.app.category_order())}
        replacements = self.app.ruleset.replacements()
        self._short_plan = ShortPlan([rule.name for rule in self.app.ruleset.rules])
        self._text_scan = scan
        self._text_replacements = replacements
        self._text_cats = cats

        def insert_run(block: str, block_hits: list, title: bool = False):
            pos = 0
            ordered = sorted(
                block_hits,
                key=lambda item: item[0] if isinstance(item, tuple) else item.start,
            )
            for item in ordered:
                if isinstance(item, tuple):
                    h_start, h_end, hit = item
                else:
                    h_start, h_end, hit = item.start, item.end, item
                if h_start > pos:
                    text.insert("end", block[pos:h_start], ("title",) if title else ())
                display, tags = self._hit_display(scan, hit, replacements)
                start_index = text.index("end-1c")
                text.insert("end", display, tags)
                end_index = text.index("end-1c")
                tag_name = f"h{hit.hit_id}"
                text.tag_add(tag_name, start_index, end_index)
                self._hit_ranges[tag_name] = hit.hit_id
                if hit.enabled and self.app.preview_mode == "orig":
                    text.insert("end", marker_for(cats.get(hit.category, 0)), ("mark", f"m{hit.hit_id}"))
                pos = h_end
            if pos < len(block):
                text.insert("end", block[pos:], ("title",) if title else ())
            text.insert("end", "\n")

        after = self.app.preview_mode == "after"
        hide = self.app.hide_text
        state = {"block": None}

        def hf_line(role: str, line: str, line_hits: list, title: bool = False, source: str = "") -> None:
            """One line of a header/footer. ``state`` keeps the open block.

            Three looks (方案.md 2.11): 将删除 grey + strike-through, above any
            hit highlight; 待确认 light orange, hits shown and counted; kept, a
            grey bar and a label.
            """
            source = source or (hf.SOURCE_WORD if scan.kind == KIND_WORD else hf.SOURCE_TAG)
            style = hf_text.block_style(scan, source) if self.app.remove_hf else hf_text.STYLE_KEEP
            key = (role, source, style)
            if style == hf_text.STYLE_DELETE:
                if state["block"] != key:
                    close_block()
                    state["block"] = key
                    if not after:
                        text.insert("end", hf_text.block_label(role, scan, source), ("hf_label",))
                        text.insert("end", "\n", ("hf_del",))
                if after:
                    text.insert("end", "\n", ("hf_gap",))
                    return
                shown = ("▇" * min(len(line.strip()), 12)) if hide else line
                text.insert("end", shown + "\n", ("hf_del",))
                return
            if style == hf_text.STYLE_PENDING:
                if state["block"] != key:
                    close_block()
                    state["block"] = key
                    text.insert("end", hf_text.block_label(role, scan, source), ("hf_pend_label",))
                    text.insert("end", "\n", ("hf_pend",))
                start = text.index("end-1c")
                insert_run(line, line_hits, title=title)
                text.tag_add("hf_pend", start, "end-1c")
                return
            close_block()
            text.insert("end", "▏", ("hf_bar",))
            if self.app.remove_hf:
                text.insert("end", hf_text.block_label(role, scan, source), ("hf_keep",))
                text.insert("end", " ")
            insert_run(line, line_hits, title=title)

        def close_block() -> None:
            block = state["block"]
            state["block"] = None
            if block is None:
                return
            role, _source, style = block
            if style == hf_text.STYLE_PENDING:
                text.insert("end", "\n", ("hf_gap",))
                return
            if after:
                return
            if role == hf.ROLE_SIGNATURE:
                text.insert("end", hf_text.SIGN_NOTE + "\n", ("hf_note",))
            if role == hf.ROLE_HEADER and scan.kind == KIND_WORD and scan.hf_watermark:
                mark = "▇▇" if hide else (scan.hf_watermark_text or "")
                text.insert("end", f"水印「{mark}」在页眉里，一起删除\n", ("hf_note",))

        page_starts: list[str] = []
        remaining_start = 0
        hits_by_page: dict[int, list] = {}
        if scan.kind == KIND_WORD:
            by_unit: dict[str, list] = {}
            for hit in scan.hits:
                by_unit.setdefault(hit.unit, []).append(hit)
            roles = scan.hf_units or {}
            # Word headers go on top of the preview, footers at the bottom.
            heads = [i for i in range(len(scan.paragraphs)) if roles.get(f"p:{i}") == hf.ROLE_HEADER]
            foots = [i for i in range(len(scan.paragraphs)) if roles.get(f"p:{i}") == hf.ROLE_FOOTER]
            body_ids = [i for i in range(len(scan.paragraphs)) if f"p:{i}" not in roles]
            for i in heads:
                hf_line(hf.ROLE_HEADER, scan.paragraphs[i], by_unit.get(f"p:{i}", []))
            close_block()
            for i in body_ids:
                insert_run(scan.paragraphs[i], by_unit.get(f"p:{i}", []), title=(i == 0))
            for i in foots:
                hf_line(hf.ROLE_FOOTER, scan.paragraphs[i], by_unit.get(f"p:{i}", []))
            close_block()
        else:
            for hit in scan.hits:
                if hit.unit.startswith("page:"):
                    hits_by_page.setdefault(hit.page, []).append(hit)

            def insert_pdf_page(pi: int) -> None:
                page = scan.pages[pi]
                page_starts.append(text.index("end-1c"))
                text.insert("end", f"—— 第 {pi + 1} 页 ——\n", ("page",))
                page_hits = hits_by_page.get(pi)
                by_line: dict[int, list[tuple[int, int, object]]] = {}
                if page_hits and page:
                    line_offsets = [0]
                    total_len = 0
                    for line in page:
                        total_len += len(line) + 1
                        line_offsets.append(total_len)
                    for hit in page_hits:
                        if 0 <= hit.start < total_len:
                            li = bisect_right(line_offsets, hit.start) - 1
                            off = line_offsets[li]
                            by_line.setdefault(li, []).append((hit.start - off, hit.end - off, hit))
                hf_lines = scan.hf_lines or {}
                hf_sources = scan.hf_line_sources or {}
                for li, line in enumerate(page):
                    line_hits = by_line.get(li, [])
                    role = hf_lines.get((pi, li))
                    if role:
                        source = hf_sources.get((pi, li), "")
                        hf_line(role, line, line_hits, source=source)
                    else:
                        close_block()
                        insert_run(line, line_hits)
                close_block()

            total_pages = len(scan.pages)
            if total_pages > PDF_PROGRESSIVE_THRESHOLD:
                cur_page = clamp_page(self.app.pdf_page, 0, total_pages)
                target_page = cur_page
                cur_hit_obj = self.app.hit_by_id(self.app.current_hit)
                if cur_hit_obj is not None and cur_hit_obj.unit.startswith("page:"):
                    target_page = max(target_page, clamp_page(cur_hit_obj.page, 0, total_pages))
                initial_end = min(total_pages, max(PDF_PROGRESSIVE_INITIAL, target_page + 2))
            else:
                initial_end = total_pages
            for pi in range(initial_end):
                insert_pdf_page(pi)
            remaining_start = initial_end

        def on_click(event):
            index = text.index(f"@{event.x},{event.y}")
            for tag in text.tag_names(index):
                if tag.startswith("h") and tag[1:].isdigit():
                    hid = int(tag[1:])
                    if not self.update_current_hit_in_place(hid):
                        self.app.current_hit = hid
                        self.refresh()
                    return

        text.bind("<Button-1>", on_click)
        text.configure(state="disabled")
        saved_text_y = self._saved_scroll.get("preview_text")
        if saved_text_y is not None:
            self._preview_text_revealed = True
            text.yview_moveto(saved_text_y)
            text.after_idle(lambda t=text, y=saved_text_y: t.winfo_exists() and t.yview_moveto(y))
        elif page_starts:
            self._reveal_open_page(text, page_starts)
        else:
            self._preview_text_revealed = True
            if self.app.current_hit is not None:
                tag = f"h{self.app.current_hit}"
                try:
                    text.see(f"{tag}.first")
                except tk.TclError:
                    pass

        if scan.kind != KIND_WORD and remaining_start < len(scan.pages):
            next_idx = {"pi": remaining_start}

            def append_chunk() -> None:
                self._text_chunk_job = None
                if not text.winfo_exists() or self._preview_text is not text:
                    return
                start_pi = next_idx["pi"]
                end_pi = min(len(scan.pages), start_pi + PDF_PROGRESSIVE_CHUNK)
                if start_pi >= end_pi:
                    return
                _strip_pad_lines(text)
                prev_state = str(text.cget("state"))
                text.configure(state="normal")
                try:
                    for pi in range(start_pi, end_pi):
                        insert_pdf_page(pi)
                finally:
                    text.configure(state=prev_state)
                next_idx["pi"] = end_pi
                if end_pi < len(scan.pages):
                    try:
                        self._text_chunk_job = self.app.root.after_idle(append_chunk)
                    except tk.TclError:
                        self._text_chunk_job = None
                elif saved_text_y is not None and saved_text_y > 0.0:
                    try:
                        text.yview_moveto(saved_text_y)
                    except tk.TclError:
                        pass

            def on_text_destroy(_event=None) -> None:
                if self._text_chunk_job is not None:
                    try:
                        self.app.root.after_cancel(self._text_chunk_job)
                    except tk.TclError:
                        pass
                    self._text_chunk_job = None

            text.bind("<Destroy>", on_text_destroy, add="+")
            try:
                self._text_chunk_job = self.app.root.after_idle(append_chunk)
            except tk.TclError:
                self._text_chunk_job = None

    def _reveal_open_page(self, text: tk.Text, page_starts: list[str]) -> None:
        """Scroll so the open page's 「—— 第 N 页 ——」 is the first visible line.

        Page 1 returns to the top. The first configure is often the short
        requested height, so align again when the pane grows.
        """
        index = clamp_page(self.app.pdf_page, 0, len(page_starts))
        marker = page_starts[index]
        state = {"height": 0, "busy": False}

        def show(_event=None) -> None:
            if state["busy"] or not text.winfo_exists():
                return
            height = text.winfo_height()
            if height < 80 or height == state["height"]:
                return
            state["busy"] = True
            state["height"] = height
            try:
                scroll_page_marker(text, marker, to_top=(index == 0))
                self._preview_text_revealed = True
            except tk.TclError:
                state["height"] = 0
            finally:
                state["busy"] = False

        text.bind("<Configure>", show, add="+")
        text.after_idle(show)

    def _hit_display(self, scan, hit, replacements):
        hide = self.app.hide_text
        cur = self.app.current_hit == hit.hit_id
        if not hit.enabled:
            shown = "▇" * min(len(hit.text), 8) if hide else hit.text
            return shown, ("off",)
        if self.app.preview_mode == "after":
            if scan.kind == KIND_IMAGE:
                return "█" * max(3, min(len(hit.text), 8)), ("black", "cur" if cur else "")
            label = replacements.get(hit.category) or redaction_label(hit.category)
            if scan.kind == KIND_PDF and hit.rects:
                plan = getattr(self, "_short_plan", None) or ShortPlan(
                    [rule.name for rule in self.app.ruleset.rules]
                )
                code, _title = plan.resolve(hit.category)
                anchor = placeholder_rect(hit.rects, label, code, getattr(hit, "text", "") or "")
                if anchor is None:
                    return "", ("redacted", "cur" if cur else "")
                _kind, shown = placeholder_choice(anchor, label, code)
                if not shown:
                    return "", ("redacted", "cur" if cur else "")
                return shown.replace(" ", "\u00a0"), ("redacted", "cur" if cur else "")
            return label.replace(" ", "\u00a0"), ("redacted", "cur" if cur else "")
        shown = "▇" * min(len(hit.text), 8) if hide else hit.text
        return shown, ("cur" if cur else "hit",)


    def _pdf_cache_key(self, scan: FileScan, page: int) -> tuple:
        path_str = str(scan.path)
        try:
            st = os.stat(scan.path)
            sig: object = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        return (path_str, sig, page)

    def _cache_pdf_entry(self, key: tuple, image, geom: _PdfPageGeom) -> None:
        self._pdf_page_cache[key] = (image, geom)
        self._pdf_page_cache.move_to_end(key)
        while len(self._pdf_page_cache) > PDF_PAGE_CACHE_MAX:
            self._pdf_page_cache.popitem(last=False)

    def _load_pdf_page(self, scan: FileScan, page: int):
        key = self._pdf_cache_key(scan, page)
        cached = self._pdf_page_cache.get(key)
        if cached is not None:
            self._pdf_page_cache.move_to_end(key)
            return key, cached[0], cached[1]
        try:
            import fitz

            doc = fitz.open(scan.path)
            try:
                if not (0 <= page < doc.page_count):
                    return key, None, None
                pdf_page = doc[page]
                pix = render_page_pixmap(pdf_page, dpi=PREVIEW_DPI)
                mode = "RGBA" if pix.alpha else "RGB"
                image = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                geom = _PdfPageGeom(
                    rect=fitz.Rect(pdf_page.rect),
                    derotation_matrix=fitz.Matrix(pdf_page.derotation_matrix),
                    page_count=doc.page_count,
                )
            finally:
                doc.close()
        except Exception:
            return key, None, None
        self._cache_pdf_entry(key, image, geom)
        return key, image, geom

    def _ensure_prefetch_poll(self) -> None:
        if self._prefetch_poll_job is not None or not self._prefetch_alive:
            return
        try:
            self._prefetch_poll_job = self.app.root.after(20, self._poll_prefetch_queue)
        except tk.TclError:
            self._prefetch_poll_job = None

    def _poll_prefetch_queue(self) -> None:
        self._prefetch_poll_job = None
        try:
            if getattr(self.app, "_closing", False) or not self._prefetch_alive or not self.frame.winfo_exists():
                return
        except tk.TclError:
            return
        while True:
            try:
                nkey, image, geom = self._prefetch_queue.get_nowait()
            except queue.Empty:
                break
            if nkey not in self._pdf_page_cache:
                self._cache_pdf_entry(nkey, image, geom)
        with self._prefetch_lock:
            still_busy = bool(self._prefetch_inflight)
        if still_busy or not self._prefetch_queue.empty():
            self._ensure_prefetch_poll()

    def _schedule_prefetch(self, scan: FileScan, page: int, page_count: int) -> None:
        if page_count <= 1:
            return
        targets = [
            (neighbor, self._pdf_cache_key(scan, neighbor))
            for neighbor in (page - 1, page + 1)
            if 0 <= neighbor < page_count and self._pdf_cache_key(scan, neighbor) not in self._pdf_page_cache
        ]
        if not targets:
            return

        if getattr(self.app, "shoot", False):
            def prefetch_sync() -> None:
                self._prefetch_job = None
                pending = [
                    (neighbor, nkey)
                    for neighbor, nkey in targets
                    if nkey not in self._pdf_page_cache
                ]
                if not pending:
                    return
                try:
                    import fitz

                    doc = fitz.open(scan.path)
                    try:
                        for neighbor, nkey in pending:
                            if not (0 <= neighbor < doc.page_count) or nkey in self._pdf_page_cache:
                                continue
                            pdf_page = doc[neighbor]
                            pix = render_page_pixmap(pdf_page, dpi=PREVIEW_DPI)
                            mode = "RGBA" if pix.alpha else "RGB"
                            image = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                            geom = _PdfPageGeom(
                                rect=fitz.Rect(pdf_page.rect),
                                derotation_matrix=fitz.Matrix(pdf_page.derotation_matrix),
                                page_count=doc.page_count,
                            )
                            self._cache_pdf_entry(nkey, image, geom)
                    finally:
                        doc.close()
                except Exception:
                    return

            try:
                self._prefetch_job = self.app.root.after_idle(prefetch_sync)
            except tk.TclError:
                self._prefetch_job = None
            return

        with self._prefetch_lock:
            queued = [(n, k) for n, k in targets if k not in self._prefetch_inflight]
            if not queued:
                if self._prefetch_inflight or not self._prefetch_queue.empty():
                    self._ensure_prefetch_poll()
                return
            for _n, k in queued:
                self._prefetch_inflight.add(k)
        scan_path = scan.path
        out_q = self._prefetch_queue
        self._ensure_prefetch_poll()

        def bg_worker() -> None:
            try:
                with _PREFETCH_LOCK:
                    if getattr(self.app, "_closing", False) or not self._prefetch_alive:
                        return
                    import fitz

                    doc = fitz.open(scan_path)
                    try:
                        for neighbor, nkey in queued:
                            if getattr(self.app, "_closing", False) or not self._prefetch_alive:
                                return
                            if not (0 <= neighbor < doc.page_count):
                                continue
                            pdf_page = doc[neighbor]
                            pix = render_page_pixmap(pdf_page, dpi=PREVIEW_DPI)
                            mode = "RGBA" if pix.alpha else "RGB"
                            image = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                            geom = _PdfPageGeom(
                                rect=fitz.Rect(pdf_page.rect),
                                derotation_matrix=fitz.Matrix(pdf_page.derotation_matrix),
                                page_count=doc.page_count,
                            )
                            out_q.put((nkey, image, geom))
                    finally:
                        doc.close()
            except Exception:
                return
            finally:
                with self._prefetch_lock:
                    for _n, k in queued:
                        self._prefetch_inflight.discard(k)

        threading.Thread(target=bg_worker, daemon=True).start()

    def _image_canvas(self, parent, scan: FileScan) -> None:
        cache_key = ("image", str(scan.path), id(scan.image), 0)
        self._bind_page_canvas(
            parent,
            scan,
            image=scan.image,
            page=0,
            unit="image",
            cache_key=cache_key,
            page_geom=None,
        )

    def _page_canvas(self, parent, scan: FileScan) -> None:
        page = self.app.pdf_page
        cache_key, image, page_geom = self._load_pdf_page(scan, page)
        if image is None:
            tk.Label(
                parent,
                text="这一页没法打开图版预览。请点上方「切回文字预览」查看文字。",
                bg=BG_SURFACE,
                fg=INK2,
            ).pack(anchor="w", padx=12, pady=12)
            return
        self._bind_page_canvas(
            parent,
            scan,
            image=image,
            page=page,
            unit=f"pdfpage:{page}",
            cache_key=cache_key,
            page_geom=page_geom,
        )
        page_count = page_geom.page_count if page_geom is not None else len(scan.pages)
        self._schedule_prefetch(scan, page, page_count)

    def _confirm_clear_manual(self, scan: FileScan) -> None:
        from doc_redactor.ruleset import MANUAL_NAME

        page = self.app.pdf_page if scan.kind == KIND_PDF else 0
        n = sum(1 for hit in scan.hits if hit.category == MANUAL_NAME and hit.page == page)
        if n == 0 or self.app.written or getattr(self.app, "writing", False):
            return
        result = confirm_dialog(
            self.app.root,
            "清空本页手框",
            f"要清空这一页上的 {n} 个手动遮盖框吗？自动命中的框不会动。",
            [("取消", "cancel", False), ("清空", "ok", True)],
        )
        if result == "ok":
            self.app.clear_page_manual(scan, page)

    def _bind_page_canvas(
        self,
        parent,
        scan: FileScan,
        *,
        image,
        page: int,
        unit: str,
        cache_key: tuple | None = None,
        page_geom: _PdfPageGeom | None = None,
    ) -> None:
        frame = tk.Frame(parent, bg=BG_PAGE)
        frame.pack(fill="both", expand=True)
        canvas = tk.Canvas(frame, bg=BG_PAGE, highlightthickness=0, cursor="plus" if self.app.draw_mode else "arrow")
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        xscroll.pack(side="bottom", fill="x")
        canvas.pack(fill="both", expand=True)
        self._canvas_widget = canvas
        if image is None:
            return
        placed = {"scale": 1.0, "x0": 8, "y0": 8, "photo_key": None, "drawn": False, "scroll_restored": False}
        drag = {"x0": None, "y0": None, "item": None}

        def factor(pane_w: int, pane_h: int) -> float:
            w, h = image.size
            chosen = ZOOM_FACTORS.get(self.app.zoom_mode)
            if chosen is None:
                max_w = max(40, pane_w - 16)
                max_h = max(40, pane_h - 16)
                return min(max_w / w, max_h / h, 1.0)
            return chosen

        def redraw_overlay() -> None:
            if not canvas.winfo_exists() or not placed["drawn"]:
                return
            canvas.delete("overlay")
            scale = placed["scale"]
            x0 = placed["x0"]
            y0 = placed["y0"]
            cats = {cat: i for i, cat in enumerate(self.app.category_order())}
            for hit in scan.hits:
                if hit.unit and hit.unit != unit:
                    continue
                if scan.kind == KIND_PDF and hit.page not in (-1, page) and not hit.unit.startswith("pdfpage:"):
                    if hit.page != page:
                        continue
                for box in hit.boxes:
                    self._paint_hit_box(canvas, hit, box, scale, x0, y0, cats=cats)

        self._canvas_redraw_overlay = redraw_overlay

        def draw(_event=None) -> None:
            if not canvas.winfo_exists():
                return
            pane_w = canvas.winfo_width()
            pane_h = canvas.winfo_height()
            if pane_w < 30 or pane_h < 30:
                return
            scale = factor(pane_w, pane_h)
            hide = bool(self.app.hide_text)
            photo_key = (cache_key, round(scale, 3), hide)
            x0, y0 = 8, 8
            placed["scale"] = scale
            placed["x0"] = x0
            placed["y0"] = y0
            if placed["photo_key"] != photo_key or not canvas.find_withtag("bg"):
                cached_photo = self._scaled_photo_cache.get(photo_key)
                if cached_photo is not None:
                    self._scaled_photo_cache.move_to_end(photo_key)
                    photo, show_w, show_h = cached_photo
                else:
                    w, h = image.size
                    show = image.resize((max(1, int(w * scale)), max(1, int(h * scale))))
                    if hide:
                        show = show.point(lambda p: 230)
                    photo = ImageTk.PhotoImage(show)
                    show_w, show_h = show.width, show.height
                    self._scaled_photo_cache[photo_key] = (photo, show_w, show_h)
                    self._scaled_photo_cache.move_to_end(photo_key)
                    while len(self._scaled_photo_cache) > SCALED_PHOTO_CACHE_MAX:
                        self._scaled_photo_cache.popitem(last=False)
                self._photo = photo
                placed["photo_key"] = photo_key
                canvas.delete("bg")
                canvas.create_image(x0, y0, anchor="nw", image=photo, tags=("bg",))
                canvas.tag_lower("bg")
                canvas.configure(scrollregion=(0, 0, show_w + 16, show_h + 16))
            placed["drawn"] = True
            redraw_overlay()
            if not placed["scroll_restored"]:
                placed["scroll_restored"] = True
                cx = self._saved_scroll.get("canvas_x")
                cy = self._saved_scroll.get("canvas_y")
                if cx is not None:
                    canvas.xview_moveto(cx)
                if cy is not None:
                    canvas.yview_moveto(cy)

        def run_debounced_draw() -> None:
            self._canvas_resize_job = None
            if canvas.winfo_exists():
                draw()

        def on_configure(_event=None) -> None:
            if self._canvas_resize_job is not None:
                try:
                    self.app.root.after_cancel(self._canvas_resize_job)
                except tk.TclError:
                    pass
                self._canvas_resize_job = None
            if not canvas.winfo_exists():
                return
            if not placed["drawn"]:
                self._canvas_resize_job = self.app.root.after_idle(run_debounced_draw)
            else:
                self._canvas_resize_job = self.app.root.after(CANVAS_RESIZE_DEBOUNCE_MS, run_debounced_draw)

        def on_destroy(_event=None) -> None:
            if self._canvas_resize_job is not None:
                try:
                    self.app.root.after_cancel(self._canvas_resize_job)
                except tk.TclError:
                    pass
                self._canvas_resize_job = None

        def event_xy(event):
            return canvas.canvasx(event.x), canvas.canvasy(event.y)

        def cancel_drag(_event=None) -> None:
            if drag["item"] is not None:
                try:
                    if canvas.winfo_exists():
                        canvas.delete(drag["item"])
                except tk.TclError:
                    pass
                drag["item"] = None
            drag["x0"] = None
            drag["y0"] = None

        def on_press(event):
            x, y = event_xy(event)
            if self.app.draw_mode and not self.app.written and not getattr(self.app, "writing", False):
                cancel_drag()
                drag["x0"], drag["y0"] = x, y
                drag["item"] = canvas.create_rectangle(
                    x, y, x, y, outline=HL2, width=2, dash=(4, 3), tags=("drag",)
                )
                return
            self._maybe_pick_box(event, scan, placed["scale"], placed["x0"], placed["y0"], canvas=canvas, unit=unit)

        def on_move(event):
            if drag["item"] is None:
                return
            x, y = event_xy(event)
            canvas.coords(drag["item"], drag["x0"], drag["y0"], x, y)

        def on_release(event):
            if drag["item"] is None:
                return
            x, y = event_xy(event)
            x0, y0 = drag["x0"], drag["y0"]
            canvas.delete(drag["item"])
            drag["item"] = None
            drag["x0"] = None
            drag["y0"] = None
            scale = placed["scale"] or 1.0
            left = (min(x0, x) - placed["x0"]) / scale
            top = (min(y0, y) - placed["y0"]) / scale
            width = abs(x - x0) / scale
            height = abs(y - y0) / scale
            if width < MIN_MANUAL_BOX or height < MIN_MANUAL_BOX:
                return
            box = (left, top, width, height)
            rects = []
            if scan.kind == KIND_PDF:
                try:
                    if page_geom is not None:
                        rects = [pixmap_box_to_pdf_rect(page_geom, box, PREVIEW_DPI)]
                    else:
                        import fitz

                        doc = fitz.open(scan.path)
                        try:
                            rects = [pixmap_box_to_pdf_rect(doc[page], box, PREVIEW_DPI)]
                        finally:
                            doc.close()
                except Exception:
                    rects = []
            self.app.add_manual_hit(scan, page=page, boxes=[box], rects=rects, unit=unit)

        canvas.bind("<Configure>", on_configure)
        canvas.bind("<Destroy>", on_destroy, add="+")
        canvas.bind("<FocusOut>", cancel_drag, add="+")
        canvas.bind("<Escape>", cancel_drag, add="+")
        canvas.bind("<Unmap>", cancel_drag, add="+")
        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_move)
        canvas.bind("<ButtonRelease-1>", on_release)
        self._canvas_resize_job = self.app.root.after_idle(run_debounced_draw)

    def _paint_hit_box(self, canvas, hit, box, scale, x0, y0, *, cats: dict[str, int] | None = None) -> None:
        left, top, width, height = box
        x1, y1 = x0 + left * scale, y0 + top * scale
        x2, y2 = x1 + width * scale, y1 + height * scale
        fill = ""
        if hit.enabled and (self.app.preview_mode == "after" or self.app.hide_text):
            fill = "#ffffff"
        selected = self.app.current_hit == hit.hit_id
        if not hit.enabled:
            outline, width_px, dash = PLACE, 2, None
        elif selected:
            outline, width_px, dash = HL2, 3, None
        elif hit.category == MANUAL_NAME:
            outline, width_px, dash = INK, 2, (4, 3)
        else:
            outline, width_px, dash = INK, 2, None
        kwargs = {"outline": outline, "width": width_px, "fill": fill, "tags": ("overlay",)}
        if dash:
            kwargs["dash"] = dash
        canvas.create_rectangle(x1, y1, x2, y2, **kwargs)
        if hit.enabled:
            if cats is None:
                cats = {cat: i for i, cat in enumerate(self.app.category_order())}
            label = "手" if hit.category == MANUAL_NAME else marker_for(cats.get(hit.category, 0))
            if y1 < 18:
                canvas.create_text(x2 - 2, max(2, y1 + 2), text=label, anchor="ne", fill=INK, tags=("overlay",))
            else:
                canvas.create_text(x2 - 2, y1 - 2, text=label, anchor="se", fill=INK, tags=("overlay",))

    def _maybe_pick_box(self, event, scan, scale, x0, y0, canvas=None, unit: str | None = None) -> None:
        eff_scale = scale or 1.0
        if canvas is not None:
            px = (canvas.canvasx(event.x) - x0) / eff_scale
            py = (canvas.canvasy(event.y) - y0) / eff_scale
        else:
            px = (event.x - x0) / eff_scale
            py = (event.y - y0) / eff_scale
        tol = HIT_PICK_TOLERANCE_PX / eff_scale
        matches: list = []
        seen_ids: set[int] = set()
        for hit in reversed(scan.hits):
            if unit and hit.unit and hit.unit != unit:
                continue
            if hit.hit_id in seen_ids:
                continue
            for left, top, width, height in hit.boxes:
                if (left - tol) <= px <= (left + width + tol) and (top - tol) <= py <= (top + height + tol):
                    matches.append(hit)
                    seen_ids.add(hit.hit_id)
                    break
        if not matches:
            return
        chosen = matches[0]
        cur_id = self.app.current_hit
        if len(matches) > 1 and cur_id is not None:
            for idx, hit in enumerate(matches):
                if hit.hit_id == cur_id:
                    chosen = matches[(idx + 1) % len(matches)]
                    break
        if not self.update_current_hit_in_place(chosen.hit_id):
            self.app.current_hit = chosen.hit_id
            self.refresh()

    def _confirm_bar(self, head, scan, bar, fonts) -> None:
        """「⚠ 待确认，不删」 / 「✓ 已确认删除」 strip: status and its button on one
        row, the explanation under them across the whole column.

        Side by side, the button and the status left the text about three
        characters wide at 960×640; it grew tall enough to push the radios,
        the pager and the preview out of the column (#28 r2 M3).
        """
        warn = bar["tone"] == hf_text.TONE_WARN
        bg = WARN_BG if warn else "#e8f5ed"
        fg = WARN if warn else "#008035"
        strip = tk.Frame(head, bg=bg)
        strip.pack(fill="x", padx=0, pady=(1, 0))
        top = tk.Frame(strip, bg=bg)
        top.pack(fill="x")
        can_confirm = bool(bar["enabled"]) and not bool(getattr(self.app, "writing", False))
        ttk.Button(
            top,
            text=bar["button"],
            command=lambda: self.app.toggle_file_hf_confirm(scan),
            state="normal" if can_confirm else "disabled",
        ).pack(side="right", padx=8, pady=(3, 0))
        tk.Label(top, text=bar["status"], bg=bg, fg=fg, font=fonts["small"]).pack(side="left", padx=8, pady=(3, 0))
        label = _wrap_label(strip, bar["text"], bg=bg, fg=INK, font=fonts["small"])
        label.pack(fill="x", padx=8, pady=(0, 3))
        label.hf_bar = bar

    def _right_pane(self, parent, scans, fonts) -> None:
        self._right_pane_frame = parent
        writing = bool(getattr(self.app, "writing", False))
        if self.app.selected == "all":
            current = None
            hits = [h for s in scans if s.status != "fail" for h in s.visible_hits]
        else:
            current = scans[self.app.selected]
            # Hits inside a block to be deleted are not listed or counted.
            hits = list(current.visible_hits) if current.status != "fail" else []
        if self.app.selected_cat:
            hits = [h for h in hits if h.category == self.app.selected_cat]
        cats = self.app.category_order()
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text="按类别汇总" + ("（全部文件）" if current is None else ""), bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        # The table sits in its own box so a scrollbar can join it when the
        # pane is too short for every row (see _fit_right_pane).
        cat_box = tk.Frame(parent, bg=BG_SURFACE)
        tree = ttk.Treeview(cat_box, columns=("cat", "n"), show="headings", height=min(6, len(cats) + 1))
        self._cat_tree = tree
        self._cat_list = list(cats)
        tree.heading("cat", text="类别")
        tree.heading("n", text="个数")
        tree.column("cat", width=140, stretch=True)
        tree.column("n", width=50, anchor="e", stretch=False)
        source = current.enabled_hits if current is not None else [h for s in scans for h in s.enabled_hits]
        if current is not None and current.status == "fail":
            source = []
        # After a write, hits of a file that was not written are counted apart
        # so 合计 matches 已替换.
        unwritten = []
        if self.app.written:
            pool = [current] if current is not None else scans
            blocked = [s for s in pool if s.status != "fail" and not self._counts_toward_write(s)]
            unwritten = [h for s in blocked for h in s.enabled_hits]
            blocked_ids = {id(h) for h in unwritten}
            source = [h for h in source if id(h) not in blocked_ids]
        cat_row_ids: list[str] = []
        selected_cat_item = None
        for i, cat in enumerate(cats):
            n = sum(1 for h in source if h.category == cat)
            item = tree.insert("", "end", values=(f"{marker_for(i)} {cat}", n))
            cat_row_ids.append(item)
            if self.app.selected_cat == cat:
                selected_cat_item = item
        if selected_cat_item is not None:
            self._building = True
            try:
                tree.selection_set(selected_cat_item)
            finally:
                self._building = False
        self._cat_row_ids = cat_row_ids
        total = len(source)
        self._cat_total_id = tree.insert("", "end", values=("合计", total))
        if unwritten:
            tree.insert("", "end", values=(MSG_UNWRITTEN, len(unwritten)))
            tree.configure(height=min(7, len(cats) + 2))
        cat_scroll = ttk.Scrollbar(cat_box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=cat_scroll.set)
        tree.pack(side="left", fill="x", expand=True)
        cat_box.pack(fill="x")
        # 「去掉页眉页脚」 lines under 合计. They take part in sharing the pane
        # height (see _fit_right_pane): folded to one line, then hidden, when
        # the window is short. The same numbers stay in the top summary.
        hf_rows = []
        for label_text, value, tone in hf_text.summary_rows(current, self.app.remove_hf, self.app.written, scans):
            row = tk.Frame(parent, bg=BG_SURFACE)
            row.pack(fill="x")
            fg = _tone_fg(tone)
            name = tk.Label(row, text=label_text, bg=BG_SURFACE, fg=WARN if tone == hf_text.TONE_WARN else INK, font=fonts["small"])
            name.pack(side="left", anchor="n", padx=(10, 6), pady=3)
            values = tk.Frame(row, bg=BG_SURFACE)
            values.pack(side="right", padx=(0, 4), pady=3)
            extra = []
            for i, line in enumerate(value.split("\n")):
                label = tk.Label(values, text=line, bg=BG_SURFACE, fg=fg if i == 0 else INK2, font=fonts["small"])
                label.pack(anchor="e")
                if i:
                    extra.append(label)
            hf_rows.append(_HfRow(row, name, values, tuple(extra)))

        def on_cat(_e=None):
            if getattr(self, "_building", False):
                return
            sel = tree.selection()
            if not sel:
                return
            idx = tree.index(sel[0])
            nxt = None if idx >= len(cats) else cats[idx]
            if self.app.selected_cat == nxt:
                return
            self.app.selected_cat = nxt
            self.refresh()

        tree.bind("<<TreeviewSelect>>", on_cat)

        loc_head = tk.Frame(parent, bg=BG_INSET)
        loc_head.pack(fill="x")
        # Same count as the top summary: checked hits in files that are (or
        # will be) written. Hits of other files are named apart.
        pool = [current] if current is not None else scans
        header = location_header(
            pool,
            written=self.app.written,
            write_errors=self.app.write_errors,
            category=self.app.selected_cat,
        )
        loc_head_lab = tk.Label(loc_head, text=header, bg=BG_INSET, fg=INK2, font=fonts["small"])
        loc_head_lab.pack(side="left", padx=10, pady=5)
        self._loc_head_label = loc_head_lab
        if self.app.selected_cat:
            ttk.Button(loc_head, text="看全部类别", command=lambda: self._clear_cat()).pack(side="right", padx=6)
        off = unchecked_count(scans)
        if off > 0 and not self.app.written:
            restore = tk.Frame(parent, bg="#fdf1e5")
            restore.pack(fill="x")
            restore_btn = ttk.Button(
                restore,
                text=MSG_RESTORE.format(n=off),
                command=self.app.restore_all_hits,
                state=("disabled" if writing else "normal"),
            )
            restore_btn.pack(anchor="w", padx=8, pady=4)
            self._restore_banner = restore
            self._restore_btn = restore_btn

        loc_box = tk.Frame(parent, bg=BG_SURFACE)
        self._loc_box = loc_box
        loc_scroll = ttk.Scrollbar(loc_box, orient="vertical")
        loc = ttk.Treeview(loc_box, columns=("on", "loc", "cat", "text"), show="headings", selectmode="browse")
        loc_scroll.configure(command=loc.yview)
        self.loc_tree = loc
        loc.heading("on", text="" if self.app.written else "替换")
        loc.heading("loc", text="位置")
        loc.heading("cat", text="类")
        loc.heading("text", text="内容")
        # Room for "第 501 页 · 第 1 行" (125px) and "PRJ-2026-017-S02" (124px).
        loc.column("on", width=32, minwidth=32, stretch=False, anchor="center")
        loc.column("loc", width=128, minwidth=126, stretch=False)
        loc.column("cat", width=28, minwidth=28, stretch=False)
        text_w = 104 if self.app.narrow else 126
        text_minw = 100 if self.app.narrow else 124
        loc.column("text", width=text_w, minwidth=text_minw, stretch=True)
        cat_index = {c: i for i, c in enumerate(cats)}
        unwritten_ids: set[int] = set()
        if self.app.written:
            for scan in scans:
                if scan.status != "fail" and not self._counts_toward_write(scan):
                    unwritten_ids.update(h.hit_id for h in scan.hits)
            if any(h.hit_id in unwritten_ids and h.enabled for h in hits):
                width = fonts["small"].measure(MSG_UNWRITTEN) + 12
                # Take the room from the content column so the pane keeps its
                # width and the middle column does not shrink.
                spare = max(0, width - 32)
                loc.column("on", width=width, minwidth=width)
                loc.column("text", width=max(60, text_w - spare), minwidth=max(60, text_minw - spare))
        self._loc_unwritten_ids = unwritten_ids
        tips: dict[str, str] = {}
        auto_tip_rows: set[str] = set()
        self._loc_tips = tips
        self._loc_auto_tip_rows = auto_tip_rows
        sheet_mode = (
            current is not None
            and current.kind == KIND_SHEET
            and current.status != "fail"
            and bool(current.sheets)
        )
        self._sheet_mode = sheet_mode
        saved_loc_y = self._saved_scroll.get("loc_tree")
        row_count = 0
        if sheet_mode:
            tab = self.app.sheet_tab
            if tab < 0 or tab >= len(current.sheets):
                tab = 0
                self.app.sheet_tab = 0
            sheet_index = current.sheets[tab].index
            unwritten_file = any(hit.hit_id in unwritten_ids for hit in current.hits)
            s_rows = sheet_rows(current, sheet_index, self.app.selected_cat)
            row_count = len(s_rows)
            for row in s_rows:
                mark = row.mark
                if self.app.written and mark == "☑":
                    mark = MSG_UNWRITTEN if unwritten_file else "✓"
                content = "▇▇▇▇" if self.app.hide_text and row.text else row.text
                cat_mark = marker_for(cat_index.get(row.category, 0)) if row.category else ""
                shown_loc = ellipsize(row.location, fonts["small"], int(loc.column("loc", "width")) - CELL_PAD)
                shown = ellipsize(content, fonts["small"], int(loc.column("text", "width")) - CELL_PAD)
                tip_lines = [row.location]
                if row.category:
                    tip_lines.append(f"类别：{row.category}（{cat_mark}）")
                if content:
                    tip_lines.append(content)
                if shown_loc != row.location or shown != content or row.category:
                    tips[row.iid] = "\n".join(part for part in tip_lines if part)
                if shown_loc != row.location or shown != content:
                    auto_tip_rows.add(row.iid)
                loc.insert(row.parent, "end", iid=row.iid, open=True, values=(mark, shown_loc, cat_mark, shown))
            self._select_sheet_hit(loc, current, see=(saved_loc_y is None))
        else:
            row_count = len(hits)
            for hit in hits:
                if self.app.written and hit.enabled and hit.hit_id in unwritten_ids:
                    mark = MSG_UNWRITTEN
                else:
                    mark = "✓" if self.app.written and hit.enabled else ("☑" if hit.enabled else "☐")
                content = "▇▇▇▇" if self.app.hide_text else hit.text
                is_approx = bool(getattr(hit, "approx", False))
                if is_approx:
                    # OCR read a look-alike; show what it read so the user can judge.
                    # Screen only: nothing here is written to disk.
                    content = f"近似：读成 {content}" if not self.app.hide_text else f"近似 {content}"
                # #54 M1: a cell that does not fit ends in 「…」; the whole text is in
                # a hover/selection tip. Screen only: never written anywhere.
                marker = marker_for(cat_index.get(hit.category, 0))
                shown_loc = ellipsize(hit.location, fonts["small"], int(loc.column("loc", "width")) - CELL_PAD)
                shown = ellipsize(content, fonts["small"], int(loc.column("text", "width")) - CELL_PAD)
                tip_lines = [hit.location, f"类别：{hit.category}（{marker}）", content]
                if is_approx:
                    tip_lines.append("图片文字识别近似命中，请对照原文核对")
                tips[str(hit.hit_id)] = "\n".join(part for part in tip_lines if part)
                if shown_loc != hit.location or shown != content or is_approx:
                    auto_tip_rows.add(str(hit.hit_id))
                loc.insert(
                    "",
                    "end",
                    iid=str(hit.hit_id),
                    values=(mark, shown_loc, marker, shown),
                )
            if self.app.current_hit is not None and loc.exists(str(self.app.current_hit)):
                self._building = True
                try:
                    loc.selection_set(str(self.app.current_hit))
                finally:
                    self._building = False
                if saved_loc_y is None:
                    loc.see(str(self.app.current_hit))
        if self.app.selected_cat and row_count == 0:
            empty_filter = tk.Frame(loc_box, bg=BG_INSET)
            empty_filter.pack(side="top", fill="x", padx=6, pady=6)
            _wrap_label(
                empty_filter,
                f"「{self.app.selected_cat}」在当前范围没有命中。",
                bg=BG_INSET,
                fg=INK2,
                font=fonts["small"],
            ).pack(fill="x", padx=8, pady=(6, 4))
            ttk.Button(
                empty_filter,
                text="看全部类别",
                command=self._clear_cat,
                width=0,
            ).pack(anchor="w", padx=8, pady=(0, 6))
        loc_scroll.pack(side="right", fill="y")
        loc.pack(side="left", fill="both", expand=True)
        loc_box.pack(fill="both", expand=True)
        self._fit_right_pane(parent, cat_box, tree, cat_scroll, loc_box, hf_rows)
        if saved_loc_y is not None:
            loc.yview_moveto(saved_loc_y)
            loc.after_idle(lambda t=loc, y=saved_loc_y: t.winfo_exists() and t.yview_moveto(y))

        def on_loc_click(event):
            row = loc.identify_row(event.y)
            col = loc.identify_column(event.x)
            if not row:
                return
            if not row.isdigit():
                self._on_sheet_row(current, row, col)
                return
            hid = int(row)
            if col == "#1":
                if self.app.written or getattr(self.app, "writing", False):
                    return
                self.app.toggle_hit(hid)
                if not self.update_hit_in_place(hid):
                    self.refresh()
                return
            prev_state = (self.app.selected, self.app.pdf_page, self.app.sheet_tab)
            self.app.jump_to_hit(hid)
            next_state = (self.app.selected, self.app.pdf_page, self.app.sheet_tab)
            if prev_state == next_state and self.update_current_hit_in_place(hid):
                if self._preview_text is not None and self._preview_text.winfo_exists():
                    try:
                        self._preview_text.see(f"h{hid}.first")
                    except tk.TclError:
                        pass
                return
            self.refresh()

        loc.bind("<Button-1>", on_loc_click)

        def on_loc_motion(event):
            row = loc.identify_row(event.y)
            if row in tips:
                if self._tip_hide_job is not None:
                    try:
                        self.app.root.after_cancel(self._tip_hide_job)
                    except tk.TclError:
                        pass
                    self._tip_hide_job = None
                if getattr(self.app, "_loc_tip_row", None) == row:
                    if self._tip_show_job is not None:
                        try:
                            self.app.root.after_cancel(self._tip_show_job)
                        except tk.TclError:
                            pass
                        self._tip_show_job = None
                    return
                if getattr(self.app, "shoot", False):
                    self._show_loc_tip(loc, row, tips[row])
                else:
                    if self._tip_show_job is not None:
                        try:
                            self.app.root.after_cancel(self._tip_show_job)
                        except tk.TclError:
                            pass
                        self._tip_show_job = None
                    self._tip_show_job = self.app.root.after(
                        HOVER_INTENT_MS,
                        lambda l=loc, r=row, t=tips[row]: self._run_scheduled_tip(l, r, t),
                    )
            else:
                if self._tip_show_job is not None:
                    try:
                        self.app.root.after_cancel(self._tip_show_job)
                    except tk.TclError:
                        pass
                    self._tip_show_job = None
                if getattr(self.app, "shoot", False):
                    self._hide_loc_tip()
                else:
                    self._schedule_hide_loc_tip()

        loc.bind("<Motion>", on_loc_motion)

        def on_loc_leave(_event):
            if self._tip_show_job is not None:
                try:
                    self.app.root.after_cancel(self._tip_show_job)
                except tk.TclError:
                    pass
                self._tip_show_job = None
            # s3: moving onto the tip itself keeps it; the tip closes on its own <Leave>.
            tip = getattr(self.app, "_loc_tip", None)
            if tip is not None and tip.winfo_exists():
                px, py = loc.winfo_pointerxy()
                if loc.winfo_containing(px, py) in (tip, *tip.winfo_children()):
                    return
            if getattr(self.app, "shoot", False):
                self._hide_loc_tip()
            else:
                self._schedule_hide_loc_tip()

        loc.bind("<Leave>", on_loc_leave)
        scrolled = {"top": None}

        def on_yscroll(first, last):
            loc_scroll.set(first, last)
            # s2: any scroll (scrollbar drag, keys, yview_*) closes the tip immediately.
            if scrolled["top"] is not None and first != scrolled["top"]:
                self._hide_loc_tip()
            scrolled["top"] = first

        loc.configure(yscrollcommand=on_yscroll)
        # Leaving the page or scrolling must not leave a tip floating (self-review).
        for seq in ("<Unmap>", "<Destroy>", "<MouseWheel>", "<Button-4>", "<Button-5>"):
            loc.bind(seq, lambda _e: self._hide_loc_tip(), add="+")
        tip_row = str(self.app.current_hit) if self.app.current_hit is not None else None
        if tip_row in auto_tip_rows and tip_row in tips:
            loc.after_idle(lambda: loc.winfo_exists() and self._show_loc_tip(loc, tip_row, tips[tip_row]))
        else:
            self._hide_loc_tip()

    def _run_scheduled_tip(self, loc, row: str, text: str) -> None:
        self._tip_show_job = None
        if loc.winfo_exists() and self.loc_tree is loc:
            self._show_loc_tip(loc, row, text)

    def _schedule_hide_loc_tip(self) -> None:
        if self._tip_hide_job is not None:
            try:
                self.app.root.after_cancel(self._tip_hide_job)
            except tk.TclError:
                pass
            self._tip_hide_job = None
        try:
            self._tip_hide_job = self.app.root.after(HOVER_HIDE_MS, self._run_scheduled_hide)
        except tk.TclError:
            self._tip_hide_job = None

    def _run_scheduled_hide(self) -> None:
        self._tip_hide_job = None
        tip = getattr(self.app, "_loc_tip", None)
        if tip is not None:
            try:
                if tip.winfo_exists() and tip.winfo_ismapped():
                    px, py = tip.winfo_pointerxy()
                    if tip.winfo_containing(px, py) in (tip, *tip.winfo_children()):
                        return
            except tk.TclError:
                pass
        self._hide_loc_tip()

    def _ensure_loc_tip(self, root) -> tuple[tk.Toplevel, tk.Label]:
        tip = getattr(self.app, "_loc_tip", None)
        label = self._loc_tip_label
        if tip is not None and label is not None:
            try:
                if tip.winfo_exists() and label.winfo_exists():
                    return tip, label
            except tk.TclError:
                pass
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass
        tip = tk.Toplevel(root)
        tip.withdraw()
        tip.overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        label = tk.Label(
            tip,
            text="",
            bg="#1f2124",
            fg="#ffffff",
            font=self.app.fonts["small"],
            justify="left",
            padx=8,
            pady=4,
            wraplength=400,
        )
        label.pack()

        def on_tip_enter(_event):
            if self._tip_hide_job is not None:
                try:
                    self.app.root.after_cancel(self._tip_hide_job)
                except tk.TclError:
                    pass
                self._tip_hide_job = None

        def on_tip_leave(_event):
            # Leave also fires on the label and when the tip is mapped; close only
            # when the pointer really is outside both the tip and the table.
            if not tip.winfo_exists():
                return
            px, py = tip.winfo_pointerxy()
            under = tip.winfo_containing(px, py)
            cur_loc = self.loc_tree
            if under is None or (under is not cur_loc and under not in (tip, *tip.winfo_children())):
                if getattr(self.app, "shoot", False):
                    self._hide_loc_tip()
                else:
                    self._schedule_hide_loc_tip()

        tip.bind("<Enter>", on_tip_enter)
        label.bind("<Enter>", on_tip_enter)
        tip.bind("<Leave>", on_tip_leave)
        self.app._loc_tip = tip
        self._loc_tip_label = label
        return tip, label

    def _show_loc_tip(self, loc, row: str, text: str) -> None:
        """Full location and content of one hit row, under that row. Screen only."""
        self._cancel_tip_jobs()
        if not loc.winfo_exists():
            return
        root = loc.winfo_toplevel()
        tip, label = self._ensure_loc_tip(root)
        tip.withdraw()  # reposition cleanly before showing so it never flashes at old coords
        label.configure(text=text)
        if not getattr(root, "_loc_tip_focus_bound", False):
            # s1: the app losing focus closes the tip so it never covers another program.
            # A real switch to another program arrives on the focused child (bindtags
            # reach the toplevel); only a move inside the app leaves focus_get() set.
            def on_focus_out(event):
                if event.widget is root or root.focus_get() is None:
                    self._hide_loc_tip()

            root.bind("<FocusOut>", on_focus_out, add="+")
            root._loc_tip_focus_bound = True
        self.app._loc_tip_row = row

        def place(tries: int = 0) -> None:
            self._tip_place_job = None
            if getattr(self.app, "_loc_tip_row", None) != row:
                return
            if not (tip.winfo_exists() and loc.winfo_exists()):
                return
            loc.update_idletasks()
            box = loc.bbox(row)
            if (not box or not loc.winfo_ismapped()) and tries < 20:
                # Right after a refresh the table is not laid out yet.
                self._tip_place_job = self.app.root.after(25, lambda: place(tries + 1))
                return
            box = box or (0, 0, 0, 0)
            pane = max(200, loc.winfo_width() or 360)
            try:
                label.configure(wraplength=min(pane, root.winfo_width() - 40))
            except tk.TclError:
                pass
            tip.update_idletasks()
            # s5: keep the tip inside the window's right edge.
            right = root.winfo_rootx() + root.winfo_width() - 4
            x = max(root.winfo_rootx(), min(loc.winfo_rootx() + 8, right - tip.winfo_reqwidth()))
            # Overlap the row's bottom edge: no gap, so the pointer goes from the
            # row straight onto the tip (s3). Flip above the row near the screen bottom.
            y = loc.winfo_rooty() + box[1] + box[3] - 2
            if y + tip.winfo_reqheight() > tip.winfo_screenheight():
                y = max(0, loc.winfo_rooty() + box[1] + 2 - tip.winfo_reqheight())
            tip.geometry(f"+{x}+{y}")
            tip.deiconify()

        place()

    def _hide_loc_tip(self, *, destroy: bool = False) -> None:
        self._cancel_tip_jobs()
        tip = getattr(self.app, "_loc_tip", None)
        label = self._loc_tip_label
        if tip is not None:
            try:
                if tip.winfo_exists():
                    if destroy:
                        tip.destroy()
                    else:
                        if label is not None and label.winfo_exists():
                            label.configure(text="")
                        tip.withdraw()
            except tk.TclError:
                pass
        if destroy:
            self.app._loc_tip = None
            self._loc_tip_label = None
        self.app._loc_tip_row = None

    def _fit_right_pane(self, parent, cat_box, tree, cat_scroll, loc, hf_rows=()) -> None:
        """Share the pane height so the location list keeps LOC_MIN_ROWS full rows.

        The category table gives up rows first (down to CAT_MIN_ROWS) and
        then scrolls; no row is dropped. If that is not enough, the
        header/footer lines fold to their first line, then hide (their
        numbers are also in the top summary). Tall windows keep every row.
        """
        wanted = int(tree.cget("height"))
        total_rows = len(tree.get_children())
        state = {"busy": False, "hf": HF_FULL, "cat_scroll_shown": False, "last_avail": None}
        hf_frames = {r.frame for r in hf_rows}

        def fit(_event=None) -> None:
            if state["busy"] or not (parent.winfo_exists() and tree.winfo_exists()):
                return
            if not self.frame.winfo_manager():
                return
            avail = parent.winfo_height()
            if avail < 50 or avail == state["last_avail"]:
                return
            state["last_avail"] = avail
            state["busy"] = True
            try:
                row_h = _tree_row_height(tree)
                shown = int(tree.cget("height"))
                # Heading plus borders: what a table needs beyond its rows.
                overhead = max(0, tree.winfo_reqheight() - shown * row_h)
                others = sum(
                    child.winfo_reqheight()
                    for child in parent.pack_slaves()
                    if child not in (cat_box, loc) and child not in hf_frames
                )
                if "heights" not in state:
                    state["heights"] = [hf_row_heights(r) for r in hf_rows]
                heights = state["heights"]
                level = hf_level(
                    avail - others,
                    heights,
                    row_h=row_h,
                    overhead=overhead,
                    wanted=wanted,
                )
                if level != state["hf"]:
                    for r in hf_rows:
                        _show_hf_row(r, level)
                    state["hf"] = level
                hf_h = sum(h[level] for h in heights)
                rows = category_rows_that_fit(
                    avail - others - hf_h, row_h=row_h, overhead=overhead, wanted=wanted
                )
                if rows != shown:
                    tree.configure(height=rows)
                need_scroll = rows < total_rows
                if need_scroll != state["cat_scroll_shown"]:
                    state["cat_scroll_shown"] = need_scroll
                    if need_scroll:
                        cat_scroll.pack(side="right", fill="y", before=tree)
                    else:
                        cat_scroll.pack_forget()
                if need_scroll:
                    sel = tree.selection()
                    if sel:
                        tree.see(sel[0])
            except tk.TclError:
                pass
            finally:
                state["busy"] = False

        self._right_fit_cb = fit
        parent.bind("<Configure>", lambda _e: parent.after_idle(fit), add="+")
        parent.after_idle(fit)

    def _counts_toward_write(self, scan) -> bool:
        return counts_toward_write(scan, written=self.app.written, write_errors=self.app.write_errors)

    def _clear_cat(self) -> None:
        self.app.selected_cat = None
        self.refresh()

    def update_write_progress(self) -> bool:
        if not getattr(self.app, "writing", False):
            return False
        bar = self._write_progress_bar
        label = self._write_status_label
        if bar is None or label is None:
            return False
        try:
            if not (bar.winfo_exists() and label.winfo_exists()):
                return False
            done, total, cur_name = getattr(self.app, "write_progress", (0, 0, ""))
            max_val = max(1, int(total or 0))
            bar.configure(maximum=max_val, value=min(int(done or 0), max_val))
            label.configure(text=_write_progress_text(done, total, cur_name))
            return True
        except tk.TclError:
            return False

    def update_current_hit_in_place(self, hit_id: int | None) -> bool:
        app = self.app
        app.current_hit = hit_id
        updated = False
        try:
            # 1. Update text preview highlight tag without resetting scroll.
            if self._preview_text is not None and self._preview_text.winfo_exists():
                text = self._preview_text
                prev_ranges = text.tag_ranges("cur")
                for idx in range(0, len(prev_ranges), 2):
                    s_idx, e_idx = prev_ranges[idx], prev_ranges[idx + 1]
                    text.tag_remove("cur", s_idx, e_idx)
                    tags_here = set(text.tag_names(s_idx))
                    if "off" not in tags_here and "redacted" not in tags_here and "black" not in tags_here:
                        text.tag_add("hit", s_idx, e_idx)
                if hit_id is not None:
                    hranges = text.tag_ranges(f"h{hit_id}")
                    for idx in range(0, len(hranges), 2):
                        s_idx, e_idx = hranges[idx], hranges[idx + 1]
                        tags_here = set(text.tag_names(s_idx))
                        if "off" not in tags_here:
                            text.tag_remove("hit", s_idx, e_idx)
                            text.tag_add("cur", s_idx, e_idx)
                updated = True
            # 2. Update canvas vector overlay in place without touching background photo.
            elif self._canvas_widget is not None and self._canvas_widget.winfo_exists() and self._canvas_redraw_overlay is not None:
                self._canvas_redraw_overlay()
                updated = True

            # 3. Update manual-delete button state if present on canvas toolbar.
            if self._del_manual_btn is not None and self._del_manual_btn.winfo_exists():
                locked = bool(app.written or getattr(app, "writing", False))
                cur_hit = app.hit_by_id(hit_id)
                can_del = not locked and cur_hit is not None and cur_hit.category == MANUAL_NAME
                self._del_manual_btn.state(["!disabled"] if can_del else ["disabled"])

            # 4. Update footer locator hint.
            if self._locate_hint_label is not None and self._locate_hint_label.winfo_exists():
                cur = app.hit_by_id(hit_id)
                if cur is not None:
                    hint = f"当前：{cur.location} · {app.marker(cur.category)} {cur.category}"
                else:
                    hint = LOCATE_HINT
                self._locate_hint_label.configure(text=hint)
                updated = True

            # 5. Update loc_tree selection without resetting scroll.
            if self.loc_tree is not None and self.loc_tree.winfo_exists() and not self._sheet_mode:
                self._building = True
                try:
                    if hit_id is not None and self.loc_tree.exists(str(hit_id)):
                        self.loc_tree.selection_set(str(hit_id))
                    elif hit_id is None:
                        cur_sel = self.loc_tree.selection()
                        if cur_sel:
                            self.loc_tree.selection_remove(*cur_sel)
                finally:
                    self._building = False
                updated = True
        except tk.TclError:
            return False
        return updated

    def _update_counts_and_chrome_in_place(self) -> bool:
        app = self.app
        scans = app.scans
        if (
            self.loc_tree is None
            or self._file_tree is None
            or self._cat_tree is None
            or self._summary_enabled_label is None
            or self._summary_inner is None
            or self._loc_head_label is None
            or self._write_btn is None
        ):
            return False
        if not (
            self.loc_tree.winfo_exists()
            and self._file_tree.winfo_exists()
            and self._cat_tree.winfo_exists()
            and self._summary_enabled_label.winfo_exists()
            and self._summary_inner.winfo_exists()
            and self._loc_head_label.winfo_exists()
            and self._write_btn.winfo_exists()
        ):
            return False
        if [_hf_only_write(s, app) for s in scans] != self._hf_only_flags:
            return False

        loc_y = float(self.loc_tree.yview()[0])
        enabled = writable_hit_total(scans, written=app.written, write_errors=app.write_errors)
        cancelled_n = sum(len(s.visible_hits) - s.enabled_count() for s in scans if s.status != "fail")
        self._summary_enabled_label.configure(text=str(enabled))
        if cancelled_n > 0:
            text_c = f"    （你取消了 {cancelled_n} 处）"
            if self._summary_cancelled_label is None or not self._summary_cancelled_label.winfo_exists():
                if self._summary_after_cancelled is None or not self._summary_after_cancelled.winfo_exists():
                    return False
                lab = tk.Label(
                    self._summary_inner,
                    text=text_c,
                    bg=BG_SURFACE,
                    fg="#c04700",
                    font=app.fonts["small"],
                )
                lab.pack(side="left", before=self._summary_after_cancelled)
                self._summary_cancelled_label = lab
            else:
                self._summary_cancelled_label.configure(text=text_c)
        elif self._summary_cancelled_label is not None:
            if self._summary_cancelled_label.winfo_exists():
                self._summary_cancelled_label.destroy()
            self._summary_cancelled_label = None

        if len(self._file_tree_ids) == len(scans) + 1:
            all_id = self._file_tree_ids[0]
            if self._file_tree.exists(all_id):
                vals = list(self._file_tree.item(all_id, "values"))
                if len(vals) >= 2:
                    vals[1] = enabled
                    self._file_tree.item(all_id, values=tuple(vals))
            for idx, scan in enumerate(scans):
                row_id = self._file_tree_ids[idx + 1]
                if self._file_tree.exists(row_id):
                    if counts_toward_write(scan, written=app.written, write_errors=app.write_errors):
                        count = scan.enabled_count()
                    else:
                        count = "—"
                    vals = list(self._file_tree.item(row_id, "values"))
                    if len(vals) >= 2:
                        vals[1] = count
                        self._file_tree.item(row_id, values=tuple(vals))

        current = None if app.selected == "all" else scans[app.selected]
        source = current.enabled_hits if current is not None else [h for s in scans for h in s.enabled_hits]
        if current is not None and current.status == "fail":
            source = []
        if app.written:
            pool_w = [current] if current is not None else scans
            blocked = [s for s in pool_w if s.status != "fail" and not self._counts_toward_write(s)]
            blocked_ids = {id(h) for s in blocked for h in s.enabled_hits}
            source = [h for h in source if id(h) not in blocked_ids]
        cat_counts = Counter(h.category for h in source)
        for i, cat in enumerate(self._cat_list):
            if i < len(self._cat_row_ids) and self._cat_tree.exists(self._cat_row_ids[i]):
                self._cat_tree.item(self._cat_row_ids[i], values=(f"{marker_for(i)} {cat}", cat_counts.get(cat, 0)))
        if self._cat_total_id is not None and self._cat_tree.exists(self._cat_total_id):
            self._cat_tree.item(self._cat_total_id, values=("合计", len(source)))

        pool = [current] if current is not None else scans
        header = location_header(
            pool,
            written=app.written,
            write_errors=app.write_errors,
            category=app.selected_cat,
        )
        self._loc_head_label.configure(text=header)
        off = unchecked_count(scans)
        want_restore = off > 0 and not app.written
        writing = bool(getattr(app, "writing", False))
        banner_toggled = False
        if want_restore:
            if self._restore_banner is None or not self._restore_banner.winfo_exists():
                if self._right_pane_frame is None or not self._right_pane_frame.winfo_exists():
                    return False
                anchor_box = self._loc_box if (self._loc_box is not None and self._loc_box.winfo_exists()) else self.loc_tree
                restore = tk.Frame(self._right_pane_frame, bg="#fdf1e5")
                restore.pack(fill="x", before=anchor_box)
                btn = ttk.Button(
                    restore,
                    text=MSG_RESTORE.format(n=off),
                    command=app.restore_all_hits,
                    state=("disabled" if writing else "normal"),
                )
                btn.pack(anchor="w", padx=8, pady=4)
                self._restore_banner = restore
                self._restore_btn = btn
                banner_toggled = True
            elif self._restore_btn is not None and self._restore_btn.winfo_exists():
                self._restore_btn.configure(text=MSG_RESTORE.format(n=off))
        elif self._restore_banner is not None:
            if self._restore_banner.winfo_exists():
                self._restore_banner.destroy()
            self._restore_banner = None
            self._restore_btn = None
            banner_toggled = True
        if banner_toggled:
            if (
                self._right_fit_cb is not None
                and self._right_pane_frame is not None
                and self._right_pane_frame.winfo_exists()
            ):
                self._right_pane_frame.after_idle(self._right_fit_cb)
            self.loc_tree.yview_moveto(loc_y)
            self.loc_tree.after_idle(lambda t=self.loc_tree, y=loc_y: t.winfo_exists() and t.yview_moveto(y))

        n_files = app.written_file_count()
        has_partial = any(_is_partial_pdf(s) for s in scans)
        all_fail = bool(scans) and all(s.status == "fail" for s in scans)
        can_write = (
            (not writing)
            and write_allowed(has_fresh_scans=bool(scans))
            and (enabled > 0 or n_files > 0)
            and not all_fail
        )
        self._write_btn.configure(
            text=(
                f"写出 {n_files} 个文件（含部分脱敏）"
                if has_partial
                else f"写出 {n_files} 个脱敏文件（替换 {enabled} 处）"
            ),
            state=("normal" if can_write else "disabled"),
        )
        if self._export_btn is not None and self._export_btn.winfo_exists():
            self._export_btn.configure(state=("normal" if can_write else "disabled"))
        return True

    def update_hit_in_place(self, hit_id: int) -> bool:
        app = self.app
        scans = app.scans
        if self._sheet_mode:
            return False
        if (
            self.loc_tree is None
            or self._file_tree is None
            or self._cat_tree is None
            or self._summary_enabled_label is None
            or self._summary_inner is None
            or self._loc_head_label is None
            or self._write_btn is None
        ):
            return False
        try:
            if not (
                self.loc_tree.winfo_exists()
                and self._file_tree.winfo_exists()
                and self._cat_tree.winfo_exists()
                and self._summary_enabled_label.winfo_exists()
                and self._summary_inner.winfo_exists()
                and self._loc_head_label.winfo_exists()
                and self._write_btn.winfo_exists()
            ):
                return False
        except tk.TclError:
            return False

        # If any file's hf-only status flipped, rebuild so top summary & file status text stay exact.
        if [_hf_only_write(s, app) for s in scans] != self._hf_only_flags:
            return False

        hit = app.hit_by_id(hit_id)
        if hit is None:
            return False

        try:
            # 1. Update loc_tree checkbox glyph(s).
            affected_hits = [hit]
            if isinstance(hit.place, CellPlace):
                place = hit.place
                for s in scans:
                    for candidate in s.hits:
                        if candidate is not hit and candidate.place == place:
                            affected_hits.append(candidate)
            for item_hit in affected_hits:
                iid = str(item_hit.hit_id)
                if self.loc_tree.exists(iid):
                    if app.written and item_hit.enabled and item_hit.hit_id in self._loc_unwritten_ids:
                        mark = MSG_UNWRITTEN
                    else:
                        mark = "✓" if app.written and item_hit.enabled else ("☑" if item_hit.enabled else "☐")
                    vals = list(self.loc_tree.item(iid, "values"))
                    if vals:
                        vals[0] = mark
                        self.loc_tree.item(iid, values=tuple(vals))

            # 2-6. Shared summary / file-tree / category-tree / header / restore / footer update.
            if not self._update_counts_and_chrome_in_place():
                return False

            # 7. Update preview pane (all-files matrix / text preview / page canvas overlay).
            if app.selected == "all" and self._matrix_labels:
                ncols = len(self._matrix_ok_scans) + 2
                for r_idx, cat in enumerate(self._matrix_cats):
                    total_cat = 0
                    for f_idx, scan in enumerate(self._matrix_ok_scans):
                        c_val = sum(1 for h in scan.enabled_hits if h.category == cat)
                        if self._matrix_counted[f_idx]:
                            total_cat += c_val
                        lab = self._matrix_labels.get((r_idx + 1, f_idx + 1))
                        if lab is not None and lab.winfo_exists():
                            lab.configure(text=str(c_val))
                    tot_lab = self._matrix_labels.get((r_idx + 1, ncols - 1))
                    if tot_lab is not None and tot_lab.winfo_exists():
                        tot_lab.configure(text=str(total_cat))
                grand = 0
                sum_row = len(self._matrix_cats) + 1
                for f_idx, scan in enumerate(self._matrix_ok_scans):
                    c_val = scan.enabled_count()
                    lab = self._matrix_labels.get((sum_row, f_idx + 1))
                    if self._matrix_counted[f_idx]:
                        grand += c_val
                        if lab is not None and lab.winfo_exists():
                            lab.configure(text=str(c_val))
                    elif lab is not None and lab.winfo_exists():
                        lab.configure(text="—")
                grand_lab = self._matrix_labels.get((sum_row, ncols - 1))
                if grand_lab is not None and grand_lab.winfo_exists():
                    grand_lab.configure(text=str(grand))
            elif self._preview_text is not None and self._preview_text.winfo_exists() and self._text_scan is not None:
                text = self._preview_text
                tag_name = f"h{hit_id}"
                ranges = text.tag_ranges(tag_name)
                if ranges:
                    y_before = float(text.yview()[0])
                    prev_state = str(text.cget("state"))
                    text.configure(state="normal")
                    try:
                        mtag = f"m{hit_id}"
                        mranges = text.tag_ranges(mtag)
                        for idx in range(len(mranges) - 2, -1, -2):
                            text.delete(mranges[idx], mranges[idx + 1])
                        display, tags = self._hit_display(
                            self._text_scan, hit, self._text_replacements or app.ruleset.replacements()
                        )
                        clean_tags = tuple(t for t in tags if t) + (tag_name,)
                        # Update each occurrence (normally 1) without altering scroll.
                        ranges = text.tag_ranges(tag_name)
                        for idx in range(len(ranges) - 2, -1, -2):
                            s_idx, e_idx = str(ranges[idx]), str(ranges[idx + 1])
                            if text.get(s_idx, e_idx) != display:
                                text.delete(s_idx, e_idx)
                                text.insert(s_idx, display, clean_tags)
                                new_end = text.index(f"{s_idx}+{len(display)}c")
                            else:
                                for old_t in ("hit", "cur", "off", "redacted", "black"):
                                    text.tag_remove(old_t, s_idx, e_idx)
                                for new_t in clean_tags:
                                    text.tag_add(new_t, s_idx, e_idx)
                                new_end = e_idx
                            if hit.enabled and app.preview_mode == "orig":
                                marker_str = marker_for((self._text_cats or {}).get(hit.category, 0))
                                text.insert(new_end, marker_str, ("mark", mtag))
                    finally:
                        text.configure(state=prev_state)
                    text.yview_moveto(y_before)
            elif self._canvas_widget is not None and self._canvas_widget.winfo_exists() and self._canvas_redraw_overlay is not None:
                self._canvas_redraw_overlay()
            return True
        except tk.TclError:
            return False

    def _foot(self, scans, fonts, all_fail, nohit_all) -> None:
        left, buttons = action_footer(self.frame)
        app = self.app
        writing = bool(getattr(app, "writing", False))
        enabled = writable_hit_total(scans, written=app.written, write_errors=app.write_errors)
        n_files = app.written_file_count()
        failures = app.write_failure_rows()
        n_failed = failed_file_count(scans, app.write_errors)
        path = app.output_label()
        has_partial = any(_is_partial_pdf(s) for s in scans)
        if has_partial and not writing:
            _wrap_label(
                left,
                _partial_batch_notice(scans, app) if app.written else f"⚠ {MSG_PARTIAL_IMAGES}。未检查的图片保留原样。",
                bg=BG_SURFACE, fg=WARN, font=fonts["small"],
            ).pack(side="top", fill="x", pady=(0, 4))
        if any(scan.kind == KIND_PDF for scan in scans) and not writing:
            _wrap_label(
                left, MSG_PDF_WIDTH,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
            ).pack(side="bottom", fill="x")
        if writing:
            done, total, cur_name = getattr(app, "write_progress", (0, 0, ""))
            max_val = max(1, int(total or 0))
            status_lab = tk.Label(
                left,
                text=_write_progress_text(done, total, cur_name),
                bg=BG_SURFACE,
                fg=INK,
                font=fonts["small"],
                anchor="w",
            )
            status_lab.pack(fill="x")
            pbar = ttk.Progressbar(
                left,
                mode="determinate",
                maximum=max_val,
                value=min(int(done or 0), max_val),
            )
            pbar.pack(fill="x", pady=(2, 2))
            self._write_progress_bar = pbar
            self._write_status_label = status_lab
        elif app.written and n_failed:
            tk.Label(
                left,
                text=f"✕ {MSG_PARTIAL_BOTTOM.format(n=n_files, m=n_failed)}  {MSG_PARTIAL_KEEP}",
                bg=BG_SURFACE,
                fg="#cb2f39",
                font=fonts["small"],
                anchor="w",
            ).pack(fill="x")
        elif app.written and not has_partial:
            tk.Label(
                left,
                text=f"✓ 已写出 {n_files} 个脱敏文件，共替换 {enabled} 处",
                bg=BG_SURFACE,
                fg="#008035",
                font=fonts["small"],
                anchor="w",
            ).pack(fill="x")
        elif not app.written:
            # Wrap to the room the buttons leave: a fixed 480px ran under them
            # at 960px and cut the last character (#28 r2 m5).
            _wrap_label(left, _output_hint(scans, app), bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(fill="x")
        tk.Label(left, text=path, bg=BG_SURFACE, fg=INK2, font=fonts["mono_font"], anchor="w").pack(fill="x")
        if writing:
            ttk.Button(
                buttons,
                text="取消写出",
                command=lambda: app.cancel_write(),
            ).pack(side="right", fill="y")
            if app.written and failures:
                if any(not is_final_failure(reason) for _name, reason in failures):
                    ttk.Button(buttons, text="重试失败的", state="disabled").pack(side="right", padx=(0, 8))
            else:
                write_btn = ttk.Button(
                    buttons,
                    text=(
                        f"写出 {n_files} 个文件（含部分脱敏）"
                        if has_partial
                        else f"写出 {n_files} 个脱敏文件（替换 {enabled} 处）"
                    ),
                    style="Primary.TButton",
                    state="disabled",
                )
                write_btn.pack(side="right", padx=(0, 8), fill="y")
                self._write_btn = write_btn
                export_btn = ttk.Button(buttons, text="导出命中清单", state="disabled")
                export_btn.pack(side="right", padx=(0, 8))
                self._export_btn = export_btn
            ttk.Button(buttons, text="返回修改", state="disabled").pack(side="right", padx=(0, 8))
            return
        if app.written and failures:
            ttk.Button(buttons, text="打开输出文件夹", style="Primary.TButton", command=app.open_output).pack(side="right", fill="y")
            if any(not is_final_failure(reason) for _name, reason in failures):
                ttk.Button(
                    buttons,
                    text="重试失败的",
                    command=lambda: getattr(app, "start_write", app.write_files)(retry=True),
                ).pack(side="right", padx=(0, 8))
            ttk.Button(buttons, text="返回修改", command=app.back_to_rules).pack(side="right", padx=(0, 8))
            return
        if app.written:
            ttk.Button(buttons, text="打开输出文件夹", style="Primary.TButton", command=app.open_output).pack(side="right", fill="y")
            ttk.Button(buttons, text="导出命中清单", command=app.export_hit_list).pack(side="right", padx=(0, 8))
            ttk.Button(buttons, text="改规则再出一份", command=app.back_to_rules).pack(side="right", padx=(0, 8))
            return
        can_write = write_allowed(has_fresh_scans=bool(scans)) and (enabled > 0 or n_files > 0) and not all_fail
        write_btn = ttk.Button(
            buttons,
            text=(
                f"写出 {n_files} 个文件（含部分脱敏）"
                if has_partial
                else f"写出 {n_files} 个脱敏文件（替换 {enabled} 处）"
            ),
            style="Primary.TButton",
            command=lambda: getattr(app, "start_write", app.write_files)(retry=False),
            state=("normal" if can_write else "disabled"),
        )
        write_btn.pack(side="right", fill="y")
        self._write_btn = write_btn
        export_btn = ttk.Button(
            buttons,
            text="导出命中清单",
            command=app.export_hit_list,
            state=("normal" if can_write else "disabled"),
        )
        export_btn.pack(side="right", padx=(0, 8))
        self._export_btn = export_btn
        ttk.Button(buttons, text="返回修改", command=app.back_to_rules).pack(side="right", padx=(0, 8))


def _enabled_in(scan, category) -> int:
    if category is None:
        return scan.enabled_count()
    return sum(1 for hit in scan.enabled_hits if hit.category == category)


def writable_hit_total(scans, *, written: bool, write_errors: dict, category: str | None = None) -> int:
    """Checked hits in files that will be (or were) written.

    The one count behind the top summary, the 全部文件 row, the write
    button and the 被替换的位置 header. A file blocked by unlocated hits,
    and after a write a file the write refused, add nothing. ``category``
    narrows it to one category (the right pane's filter).
    """
    return sum(
        _enabled_in(scan, category)
        for scan in scans
        if counts_toward_write(scan, written=written, write_errors=write_errors)
    )


def unwritten_hit_total(scans, *, written: bool, write_errors: dict, category: str | None = None) -> int:
    """Checked hits left out of writable_hit_total (failed files aside)."""
    return sum(
        _enabled_in(scan, category)
        for scan in scans
        if scan.status != "fail" and not counts_toward_write(scan, written=written, write_errors=write_errors)
    )


def location_header(scans, *, written: bool, write_errors: dict, category: str | None = None) -> str:
    """「被替换的位置 N」, N from writable_hit_total; 「（另 M 处未写出）」 when some are left out."""
    n = writable_hit_total(scans, written=written, write_errors=write_errors, category=category)
    left = unwritten_hit_total(scans, written=written, write_errors=write_errors, category=category)
    if left:
        return MSG_LOC_HEADER_UNWRITTEN.format(n=n, m=left)
    return MSG_LOC_HEADER.format(n=n)


# The location list keeps this many full rows; the category table above it
# gives up rows (and scrolls) first, but keeps at least CAT_MIN_ROWS.
LOC_MIN_ROWS = 3
CAT_MIN_ROWS = 3


def category_rows_that_fit(space: int, *, row_h: int, overhead: int, wanted: int) -> int:
    """Rows for the category table when ``space`` px holds both tables.

    Each table costs ``overhead`` (heading and borders) plus its rows; the
    location list is held to LOC_MIN_ROWS. Never more than ``wanted``, never
    fewer than CAT_MIN_ROWS (or ``wanted`` when that is smaller).
    """
    row_h = max(1, row_h)
    room = space - 2 * overhead - LOC_MIN_ROWS * row_h
    fit = room // row_h
    return max(min(CAT_MIN_ROWS, wanted), min(wanted, fit))


# How much of a 「去掉页眉页脚」 line shows in the right pane.
HF_FULL, HF_FOLDED, HF_HIDDEN = 0, 1, 2


@dataclass(frozen=True)
class _HfRow:
    frame: object
    name: object
    values: object
    extra: tuple


def hf_row_heights(row: _HfRow) -> tuple[int, int, int]:
    """(full, folded, hidden) heights of one line, measured while it is full."""
    full = row.frame.winfo_reqheight()
    return full, full - sum(label.winfo_reqheight() for label in row.extra), 0


def hf_level(space: int, heights, *, row_h: int, overhead: int, wanted: int) -> int:
    """Least folding of the header/footer lines that leaves the location list
    LOC_MIN_ROWS rows next to a category table of at least CAT_MIN_ROWS."""
    cat_rows = min(CAT_MIN_ROWS, wanted)
    need = 2 * overhead + (cat_rows + LOC_MIN_ROWS) * max(1, row_h)
    for level in (HF_FULL, HF_FOLDED):
        if space - sum(h[level] for h in heights) >= need:
            return level
    return HF_HIDDEN if heights else HF_FULL


def _show_hf_row(row: _HfRow, level: int) -> None:
    for label in row.extra:
        label.pack_forget()
    if level == HF_HIDDEN:
        row.name.pack_forget()
        row.values.pack_forget()
        row.frame.configure(height=1)
        return
    if not row.name.winfo_ismapped():
        row.name.pack(side="left", anchor="n", padx=(10, 6), pady=3)
        row.values.pack(side="right", padx=(0, 4), pady=3)
    if level == HF_FULL:
        for label in row.extra:
            label.pack(anchor="e")


def _tree_row_height(tree) -> int:
    try:
        value = ttk.Style(tree).lookup("Treeview", "rowheight")
        return int(float(value)) if value else 20
    except (tk.TclError, ValueError):
        return 20


def counts_toward_write(scan, *, written: bool, write_errors: dict) -> bool:
    if scan.status == "fail":
        return False
    if int(getattr(scan, "unlocated_count", 0) or 0) > 0:
        return False
    if _blocked_reason(scan):
        return False
    return not (written and str(scan.path) in write_errors)


MSG_UNWRITTEN = "未写出"
MSG_BLOCKED_TITLE = "有图片没法检查，未写出"
MSG_PARTIAL_IMAGES = "部分脱敏，图片需人工检查"
MSG_LOC_HEADER = "被替换的位置 {n}"
MSG_LOC_HEADER_UNWRITTEN = "被替换的位置 {n}（另 {m} 处未写出）"
MSG_MATRIX_UNWRITTEN = "{names} 未写出，不计入合计"


# Characters that must not begin a line, and ones that must not end one.
NO_LINE_START = frozenset("，。、；：！？）」』》〉】,.;:!?)%")
NO_LINE_END = frozenset("（「『《〈【(")


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_-/")


def _wrap_units(text: str) -> list[str]:
    """Pieces that may not be split. A normal space is its own piece.

    A non-breaking space glues its neighbours (so "2 处" stays together),
    closing punctuation sticks to the character before it, opening
    punctuation to the one after it, and an ASCII word stays whole.
    """
    units: list[str] = []
    buf = ""
    for ch in text:
        if ch == " ":
            if buf:
                units.append(buf)
                buf = ""
            units.append(" ")
            continue
        glue = bool(buf) and (
            ch == "\u00a0"
            or buf[-1] == "\u00a0"
            or buf[-1] in NO_LINE_END
            or ch in NO_LINE_START
            or (_is_word_char(ch) and _is_word_char(buf[-1]))
        )
        if glue:
            buf += ch
            continue
        if buf:
            units.append(buf)
        buf = ch
    if buf:
        units.append(buf)
    return units


def wrap_lines(text: str, width: int, measure) -> list[str]:
    """Break ``text`` into lines no wider than ``width`` where possible.

    ``measure`` returns a string's width (``Font.measure`` in the UI). Breaks
    fall between pieces from ``_wrap_units``, so a line never starts with a
    comma or full stop. A piece wider than the whole line is kept whole.
    """
    lines: list[str] = []
    current = ""
    for unit in _wrap_units(text):
        if unit == " ":
            if current:
                current += " "
            continue
        candidate = current + unit
        if not current.strip() or measure(candidate) <= width:
            current = candidate
            continue
        lines.append(current.rstrip(" "))
        current = unit
    if current.strip():
        lines.append(current.rstrip(" "))
    return lines


def _wrap_label(parent, text: str, *, bg: str, fg: str, font) -> tk.Label:
    """Wrap to the parent width using the font's own line spacing.

    ``tk.Message`` adds extra leading, which pushed the PDF preview's last
    line out of the 640px window. Tk's own wraplength breaks a long CJK run
    at any character, so a 「，」 could start a line; the lines are laid out
    here instead. ``logical_text`` keeps the unwrapped sentence.
    """
    label = tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=fg,
        font=font,
        justify="left",
        anchor="w",
        wraplength=0,
    )
    label.logical_text = text
    measure = tkfont.Font(font=label.cget("font")).measure
    # Seed from measured parent width to avoid a vertical flash on refresh;
    # fall back to 40 only when the parent is not yet measured (<= 40).
    try:
        parent_w = parent.winfo_width()
    except tk.TclError:
        parent_w = 0
    initial_w = max(40, parent_w - 24) if parent_w > 40 else 40
    label.configure(text="\n".join(wrap_lines(text, initial_w, measure)))
    state: dict[str, object] = {"width": None, "job": None}

    def sync(_event=None) -> None:
        state["job"] = None
        try:
            if not (label.winfo_exists() and parent.winfo_exists()):
                return
            width = parent.winfo_width()
            if width <= 20:
                return
            target = max(40, width - _horizontal_chrome(label))
            if state["width"] == target:
                return
            state["width"] = target
            label.configure(text="\n".join(wrap_lines(text, target, measure)))
        except tk.TclError:
            return

    def schedule_sync(_event=None) -> None:
        try:
            if not (label.winfo_exists() and parent.winfo_exists()):
                return
            if state["job"] is not None:
                try:
                    parent.after_cancel(state["job"])
                except tk.TclError:
                    pass
                state["job"] = None
            if state["width"] is None:
                state["job"] = parent.after_idle(sync)
            else:
                state["job"] = parent.after(WRAP_LABEL_DEBOUNCE_MS, sync)
        except tk.TclError:
            state["job"] = None

    def on_destroy(_event=None) -> None:
        job = state["job"]
        state["job"] = None
        if job is not None:
            try:
                if parent.winfo_exists():
                    parent.after_cancel(job)
            except tk.TclError:
                pass

    parent.bind("<Configure>", schedule_sync, add="+")
    label.bind("<Destroy>", on_destroy, add="+")
    try:
        state["job"] = parent.after_idle(sync)
    except tk.TclError:
        state["job"] = None
    return label


def _horizontal_chrome(label: tk.Label) -> int:
    """Pixels on both sides of the text: pack padx plus the label's own padding.

    Leaving these out let a full line run under the column edge, so the
    last glyph (the 「空」 of 只留了空白) was cut in half.
    """
    total = 0
    try:
        padx = label.pack_info().get("padx", 0)
    except tk.TclError:
        padx = 0
    if isinstance(padx, (tuple, list)):
        total += sum(int(v) for v in padx)
    else:
        parts = str(padx).split()
        total += sum(int(float(v)) for v in parts) if len(parts) > 1 else 2 * int(float(parts[0] or 0))
    for option in ("padx", "borderwidth", "highlightthickness"):
        total += 2 * label.winfo_pixels(str(label.cget(option)))
    return total


def _blocked_reason(scan) -> str:
    return str(getattr(scan, "blocked_reason", None) or "")


def _is_partial_pdf(scan) -> bool:
    return scan.kind == KIND_PDF and bool(getattr(scan, "skipped_images", None) or getattr(scan, "hf_warning", None))


def _partial_title(scans) -> str:
    if not any(s.hf_warning for s in scans):
        return MSG_PARTIAL_IMAGES
    items = "页眉页脚和图片" if any(s.skipped_images for s in scans) else "页眉页脚"
    return f"部分脱敏，{items}需人工检查"


def _partial_written(scan, app) -> bool:
    return bool(
        app.written
        and scan.will_write()
        and counts_toward_write(scan, written=app.written, write_errors=app.write_errors)
        and app.write_notes.get(str(scan.path)) != MSG_NO_HITS
    )


def _partial_file_notice(scan: FileScan, app) -> str:
    if not _is_partial_pdf(scan) or scan.status == "fail":
        return ""
    written = _partial_written(scan, app)
    notice = partial_image_notice(scan.skipped_images, written=written)
    if scan.hf_warning:
        notice = "。".join(filter(None, [notice, scan.hf_warning.notice()]))
    if not written and (app.written or not scan.will_write()):
        notice += " 这个文件未写出，原件不能当成脱敏件交出去。"
    return notice


def _partial_batch_notice(scans, app) -> str:
    partial = [s for s in scans if _is_partial_pdf(s)]
    written = sum(1 for s in partial if _partial_written(s, app))
    text = f"⚠ 已写出 {app.written_file_count()} 个文件"
    title = _partial_title(partial)
    if written:
        text += f"，其中 {written} 个{title}。"
    else:
        text += f"。{title}。"
    unwritten = len(partial) - written
    if unwritten:
        text += f"另有 {unwritten} 个图片未检查的文件未写出。"
    if any(s.skipped_images for s in partial):
        text += "未检查的图片保留原样，具体位置见文件预览。"
    if any(s.hf_warning for s in partial):
        text += "页眉页脚可能有残留，页码见文件预览和 .warnings.json。"
    return text


def _comment_notice(scan: FileScan, app) -> str:
    """Word comments are deleted on write; say so."""
    count = int(getattr(scan, "comment_count", 0) or 0)
    if scan.kind != KIND_WORD or count <= 0 or scan.status == "fail" or _blocked_reason(scan):
        return ""
    if str(scan.path) in app.write_errors or str(scan.path) in app.write_notes:
        return ""
    if app.written:
        return f"已删除 {count} 条批注" if scan.enabled_count() > 0 else ""
    if not scan.hits:
        return ""
    return f"写出时会删除 {count} 条批注"


def _file_notice(scan: FileScan, app) -> str:
    blocked = _blocked_reason(scan)
    if blocked and scan.status != "fail":
        return blocked
    if scan.kind == KIND_WORD:
        return _comment_notice(scan, app)
    if scan.kind == KIND_PDF:
        return _pdf_fit_notice(scan, app)
    return ""


def _has_findings(scan: FileScan) -> bool:
    if scan.hits or _blocked_reason(scan) or _is_partial_pdf(scan):
        return True
    return int(getattr(scan, "unlocated_count", 0) or 0) > 0


def _top_bucket(scan: FileScan, app) -> str:
    if scan.status == "fail" or app.write_errors.get(str(scan.path)):
        return "fail"
    if _blocked_reason(scan):
        return "unchecked"
    if _is_partial_pdf(scan):
        return "partial"
    return "hit" if _has_rule_hits(scan) else "no"


def _has_rule_hits(scan: FileScan) -> bool:
    """Rule hits only (located or not); a block alone is not a hit."""
    return bool(scan.hits) or int(getattr(scan, "unlocated_count", 0) or 0) > 0


def _pdf_fit_notice(scan: FileScan, app) -> str:
    if scan.kind != KIND_PDF or scan.status == "fail":
        return ""
    unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
    if not scan.hits and unlocated <= 0:
        return ""
    replacements = app.ruleset.replacements()
    order = tuple(rule.name for rule in app.ruleset.rules)
    key = (
        id(scan),
        str(scan.path),
        scan.enabled_count(),
        len(scan.hits),
        tuple(sorted(replacements.items())),
        order,
        unlocated,
    )
    cached = _PDF_FIT_CACHE.get(key)
    if cached is not None:
        _PDF_FIT_CACHE.move_to_end(key)
        return cached
    short_count = 0
    blank_count = 0
    if scan.hits:
        def label(category: str) -> str:
            custom = replacements.get(category)
            if isinstance(custom, str) and custom.strip():
                return custom
            return redaction_label(category)

        short_count, blank_count = pdf_fit_counts(scan.enabled_hits, label, list(order))
    result = fit_notice(short_count, blank_count, unlocated)
    _PDF_FIT_CACHE[key] = result
    _PDF_FIT_CACHE.move_to_end(key)
    while len(_PDF_FIT_CACHE) > _PDF_FIT_CACHE_MAX:
        _PDF_FIT_CACHE.popitem(last=False)
    return result


def _hf_only_write(scan: FileScan, app) -> bool:
    """No hit to replace, but 「去掉页眉页脚」 still writes this file (#34 r3 M1).
    A blocked file is never written (merge-r5 M1)."""
    if _blocked_reason(scan):
        return False
    if scan.status == "fail" or scan.enabled_hits or not scan.hf_active:
        return False
    key = str(scan.path)
    return key not in app.write_errors and (
        key not in app.write_notes
        or (_is_partial_pdf(scan) and app.write_notes[key] != MSG_NO_HITS)
    )


# Treeview cell padding: 128px keeps 「第 501 页 · 第 1 行」 (about 120px) whole.
CELL_PAD = 6


def ellipsize(text: str, font, width: int) -> str:
    """``text`` cut to fit ``width`` pixels, ending in 「…」 when it was cut."""
    actual = getattr(font, "actual", None)
    try:
        font_size = actual("size") if callable(actual) else None
    except tk.TclError:
        font_size = None
    key = (text, str(font), font_size, width)
    cached = _ELLIPSIZE_CACHE.get(key)
    if cached is not None:
        return cached
    if font.measure(text) <= width:
        result = text
    else:
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid].rstrip() + "…") <= width:
                lo = mid
            else:
                hi = mid - 1
        result = text[:lo].rstrip() + "…"
    if len(_ELLIPSIZE_CACHE) >= _ELLIPSIZE_CACHE_MAX:
        del _ELLIPSIZE_CACHE[next(iter(_ELLIPSIZE_CACHE))]
    _ELLIPSIZE_CACHE[key] = result
    return result


def _hf_only_line(app) -> str:
    return "无命中词，已删除页眉页脚并写出" if app.written else "无命中词，将删除页眉页脚并写出"


def _scan_status(scan: FileScan, app) -> tuple[str, str, str]:
    if scan.status == "fail":
        return "fail", "失败", "bad"
    if str(scan.path) in app.write_errors:
        return "nowrite", "没写出", "bad"
    if _is_partial_pdf(scan):
        if _blocked_reason(scan):
            return "blocked", "没法检查", "warn"
        unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
        if unlocated > 0:
            return "unlocated", f"{unlocated} 处无法定位", "warn"
        text = _partial_title([scan])
        if not scan.will_write() or (app.written and not _partial_written(scan, app)):
            text += "，未写出"
        return "partial", text, "warn"
    if app.write_notes.get(str(scan.path)) == MSG_NO_HITS:
        return "nohit_unwritten", MSG_NO_HITS, "no"
    if str(scan.path) in app.write_notes:
        return "skipped", app.write_notes[str(scan.path)], "ok"
    if _hf_only_write(scan, app):
        return ("hf_written" if app.written else "hf_only"), _hf_only_line(app), "ok"
    if scan.too_many:
        return "many", "命中偏多", "warn"
    if _blocked_reason(scan):
        return "blocked", "没法检查", "warn"
    if app.written and scan.enabled_count() > 0:
        return "written", "已写出", "ok"
    unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
    if unlocated > 0:
        return "unlocated", f"{unlocated} 处无法定位", "warn"
    if not scan.hits:
        return "nohit", ("已写出·非敏感" if app.written and scan.status == "nohit" else "无命中"), "no"
    return "hit", "有命中", "ok"


def _type_name(kind: str) -> str:
    return {"word": "Word", "pdf": "PDF", "image": "图片", "sheet": "表格"}.get(kind, kind)


def _short_type(scan: FileScan) -> str:
    return _type_name(scan.kind)


def _empty_state(parent, icon, title, body, buttons, fonts, bad=False) -> None:
    wrap = tk.Frame(parent, bg=BG_SURFACE)
    wrap.pack(fill="both", expand=True)
    inner = tk.Frame(wrap, bg=BG_SURFACE)
    inner.pack(expand=True, fill="x", padx=12)
    color = "#cb2f39" if bad else MUTED
    tk.Label(inner, text=icon, bg=BG_SURFACE, fg=color, font=fonts["title"]).pack()
    tk.Label(inner, text=title, bg=BG_SURFACE, fg=color if bad else INK, font=fonts["title"]).pack(pady=4)
    fit_label(inner, body, bg=BG_SURFACE, fg=INK2, font=fonts["small"], justify="center").pack(fill="x")
    row = tk.Frame(inner, bg=BG_SURFACE)
    row.pack(pady=10)
    for label, cmd, primary in buttons:
        ttk.Button(
            row,
            text=label,
            style="Primary.TButton" if primary else "TButton",
            command=cmd,
            width=0,
        ).pack(side="left", padx=4)


def _hf_file_row(scan: FileScan, app) -> str | None:
    if not hf_text.shows_box(scan, app.remove_hf):
        return None
    return hf_text.box_label(scan, app.written)


def _hf_box_disabled(scan: FileScan, app) -> bool:
    return hf_text.box_disabled(scan, app.written)


def _tone_fg(tone: str) -> str:
    return {
        hf_text.TONE_WARN: WARN,
        hf_text.TONE_OK: "#008035",
        hf_text.TONE_MUTED: MUTED,
    }.get(tone, INK)


def _output_hint(scans, app) -> str:
    return hf_text.output_hint(scans, app.remove_hf, MSG_OUTPUT_HINT)
