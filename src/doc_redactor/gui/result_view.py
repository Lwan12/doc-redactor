"""Result screen: files, preview, categories, locations, write."""

from __future__ import annotations

from dataclasses import dataclass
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
    cycle_column,
    disable_cell,
    sheet_rows,
)

# Left is the previous page, right is the next page.
PDF_PAGER = (("‹", -1), ("›", 1))

ZOOM_CHOICES = ("适应窗口", "100%", "150%", "200%")
ZOOM_FACTORS = {"适应窗口": None, "100%": 1.0, "150%": 1.5, "200%": 2.0}
MIN_MANUAL_BOX = 8
CANVAS_LEGEND = (
    "实线框 + ① = 自动命中　　虚线框 +「手」= 手动涂黑　　黄框 = 当前选中　　浅灰框 = 已取消，写出时不涂"
)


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


def scroll_page_marker(text: tk.Text, index: str, *, to_top: bool) -> None:
    """Put 「—— 第 N 页 ——」 at the top of the preview.

    Page 1 is the start of the text, so it goes back to the top. A later page
    is scrolled to its marker. Tk will not scroll a short tail into empty
    space, which left the previous page's last lines above the marker; blank
    lines at the end give the marker room to sit on the first visible line.
    The real last line stays reachable, and a line sliced by the top edge is
    nudged down until it is whole.
    """
    if not to_top:
        state = str(text.cget("state"))
        text.configure(state="normal")
        try:
            height = max(text.winfo_height(), 1)
            limit = max(4, height // 8 + 2)
            for _ in range(limit):
                text.yview(index)
                text.update_idletasks()
                info = _line_box(text, index)
                if info is not None and 0 <= info[1] <= _MARKER_TOP:
                    break
                text.insert("end", "\n")
            else:
                text.yview(index)
                text.update_idletasks()
        finally:
            text.configure(state=state)
    else:
        text.yview_moveto(0)
        text.update_idletasks()
    for _ in range(40):
        info = _line_box(text, index)
        if info is None or info[1] >= 0:
            return
        text.yview_scroll(-1, "pixels")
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
        self._pdf_pager = None
        self._preview_text = None
        self._preview_scroll = None

    def present(self) -> None:
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self._hide_loc_tip()
        self.frame.pack_forget()

    def refresh(self) -> None:
        self._building = True
        self._pdf_pager = None
        self._preview_text = None
        self._preview_scroll = None
        self.loc_tree = None
        self._sheet_book = None
        self._sheet_canvas = None
        app = self.app
        app.drop_step_tip()
        for child in self.frame.winfo_children():
            child.destroy()
        fonts = app.fonts
        scans = app.scans
        partial_scans = [s for s in scans if _has_skipped_images(s)]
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
        title = "已写出" if app.written else "结果预览，写出前可以逐处取消"
        if partial_scans:
            title = ("已写出 · " if app.written else "") + MSG_PARTIAL_IMAGES
        tk.Label(row, text=title, bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="right")
        StepBar(row, app).frame.pack(side="left", fill="x", expand=True)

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
        if failures:
            err = tk.Frame(self.frame, bg="#fcecec")
            err.pack(fill="x")
            # Laid out by wrap_lines, so a comma never starts a line.
            _wrap_label(
                err,
                partial_banner(failures) if app.written else unwritten_failure_banner(failures),
                bg="#fcecec",
                fg="#cb2f39",
                font=fonts["small"],
            ).pack(fill="x", padx=12, pady=6)
        if partial_scans and not app.written:
            warning = tk.Frame(self.frame, bg=WARN_BG)
            warning.pack(fill="x")
            _wrap_label(
                warning,
                f"⚠ {len(partial_scans)} 个文件有图片未检查。{MSG_PARTIAL_IMAGES}。未检查的图片会保留原样，具体位置见文件预览。",
                bg=WARN_BG,
                fg=WARN,
                font=fonts["small"],
            ).pack(fill="x", padx=12, pady=6)
        if app.written:
            bg, fg = (WARN_BG, WARN) if partial_scans else ("#e8f5ed", "#008035")
            ok = tk.Frame(self.frame, bg=bg)
            ok.pack(fill="x")
            tk.Label(
                ok,
                text=(
                    _partial_batch_notice(scans, app)
                    if partial_scans
                    else "✓ " + MSG_WRITTEN_TOP.format(n=app.written_file_count())
                    + ("已删除 " + str(app.hf_written_count()) + " 个文件的页眉页脚。" if app.hf_written_count() else "")
                ),
                bg=bg,
                fg=fg,
                font=fonts["small"],
                wraplength=920,
                justify="left",
                anchor="w",
            ).pack(fill="x", padx=12, pady=6)
        if app.note_cleared:
            cleared = tk.Frame(self.frame, bg=BG_INSET)
            cleared.pack(fill="x")
            tk.Label(
                cleared,
                text="ⓘ " + MSG_CLEARED_TOP,
                bg=BG_INSET,
                fg=INK,
                font=fonts["small"],
                wraplength=920,
                justify="left",
                anchor="w",
            ).pack(fill="x", padx=12, pady=6)

        many = next((s for s in scans if s.too_many), None)
        if many is not None and not all_fail:
            warn = tk.Frame(self.frame, bg="#fdf1e5")
            warn.pack(fill="x")
            n = len(many.hits)
            fit_label(
                warn,
                f"⚠ {many.path.name} 命中了 {n} 处，比平时多很多，可能把不该遮的也遮了。请看高亮；不影响写出，可直接点「写出」。",
                bg="#fdf1e5",
                fg="#c04700",
                font=fonts["small"],
            ).pack(fill="x", padx=12, pady=6)

        self._summary(scans, fonts, all_fail)

        fails = [s for s in scans if s.status == "fail"]
        if fails and app.selected == "all" and not all_fail and not nohit_all:
            err = tk.Frame(self.frame, bg="#fcecec")
            err.pack(fill="x")
            names = "、".join(s.path.name for s in fails)
            tk.Label(
                err,
                text=f"✕ 有 {len(fails)} 个文件没能处理（{names}）。其他文件正常。",
                bg="#fcecec",
                fg="#cb2f39",
                font=fonts["small"],
            ).pack(side="left", padx=12, pady=6)
            ttk.Button(err, text="查看", command=lambda: self._select(scans.index(fails[0]))).pack(side="left")

        body = tk.Frame(self.frame, bg=BG_PAGE)
        if app.narrow:
            body.columnconfigure(0, minsize=180, weight=0)
            body.columnconfigure(1, weight=1)
            body.rowconfigure(0, weight=1)
            body.rowconfigure(1, weight=1)
            left = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            left.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))
            mid = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            mid.grid(row=0, column=1, sticky="nsew")
            right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            right.grid(row=1, column=1, sticky="nsew", pady=(8, 0))
        else:
            # 960px: file names and hit text keep their columns. The middle
            # column is what remains, wide enough for 「方案号清单」 on one line.
            body.columnconfigure(0, minsize=300, weight=0)
            body.columnconfigure(1, weight=1, minsize=560)
            body.columnconfigure(2, minsize=360, weight=0)
            body.rowconfigure(0, weight=1)
            left = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
            mid = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            mid.grid(row=0, column=1, sticky="nsew")
            right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
            right.grid(row=0, column=2, sticky="nsew", padx=(8, 0))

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
        self.app.root.after_idle(lambda: setattr(self, "_building", False))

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
        n_hf_only = sum(1 for s in scans if _hf_only_write(s, self.app) and not _has_skipped_images(s))
        # n_fail equals failed_file_count (bottom bar): scan failures plus files not written.
        tk.Label(inner, text=f"共 {len(scans)} 个文件", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        verb = "已替换" if self.app.written else "将替换"
        tk.Label(inner, text=f"    {verb} ", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        tk.Label(inner, text=str(enabled), bg=BG_SURFACE, fg=INK, font=fonts["mono_big"]).pack(side="left")
        tk.Label(inner, text=" 处", bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(side="left")
        if cancelled_n:
            tk.Label(
                inner,
                text=f"    （你取消了 {cancelled_n} 处）",
                bg=BG_SURFACE,
                fg="#c04700",
                font=fonts["small"],
            ).pack(side="left")
        tk.Label(inner, text=f"    ✓ 有命中 {n_hit}", bg=BG_SURFACE, fg="#008035", font=fonts["small"]).pack(side="left")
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
                tk.Label(box, text=name, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
                    anchor="w", padx=8, pady=(2, 0)
                )
                fg = _tone_fg(tone[0]) if tone else INK
                _wrap_label(box, text, bg=BG_INSET, fg=fg, font=fonts["small"]).pack(fill="x", padx=6, pady=(0, 2))
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text=f"文件 {len(scans)}", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        # Files.Treeview: a selected row keeps its status colour (#34 次项).
        tree = ttk.Treeview(parent, columns=("name", "n"), show="headings", selectmode="browse", style="Files.Treeview")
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
        all_tag = "warn" if any(_has_skipped_images(s) for s in scans) else "ok"
        all_id = tree.insert("", "end", values=("▤ 全部文件", total), tags=(all_tag,))
        ids = [all_id]
        hf_rows: dict[str, int] = {}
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
                row = tree.insert("", "end", values=(sub, ""), tags=("hf_off" if _hf_box_disabled(scan, self.app) else "hf",))
                hf_rows[row] = index
        tree.tag_configure("hf", foreground=INK)
        tree.tag_configure("hf_off", foreground=PLACE)
        target = ids[0] if self.app.selected == "all" else ids[self.app.selected + 1]
        tree.selection_set(target)
        tree.see(target)
        tree.pack(fill="both", expand=True)

        def on_sel(_e=None):
            sel = tree.selection()
            if not sel:
                return
            if sel[0] in hf_rows:
                index = hf_rows[sel[0]]
                scan = scans[index]
                if not _hf_box_disabled(scan, self.app):
                    self.app.toggle_file_hf(scan)
                    return
                tree.selection_set(ids[index + 1])
                return
            index = ids.index(sel[0])
            self._select("all" if index == 0 else index - 1)

        tree.bind("<<TreeviewSelect>>", on_sel)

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
                "文件都正常打开了，但规则一处都没命中，所以不会写出任何文件，原件也不要当成脱敏件交出去。下一步：检查规则里的例子是否和这批文件的写法一致，或换一类规则再扫。",
                [("检查规则", self.app.leave_to_rules, True), ("换一批文件", self.app.back_to_files, False)],
                fonts,
            )
            return
        cats = self.app.category_order()
        ok_scans = [s for s in scans if s.status != "fail"]
        self._category_matrix(body, cats, ok_scans, fonts)

    def _category_matrix(self, parent, cats, ok_scans, fonts) -> None:
        """Category names stay inside the name column. Count columns match the header text."""
        table = tk.Frame(parent, bg=BG_SURFACE)
        table.pack(fill="both", expand=True, padx=1, pady=2)
        headers = ["类别"] + [_short_type(scan) for scan in ok_scans] + ["合计"]
        ncols = len(headers)
        small = fonts["small"]
        count_w = max(small.measure("Word"), small.measure("88")) + 2
        # 「方案号清单」 fits on one line. Longer names wrap inside this column.
        name_w = small.measure("② 方案号清单") + 8
        table.columnconfigure(0, weight=1, minsize=name_w)
        for col in range(1, ncols):
            table.columnconfigure(col, minsize=count_w, weight=0)
        name_labels: list[tk.Label] = []

        def cell(row: int, col: int, text: str, *, header: bool = False, name: bool = False) -> None:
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

        for col, title in enumerate(headers):
            cell(0, col, title, header=True)
        # After a write, a file that was not written keeps its found counts,
        # says 未写出 in the 合计 row, and adds nothing to the totals.
        counted = [not self.app.written or self._counts_toward_write(scan) for scan in ok_scans]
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
        # The column stays narrow ("—"); the note names the file under the table.
        skipped = [scan.path.name for scan, ok in zip(ok_scans, counted) if not ok]
        if skipped:
            note = MSG_MATRIX_UNWRITTEN.format(names="、".join(skipped))
            _wrap_label(parent, note, bg=BG_SURFACE, fg=INK2, font=small).pack(side="bottom", fill="x", padx=8, pady=(0, 4))

        def sync(_event=None) -> None:
            bbox = table.grid_bbox(0, 0)
            if not bbox or bbox[2] < 40:
                return
            # Wrap inside the name cell. Wider than the cell clips the last glyph.
            wrap = max(40, bbox[2] - 4)
            for lab in name_labels:
                if int(lab.cget("wraplength")) != wrap:
                    lab.configure(wraplength=wrap)

        # Grid works out column widths at idle time, after <Configure>; read
        # the cell width then, or the names wrap to the previous width.
        table.bind("<Configure>", lambda _e: table.after_idle(sync), add="+")
        table.after_idle(sync)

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
            and bool(scan.hits or _has_skipped_images(scan) or _can_show_canvas(scan))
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
            if scan.kind == KIND_IMAGE:
                ttk.Radiobutton(
                    controls, text="画框", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                ).pack(side="left", padx=(8, 0))
                ttk.Radiobutton(
                    controls, text="涂黑后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                ).pack(side="left")
            else:
                if _uses_page_canvas(self.app, scan):
                    ttk.Radiobutton(
                        controls, text="页面图版", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left", padx=(8, 0))
                    ttk.Radiobutton(
                        controls, text="涂黑后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left")
                else:
                    ttk.Radiobutton(
                        controls, text="原文高亮", value="orig", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left", padx=(8, 0))
                    ttk.Radiobutton(
                        controls, text="替换后", value="after", variable=mode, command=lambda: self._set_mode(mode.get())
                    ).pack(side="left")
                if scan.kind == KIND_PDF:
                    view = tk.StringVar(value="canvas" if _uses_page_canvas(self.app, scan) else "text")
                    ttk.Button(
                        controls,
                        text="页面图版" if view.get() != "canvas" else "原文高亮",
                        command=lambda: self.app.set_pdf_view("text" if _uses_page_canvas(self.app, scan) else "canvas"),
                    ).pack(side="left", padx=8)
            if scan.kind == KIND_SHEET:
                tk.Label(controls, text="公式未改", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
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
            draw_label = "完成补框" if self.app.draw_mode else "手动补框"
            draw_btn = ttk.Button(tools, text=draw_label, command=self.app.toggle_draw_mode, padding=(12, 6))
            if self.app.written:
                draw_btn.state(["disabled"])
            draw_btn.pack(side="left", padx=(8, 4))
            ttk.Button(
                tools,
                text="删除此框",
                command=self.app.delete_current_manual,
                padding=(12, 6),
            ).pack(side="left", padx=2)
            ttk.Button(
                tools,
                text="清空本页手框",
                command=lambda s=scan: self._confirm_clear_manual(s),
                padding=(12, 6),
            ).pack(side="left", padx=2)
            zoom = ttk.Combobox(tools, values=list(ZOOM_CHOICES), state="readonly", width=10)
            zoom.set(self.app.zoom_mode)
            zoom.bind("<<ComboboxSelected>>", lambda e: self.app.set_zoom_mode(zoom.get()))
            zoom.pack(side="right", padx=(0, 8))
            tk.Label(tools, text="缩放", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(side="right")
            tk.Label(head, text=CANVAS_LEGEND, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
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
                [],
                fonts,
            )
            return
        if not scan.hits and (
            not _has_skipped_images(scan) or int(getattr(scan, "unlocated_count", 0) or 0) > 0
        ):
            body.pack(fill="both", expand=True)
            unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
            if unlocated > 0:
                _empty_state(
                    body,
                    "⚠",
                    f"{unlocated} 处无法定位，未写出",
                    "文字里找到了，但定不到页面上的位置。这个文件不写出，避免原文留下。",
                    [],
                    fonts,
                )
                return
            if _hf_only_write(scan, self.app):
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
            if self.app.written or not _can_show_canvas(scan):
                _empty_state(
                    body,
                    "—",
                    "没有找到要遮的内容",
                    f"所选规则在这个文件里都没有命中。{MSG_NO_HITS_LINE}。可以检查规则里的例子，或看看这个文件是不是扫描件。",
                    [("去看规则", self.app.leave_to_rules, False)],
                    fonts,
                )
                return
            # Before a write, canvas-capable files still show the page so the user can add manual boxes.
            tk.Label(
                body,
                text=f"所选规则在这个文件里都没有命中。{MSG_NO_HITS_LINE}。可以在图版上手动补框后再写出。",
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
        fit_label(foot, hint, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(fill="x", padx=8, pady=4)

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
        try:
            book.select(index)
        except tk.TclError:
            pass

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
        canvas = tk.Canvas(parent, bg=BG_SURFACE, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        self._sheet_canvas = canvas
        cells = list(sheet.cells)
        if not cells:
            return
        columns = sorted({cell.column for cell in cells})
        rows = sorted({cell.row for cell in cells})
        by_pos = {(cell.column, cell.row): cell for cell in cells}
        col_w, row_h = 96, 28
        origin_x, origin_y = 8, 8
        replacements = self.app.ruleset.replacements()
        canvas.create_rectangle(origin_x, origin_y, origin_x + col_w, origin_y + row_h, outline=LINE2, fill=BG_INSET)
        for i, column in enumerate(columns):
            x = origin_x + (i + 1) * col_w
            canvas.create_rectangle(x, origin_y, x + col_w, origin_y + row_h, outline=LINE2, fill=BG_INSET)
            canvas.create_text(x + col_w / 2, origin_y + row_h / 2, text=column_letter(column), fill=INK2, font=fonts["small"])
        for j, row in enumerate(rows):
            y = origin_y + (j + 1) * row_h
            canvas.create_rectangle(origin_x, y, origin_x + col_w, y + row_h, outline=LINE2, fill=BG_INSET)
            canvas.create_text(origin_x + col_w / 2, y + row_h / 2, text=str(row + 1), fill=INK2, font=fonts["small"])
            for i, column in enumerate(columns):
                cell = by_pos.get((column, row))
                x = origin_x + (i + 1) * col_w
                shown, yellow = self._sheet_cell_face(scan, cell, replacements)
                fill = HL2 if yellow else BG_SURFACE
                tag = f"c-{column}-{row}"
                tags = (tag, "yellow") if yellow else (tag,)
                canvas.create_rectangle(x, y, x + col_w, y + row_h, outline=LINE2, fill=fill, tags=tags)
                canvas.create_text(
                    x + 6, y + row_h / 2, text=shown, anchor="w", fill=INK, font=fonts["small"], tags=tags
                )

        def on_click(event) -> None:
            if self.app.written:
                return
            for item in canvas.find_overlapping(event.x, event.y, event.x, event.y):
                tags = canvas.gettags(item)
                if "yellow" not in tags:
                    continue
                addr = next((tag for tag in tags if tag.startswith("c-")), "")
                parts = addr.split("-")
                if len(parts) != 3:
                    continue
                disable_cell(scan, sheet.index, int(parts[1]), int(parts[2]))
                self.refresh()
                return

        canvas.bind("<Button-1>", on_click)

    def _sheet_cell_face(self, scan: FileScan, cell, replacements: dict[str, str]) -> tuple[str, bool]:
        if cell is None:
            return "", False
        if cell.formula:
            shown = "▇▇" if self.app.hide_text else cell.text
            return shown, False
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

    def _select_sheet_hit(self, loc, scan: FileScan) -> None:
        hit = self.app.hit_by_id(self.app.current_hit)
        if hit is None:
            return
        candidates = [f"hit:{hit.hit_id}"]
        place = hit.place
        if isinstance(place, CellPlace):
            candidates.insert(0, f"cell:{place.sheet}:{place.column}:{place.row}")
        for iid in candidates:
            if loc.exists(iid):
                loc.selection_set(iid)
                loc.see(iid)
                return

    def _on_sheet_row(self, scan: FileScan | None, row: str, col: str) -> None:
        if scan is None:
            return
        if row.startswith("col:"):
            if col == "#1" and not self.app.written:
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
            if col == "#1" and not self.app.written:
                self.app.toggle_hit(hid)
            else:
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
        host = parent
        scroll = None
        # PDF text is taller than the middle column. A scrollbar keeps the
        # rest of the page reachable instead of clipping the last lines.
        if scan.kind == KIND_PDF:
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
            yscrollcommand=(scroll.set if scroll is not None else None),
        )
        text.pack(fill="both", expand=True)
        if scroll is not None:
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

        def insert_run(block: str, block_hits: list, title: bool = False):
            pos = 0
            ordered = sorted(block_hits, key=lambda h: h.start)
            for hit in ordered:
                if hit.start > pos:
                    text.insert("end", block[pos : hit.start], ("title",) if title else ())
                display, tags = self._hit_display(scan, hit, replacements)
                start_index = text.index("end-1c")
                text.insert("end", display, tags)
                end_index = text.index("end-1c")
                tag_name = f"h{hit.hit_id}"
                text.tag_add(tag_name, start_index, end_index)
                self._hit_ranges[tag_name] = hit.hit_id
                if hit.enabled and self.app.preview_mode == "orig":
                    text.insert("end", marker_for(cats.get(hit.category, 0)), ("mark",))
                pos = hit.end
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
            for pi, page in enumerate(scan.pages):
                page_starts.append(text.index("end-1c"))
                text.insert("end", f"—— 第 {pi + 1} 页 ——\n", ("page",))
                page_hits = [h for h in scan.hits if h.page == pi and h.unit.startswith("page:")]
                offset = 0
                for li, line in enumerate(page):
                    line_hits = []
                    for hit in page_hits:
                        if offset <= hit.start < offset + len(line) + 1:
                            line_hits.append(
                                type(hit)(
                                    **{
                                        **hit.__dict__,
                                        "start": hit.start - offset,
                                        "end": hit.end - offset,
                                    }
                                )
                            )
                    role = scan.hf_lines.get((pi, li)) if scan.hf_lines else None
                    if role:
                        source = (scan.hf_line_sources or {}).get((pi, li), "")
                        hf_line(role, line, line_hits, source=source)
                    else:
                        close_block()
                        insert_run(line, line_hits)
                    offset += len(line) + 1
                close_block()

        def on_click(event):
            index = text.index(f"@{event.x},{event.y}")
            for tag in text.tag_names(index):
                if tag.startswith("h") and tag[1:].isdigit():
                    self.app.current_hit = int(tag[1:])
                    self.refresh()
                    return

        text.bind("<Button-1>", on_click)
        text.configure(state="disabled")
        if page_starts:
            self._reveal_open_page(text, page_starts)
        elif self.app.current_hit is not None:
            tag = f"h{self.app.current_hit}"
            try:
                text.see(f"{tag}.first")
            except tk.TclError:
                pass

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


    def _image_canvas(self, parent, scan: FileScan) -> None:
        self._bind_page_canvas(
            parent,
            scan,
            image=scan.image,
            page=0,
            unit="image",
            pdf_page=None,
        )

    def _page_canvas(self, parent, scan: FileScan) -> None:
        page = self.app.pdf_page
        image = None
        pdf_page = None
        try:
            import fitz

            doc = fitz.open(scan.path)
            try:
                if 0 <= page < doc.page_count:
                    pdf_page = doc[page]
                    pix = render_page_pixmap(pdf_page, dpi=PREVIEW_DPI)
                    mode = "RGBA" if pix.alpha else "RGB"
                    image = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                    # Keep the document open until after box conversion on mouse-up
                    # by stashing a copy of the page via a closed-over doc? We only
                    # need the page at click time, so reopen then.
            finally:
                if image is not None:
                    doc.close()
                    pdf_page = None
                else:
                    doc.close()
        except Exception:
            image = None
        if image is None:
            tk.Label(parent, text="这一页没法打开图版预览。可以改看原文高亮。", bg=BG_SURFACE, fg=INK2).pack(
                anchor="w", padx=12, pady=12
            )
            return
        self._bind_page_canvas(
            parent,
            scan,
            image=image,
            page=page,
            unit=f"pdfpage:{page}",
            pdf_page=None,
        )

    def _confirm_clear_manual(self, scan: FileScan) -> None:
        from doc_redactor.ruleset import MANUAL_NAME

        page = self.app.pdf_page if scan.kind == KIND_PDF else 0
        n = sum(1 for hit in scan.hits if hit.category == MANUAL_NAME and hit.page == page)
        if n == 0 or self.app.written:
            return
        result = confirm_dialog(
            self.app.root,
            "清空本页手框",
            f"要清空这一页上的 {n} 个手动涂黑框吗？自动命中的框不会动。",
            [("取消", "cancel", False), ("清空", "ok", True)],
        )
        if result == "ok":
            self.app.clear_page_manual(scan, page)

    def _bind_page_canvas(self, parent, scan: FileScan, *, image, page: int, unit: str, pdf_page) -> None:
        frame = tk.Frame(parent, bg=BG_PAGE)
        frame.pack(fill="both", expand=True)
        canvas = tk.Canvas(frame, bg=BG_PAGE, highlightthickness=0, cursor="plus" if self.app.draw_mode else "arrow")
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        canvas.configure(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        xscroll.pack(side="bottom", fill="x")
        canvas.pack(fill="both", expand=True)
        if image is None:
            return
        placed = {"scale": 1.0, "x0": 8, "y0": 8}
        drag = {"x0": None, "y0": None, "item": None}

        def factor(pane_w: int, pane_h: int) -> float:
            w, h = image.size
            chosen = ZOOM_FACTORS.get(self.app.zoom_mode)
            if chosen is None:
                max_w = max(40, pane_w - 16)
                max_h = max(40, pane_h - 16)
                return min(max_w / w, max_h / h, 1.0)
            return chosen

        def draw(_event=None) -> None:
            pane_w = canvas.winfo_width()
            pane_h = canvas.winfo_height()
            if pane_w < 30 or pane_h < 30:
                return
            scale = factor(pane_w, pane_h)
            w, h = image.size
            show = image.resize((max(1, int(w * scale)), max(1, int(h * scale))))
            if self.app.hide_text:
                show = show.point(lambda p: 230)
            self._photo = ImageTk.PhotoImage(show)
            x0, y0 = 8, 8
            placed["scale"] = scale
            placed["x0"] = x0
            placed["y0"] = y0
            canvas.delete("all")
            canvas.create_image(x0, y0, anchor="nw", image=self._photo)
            canvas.configure(scrollregion=(0, 0, show.width + 16, show.height + 16))
            for hit in scan.hits:
                if hit.unit and hit.unit != unit:
                    continue
                if scan.kind == KIND_PDF and hit.page not in (-1, page) and not hit.unit.startswith("pdfpage:"):
                    if hit.page != page:
                        continue
                for box in hit.boxes:
                    self._paint_hit_box(canvas, hit, box, scale, x0, y0)

        def event_xy(event):
            return canvas.canvasx(event.x), canvas.canvasy(event.y)

        def on_press(event):
            x, y = event_xy(event)
            if self.app.draw_mode and not self.app.written:
                drag["x0"], drag["y0"] = x, y
                drag["item"] = canvas.create_rectangle(x, y, x, y, outline=HL2, width=2, dash=(4, 3))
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
                    import fitz

                    doc = fitz.open(scan.path)
                    try:
                        rects = [pixmap_box_to_pdf_rect(doc[page], box, PREVIEW_DPI)]
                    finally:
                        doc.close()
                except Exception:
                    rects = []
            self.app.add_manual_hit(scan, page=page, boxes=[box], rects=rects, unit=unit)

        canvas.bind("<Configure>", draw)
        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_move)
        canvas.bind("<ButtonRelease-1>", on_release)
        canvas.after_idle(draw)

    def _paint_hit_box(self, canvas, hit, box, scale, x0, y0) -> None:
        left, top, width, height = box
        x1, y1 = x0 + left * scale, y0 + top * scale
        x2, y2 = x1 + width * scale, y1 + height * scale
        fill = ""
        if hit.enabled and (self.app.preview_mode == "after" or self.app.hide_text):
            fill = "#000000"
        selected = self.app.current_hit == hit.hit_id
        if not hit.enabled:
            outline, width_px, dash = PLACE, 2, None
        elif selected:
            outline, width_px, dash = HL2, 3, None
        elif hit.category == MANUAL_NAME:
            outline, width_px, dash = INK, 2, (4, 3)
        else:
            outline, width_px, dash = INK, 2, None
        kwargs = {"outline": outline, "width": width_px, "fill": fill}
        if dash:
            kwargs["dash"] = dash
        canvas.create_rectangle(x1, y1, x2, y2, **kwargs)
        if hit.enabled:
            label = "手" if hit.category == MANUAL_NAME else marker_for(
                {cat: i for i, cat in enumerate(self.app.category_order())}.get(hit.category, 0)
            )
            canvas.create_text(x2 - 2, y1 - 2, text=label, anchor="se", fill=INK)

    def _maybe_pick_box(self, event, scan, scale, x0, y0, canvas=None, unit: str | None = None) -> None:
        if canvas is not None:
            px = (canvas.canvasx(event.x) - x0) / scale
            py = (canvas.canvasy(event.y) - y0) / scale
        else:
            px = (event.x - x0) / scale
            py = (event.y - y0) / scale
        for hit in scan.hits:
            if unit and hit.unit and hit.unit != unit:
                continue
            for left, top, width, height in hit.boxes:
                if left <= px <= left + width and top <= py <= top + height:
                    self.app.current_hit = hit.hit_id
                    self.refresh()
                    return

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
        ttk.Button(
            top,
            text=bar["button"],
            command=lambda: self.app.toggle_file_hf_confirm(scan),
            state="normal" if bar["enabled"] else "disabled",
        ).pack(side="right", padx=8, pady=(3, 0))
        tk.Label(top, text=bar["status"], bg=bg, fg=fg, font=fonts["small"]).pack(side="left", padx=8, pady=(3, 0))
        label = _wrap_label(strip, bar["text"], bg=bg, fg=INK, font=fonts["small"])
        label.pack(fill="x", padx=8, pady=(0, 3))
        label.hf_bar = bar

    def _right_pane(self, parent, scans, fonts) -> None:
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
        for i, cat in enumerate(cats):
            n = sum(1 for h in source if h.category == cat)
            item = tree.insert("", "end", values=(f"{marker_for(i)} {cat}", n))
            if self.app.selected_cat == cat:
                tree.selection_set(item)
        total = len(source)
        tree.insert("", "end", values=("合计", total))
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
        tk.Label(loc_head, text=header, bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        if self.app.selected_cat:
            ttk.Button(loc_head, text="看全部类别", command=lambda: self._clear_cat()).pack(side="right", padx=6)
        off = unchecked_count(scans)
        if off > 0 and not self.app.written:
            restore = tk.Frame(parent, bg="#fdf1e5")
            restore.pack(fill="x")
            ttk.Button(
                restore,
                text=MSG_RESTORE.format(n=off),
                command=self.app.restore_all_hits,
            ).pack(anchor="w", padx=8, pady=4)

        loc = ttk.Treeview(parent, columns=("on", "loc", "cat", "text"), show="headings", selectmode="browse")
        self.loc_tree = loc
        loc.heading("on", text="" if self.app.written else "替换")
        loc.heading("loc", text="位置")
        loc.heading("cat", text="类")
        loc.heading("text", text="内容")
        # Room for "第 501 页 · 第 1 行" (125px) and "PRJ-2026-017-S02" (124px).
        loc.column("on", width=32, minwidth=32, stretch=False, anchor="center")
        loc.column("loc", width=128, minwidth=126, stretch=False)
        loc.column("cat", width=28, minwidth=28, stretch=False)
        loc.column("text", width=126, minwidth=124, stretch=True)
        cat_index = {c: i for i, c in enumerate(cats)}
        unwritten_ids = set()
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
                loc.column("text", width=max(60, 126 - spare), minwidth=max(60, 124 - spare))
        tips: dict[str, str] = {}
        # Full text for each row, so a later resize can recut 「…」 from the
        # cell's real width. keep_tip: approximate OCR hits always have a tip.
        cells: dict[str, tuple[str, str, str, bool]] = {}
        sheet_mode = (
            current is not None
            and current.kind == KIND_SHEET
            and current.status != "fail"
            and bool(current.sheets)
        )
        if sheet_mode:
            tab = self.app.sheet_tab
            if tab < 0 or tab >= len(current.sheets):
                tab = 0
                self.app.sheet_tab = 0
            sheet_index = current.sheets[tab].index
            unwritten_file = any(hit.hit_id in unwritten_ids for hit in current.hits)
            for row in sheet_rows(current, sheet_index, self.app.selected_cat):
                mark = row.mark
                if self.app.written and mark == "☑":
                    mark = MSG_UNWRITTEN if unwritten_file else "✓"
                content = "▇▇▇▇" if self.app.hide_text and row.text else row.text
                cat_mark = marker_for(cat_index.get(row.category, 0)) if row.category else ""
                tip = f"{row.location}\n{content}".strip()
                cells[row.iid] = (row.location, content, tip, False)
                shown_loc = ellipsize(row.location, fonts["small"], int(loc.column("loc", "width")) - CELL_PAD)
                shown = ellipsize(content, fonts["small"], int(loc.column("text", "width")) - CELL_PAD)
                if shown_loc != row.location or shown != content:
                    tips[row.iid] = tip
                loc.insert(row.parent, "end", iid=row.iid, open=True, values=(mark, shown_loc, cat_mark, shown))
            self._select_sheet_hit(loc, current)
        else:
            for hit in hits:
                if self.app.written and hit.enabled and hit.hit_id in unwritten_ids:
                    mark = MSG_UNWRITTEN
                else:
                    mark = "✓" if self.app.written and hit.enabled else ("☑" if hit.enabled else "☐")
                content = "▇▇▇▇" if self.app.hide_text else hit.text
                if getattr(hit, "approx", False):
                    # OCR read a look-alike; show what it read so the user can judge.
                    # Screen only: nothing here is written to disk.
                    content = f"近似：读成 {content}" if not self.app.hide_text else f"近似 {content}"
                # #54 M1: a cell that does not fit ends in 「…」; the whole text is in
                # a hover/selection tip. Screen only: never written anywhere.
                # The cut is redone from the stretched column once the table is
                # laid out (#41): the configured width stays small.
                tip = f"{hit.location}\n{content}"
                iid = str(hit.hit_id)
                cells[iid] = (hit.location, content, tip, bool(getattr(hit, "approx", False)))
                shown_loc = ellipsize(hit.location, fonts["small"], int(loc.column("loc", "width")) - CELL_PAD)
                shown = ellipsize(content, fonts["small"], int(loc.column("text", "width")) - CELL_PAD)
                if shown_loc != hit.location or shown != content or getattr(hit, "approx", False):
                    tips[iid] = tip
                loc.insert(
                    "",
                    "end",
                    iid=str(hit.hit_id),
                    values=(mark, shown_loc, marker_for(cat_index.get(hit.category, 0)), shown),
                )
            if self.app.current_hit is not None and loc.exists(str(self.app.current_hit)):
                loc.selection_set(str(self.app.current_hit))
                loc.see(str(self.app.current_hit))
        loc.pack(fill="both", expand=True)
        self._fit_right_pane(parent, cat_box, tree, cat_scroll, loc, hf_rows)
        ellipsis_state = {"busy": False}

        def sync_ellipsis(_event=None) -> None:
            if ellipsis_state["busy"] or not loc.winfo_exists():
                return
            ellipsis_state["busy"] = True
            try:
                refresh_hit_ellipsis(loc, cells, fonts["small"], tips)
            finally:
                ellipsis_state["busy"] = False

        loc.bind("<Configure>", lambda _e: loc.after_idle(sync_ellipsis), add="+")
        loc.after_idle(sync_ellipsis)

        def on_loc_click(event):
            row = loc.identify_row(event.y)
            col = loc.identify_column(event.x)
            if not row:
                return
            if not row.isdigit():
                self._on_sheet_row(current, row, col)
                return
            hid = int(row)
            if col == "#1" and not self.app.written:
                self.app.toggle_hit(hid)
                self.refresh()
                return
            self.app.jump_to_hit(hid)
            self.refresh()

        loc.bind("<Button-1>", on_loc_click)

        def on_loc_motion(event):
            row = loc.identify_row(event.y)
            if row in tips:
                if getattr(self.app, "_loc_tip_row", None) != row:
                    self._show_loc_tip(loc, row, tips[row])
            else:
                self._hide_loc_tip()

        loc.bind("<Motion>", on_loc_motion)
        def on_loc_leave(_event):
            # s3: moving onto the tip itself keeps it; the tip closes on its own <Leave>.
            tip = getattr(self.app, "_loc_tip", None)
            if tip is not None and tip.winfo_exists():
                px, py = loc.winfo_pointerxy()
                if loc.winfo_containing(px, py) in (tip, *tip.winfo_children()):
                    return
            self._hide_loc_tip()

        loc.bind("<Leave>", on_loc_leave)
        scrolled = {"top": None}

        def on_yscroll(first, _last):
            # s2: any scroll (scrollbar drag, keys, yview_*) closes the tip.
            if scrolled["top"] is not None and first != scrolled["top"]:
                self._hide_loc_tip()
            scrolled["top"] = first
            # A row that was off-screen had no cell box; recut it once it shows.
            loc.after_idle(sync_ellipsis)

        loc.configure(yscrollcommand=on_yscroll)
        # Leaving the page or scrolling must not leave a tip floating (self-review).
        for seq in ("<Unmap>", "<Destroy>", "<MouseWheel>", "<Button-4>", "<Button-5>"):
            loc.bind(seq, lambda _e: self._hide_loc_tip(), add="+")
        tip_row = str(self.app.current_hit) if self.app.current_hit is not None else None
        if tip_row in tips:
            loc.after_idle(lambda: loc.winfo_exists() and self._show_loc_tip(loc, tip_row, tips[tip_row]))
        else:
            self._hide_loc_tip()

    def _show_loc_tip(self, loc, row: str, text: str) -> None:
        """Full location and content of one hit row, under that row. Screen only."""
        self._hide_loc_tip()
        tip = tk.Toplevel(loc)
        tip.withdraw()  # shown only once placed, so it never flashes at (0, 0)
        tip.overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(tip, text=text, bg="#1f2124", fg="#ffffff", font=self.app.fonts["small"], justify="left", padx=8, pady=4,
                 wraplength=400).pack()
        def on_tip_leave(_event):
            # Leave also fires on the label and when the tip is mapped; close only
            # when the pointer really is outside both the tip and the table.
            px, py = tip.winfo_pointerxy()
            under = tip.winfo_containing(px, py)
            if under is None or (under is not loc and under not in (tip, *tip.winfo_children())):
                self._hide_loc_tip()

        tip.bind("<Leave>", on_tip_leave)
        self.app._loc_tip = tip
        root = loc.winfo_toplevel()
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
            if not (tip.winfo_exists() and loc.winfo_exists()):
                return
            loc.update_idletasks()
            box = loc.bbox(row)
            if (not box or not loc.winfo_ismapped()) and tries < 20:
                # Right after a refresh the table is not laid out yet.
                tip.after(25, lambda: place(tries + 1))
                return
            box = box or (0, 0, 0, 0)
            pane = max(200, loc.winfo_width() or 360)
            for child in tip.winfo_children():
                try:
                    child.configure(wraplength=min(pane, root.winfo_width() - 40))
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

    def _hide_loc_tip(self) -> None:
        tip = getattr(self.app, "_loc_tip", None)
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass
        self.app._loc_tip = None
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
        state = {"busy": False, "hf": HF_FULL}
        hf_frames = {r.frame for r in hf_rows}

        def fit(_event=None) -> None:
            if state["busy"] or not parent.winfo_exists():
                return
            avail = parent.winfo_height()
            if avail < 50:
                return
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
                if rows < total_rows:
                    if not cat_scroll.winfo_ismapped():
                        cat_scroll.pack(side="right", fill="y", before=tree)
                    sel = tree.selection()
                    if sel:
                        tree.see(sel[0])
                elif cat_scroll.winfo_ismapped():
                    cat_scroll.pack_forget()
            finally:
                state["busy"] = False

        parent.bind("<Configure>", lambda _e: parent.after_idle(fit), add="+")
        parent.after_idle(fit)

    def _counts_toward_write(self, scan) -> bool:
        return counts_toward_write(scan, written=self.app.written, write_errors=self.app.write_errors)

    def _clear_cat(self) -> None:
        self.app.selected_cat = None
        self.refresh()

    def _foot(self, scans, fonts, all_fail, nohit_all) -> None:
        foot = tk.Frame(self.frame, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        foot.pack(side="bottom", fill="x")
        inner = tk.Frame(foot, bg=BG_SURFACE)
        inner.pack(fill="x", padx=12, pady=8)
        app = self.app
        enabled = writable_hit_total(scans, written=app.written, write_errors=app.write_errors)
        n_files = app.written_file_count()
        failures = app.write_failure_rows()
        n_failed = failed_file_count(scans, app.write_errors)
        path = app.output_label()
        has_partial = any(_has_skipped_images(s) for s in scans)
        if has_partial:
            _wrap_label(
                inner,
                _partial_batch_notice(scans, app) if app.written else f"⚠ {MSG_PARTIAL_IMAGES}。未检查的图片保留原样。",
                bg=BG_SURFACE, fg=WARN, font=fonts["small"],
            ).pack(side="top", fill="x", pady=(0, 4))
        if any(scan.kind == KIND_PDF for scan in scans):
            tk.Label(
                inner,
                text=MSG_PDF_WIDTH,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
                justify="left",
            ).pack(side="bottom", fill="x")
        buttons = tk.Frame(inner, bg=BG_SURFACE)
        buttons.pack(side="right")
        left = tk.Frame(inner, bg=BG_SURFACE)
        left.pack(side="left", fill="x", expand=True)
        if app.written and n_failed:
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
        if app.written and failures:
            ttk.Button(buttons, text="打开输出文件夹", style="Primary.TButton", command=app.open_output).pack(side="right")
            if any(not is_final_failure(reason) for _name, reason in failures):
                ttk.Button(buttons, text="重试失败的", command=lambda: app.write_files(retry=True)).pack(
                    side="right", padx=(0, 8)
                )
            ttk.Button(buttons, text="返回修改", command=app.back_to_rules).pack(side="right", padx=(0, 8))
            return
        if app.written:
            ttk.Button(buttons, text="打开输出文件夹", style="Primary.TButton", command=app.open_output).pack(side="right")
            ttk.Button(buttons, text="导出命中清单", command=app.export_hit_list).pack(side="right", padx=(0, 8))
            ttk.Button(buttons, text="改规则再出一份", command=app.back_to_rules).pack(side="right", padx=(0, 8))
            ttk.Button(buttons, text="返回修改", command=app.back_to_rules).pack(side="right", padx=(0, 8))
            return
        can_write = write_allowed(has_fresh_scans=bool(scans)) and (enabled > 0 or n_files > 0) and not all_fail
        ttk.Button(
            buttons,
            text=(
                f"写出 {n_files} 个文件（含部分脱敏）"
                if has_partial
                else f"写出 {n_files} 个脱敏文件（替换 {enabled} 处）"
            ),
            style="Primary.TButton",
            command=app.write_files,
            state=("normal" if can_write else "disabled"),
        ).pack(side="right")
        ttk.Button(
            buttons,
            text="导出命中清单",
            command=app.export_hit_list,
            state=("normal" if can_write else "disabled"),
        ).pack(side="right", padx=(0, 8))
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
    # Start narrow, as wraplength=40 did, so one long line cannot widen the column.
    label.configure(text="\n".join(wrap_lines(text, 40, measure)))
    state = {"width": None}

    def sync(_event=None) -> None:
        width = parent.winfo_width()
        if width <= 20:
            return
        target = max(40, width - _horizontal_chrome(label))
        if state["width"] == target:
            return
        state["width"] = target
        label.configure(text="\n".join(wrap_lines(text, target, measure)))

    parent.bind("<Configure>", sync, add="+")
    parent.after_idle(sync)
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
        try:
            total += 2 * int(float(label.cget(option)))
        except (tk.TclError, ValueError):
            pass
    return total


def _blocked_reason(scan) -> str:
    return str(getattr(scan, "blocked_reason", None) or "")


def _has_skipped_images(scan) -> bool:
    return scan.kind == KIND_PDF and bool(getattr(scan, "skipped_images", None))


def _partial_written(scan, app) -> bool:
    return bool(
        app.written
        and scan.will_write()
        and counts_toward_write(scan, written=app.written, write_errors=app.write_errors)
        and app.write_notes.get(str(scan.path)) != MSG_NO_HITS
    )


def _partial_file_notice(scan: FileScan, app) -> str:
    if not _has_skipped_images(scan) or scan.status == "fail":
        return ""
    written = _partial_written(scan, app)
    notice = partial_image_notice(scan.skipped_images, written=written)
    if not written and (app.written or not scan.will_write()):
        notice += " 这个文件未写出，原件不能当成脱敏件交出去。"
    return notice


def _partial_batch_notice(scans, app) -> str:
    partial = [s for s in scans if _has_skipped_images(s)]
    written = sum(1 for s in partial if _partial_written(s, app))
    text = f"⚠ 已写出 {app.written_file_count()} 个文件"
    if written:
        text += f"，其中 {written} 个{MSG_PARTIAL_IMAGES}。"
    else:
        text += f"。{MSG_PARTIAL_IMAGES}。"
    unwritten = len(partial) - written
    if unwritten:
        text += f"另有 {unwritten} 个图片未检查的文件未写出。"
    return text + "未检查的图片保留原样，具体位置见文件预览。"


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
    if scan.hits or _blocked_reason(scan) or _has_skipped_images(scan):
        return True
    return int(getattr(scan, "unlocated_count", 0) or 0) > 0


def _top_bucket(scan: FileScan, app) -> str:
    if scan.status == "fail" or app.write_errors.get(str(scan.path)):
        return "fail"
    if _blocked_reason(scan):
        return "unchecked"
    if _has_skipped_images(scan):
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
    short_count = 0
    blank_count = 0
    if scan.hits:
        replacements = app.ruleset.replacements()

        def label(category: str) -> str:
            custom = replacements.get(category)
            if isinstance(custom, str) and custom.strip():
                return custom
            return redaction_label(category)

        order = [rule.name for rule in app.ruleset.rules]
        short_count, blank_count = pdf_fit_counts(scan.enabled_hits, label, order)
    return fit_notice(short_count, blank_count, unlocated)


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
        or (_has_skipped_images(scan) and app.write_notes[key] != MSG_NO_HITS)
    )


# Treeview cell padding: 128px keeps 「第 501 页 · 第 1 行」 (about 120px) whole.
CELL_PAD = 6


def refresh_hit_ellipsis(tree, cells: dict, font, tips: dict[str, str]) -> None:
    """Recut each row from the column width Tk actually assigned.

    Insert time only knows the configured width. After a narrow window
    stretches the content column, that width is too small and a word that
    fits is still 「…」. The column width is the cell width (every row in the
    column is the same). ``cells`` maps the row id to
    ``(location, content, tip, keep_tip)``.
    """
    if not tree.winfo_exists() or not cells:
        return
    loc_w = int(tree.column("loc", "width")) - CELL_PAD
    text_w = int(tree.column("text", "width")) - CELL_PAD
    # Prefer a visible cell's box: it is the width the user sees.
    for iid in cells:
        if not tree.exists(iid):
            continue
        loc_box = tree.bbox(iid, "loc")
        text_box = tree.bbox(iid, "text")
        if loc_box and text_box and loc_box[2] > 1 and text_box[2] > 1:
            loc_w = int(loc_box[2]) - CELL_PAD
            text_w = int(text_box[2]) - CELL_PAD
            break
    for iid, (location, content, tip, keep_tip) in cells.items():
        if not tree.exists(iid):
            continue
        shown_loc = ellipsize(location, font, max(1, loc_w))
        shown = ellipsize(content, font, max(1, text_w))
        values = tree.item(iid, "values")
        if len(values) >= 4 and (values[1] != shown_loc or values[3] != shown):
            tree.item(iid, values=(values[0], shown_loc, values[2], shown))
        if shown_loc != location or shown != content or keep_tip:
            tips[iid] = tip
        else:
            tips.pop(iid, None)


def ellipsize(text: str, font, width: int) -> str:
    """``text`` cut to fit ``width`` pixels, ending in 「…」 when it was cut."""
    if font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid].rstrip() + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def _hf_only_line(app) -> str:
    return "无命中词，已删除页眉页脚并写出" if app.written else "无命中词，将删除页眉页脚并写出"


def _scan_status(scan: FileScan, app) -> tuple[str, str, str]:
    if scan.status == "fail":
        return "fail", "失败", "bad"
    if str(scan.path) in app.write_errors:
        return "nowrite", "没写出", "bad"
    if _has_skipped_images(scan):
        if _blocked_reason(scan):
            return "blocked", "没法检查", "warn"
        unlocated = int(getattr(scan, "unlocated_count", 0) or 0)
        if unlocated > 0:
            return "unlocated", f"{unlocated} 处无法定位", "warn"
        text = MSG_PARTIAL_IMAGES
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
        return "nohit", "无命中", "no"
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
        ttk.Button(row, text=label, style="Primary.TButton" if primary else "TButton", command=cmd).pack(
            side="left", padx=4
        )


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
