"""File step and rule step. The page frames are created once and only raised."""

from __future__ import annotations

from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk

from doc_redactor.backpath import (
    MSG_BACK_FILES,
    MSG_CANCEL,
    MSG_CANCEL_EXTRA,
    MSG_CLEAR_FILES,
    MSG_OUTPUT_PARENT,
    MSG_REMOVE_SELECTED,
    rescan_hint,
)
from doc_redactor.persist import MSG_FIRST, MSG_OUTPUT_REMEMBER
from doc_redactor.output_names import (
    MSG_PREFIX_HINT,
    NO_MATCH,
    classified_prefix,
    clip_prefix_for_export,
    compose_output_name,
    longest_export_reserved_len,
    sanitize_output_prefix,
)

try:
    from doc_redactor.output_names import preview_output_name as _preview_output_name
except ImportError:  # pragma: no cover - sibling branch before merge
    def _preview_output_name(
        prefix: str, *, sample_name: str = "示例文件.docx", label: str = NO_MATCH
    ) -> tuple[str, bool]:
        cleaned, _ = sanitize_output_prefix(prefix)
        sample = Path(sample_name)
        stem, suffix = sample.stem, sample.suffix
        full_prefix = classified_prefix(label, cleaned) if cleaned else f"【{label}】"
        clipped = clip_prefix_for_export(stem, suffix, full_prefix)
        was_clipped = bool(full_prefix) and clipped != full_prefix
        peer = longest_export_reserved_len(stem, suffix, partial=False)
        out = compose_output_name(stem, f".redacted{suffix}", full_prefix, peer_reserved_len=peer)
        return out, was_clipped
from doc_redactor.ruleset import (
    CAP_WORDLIST,
    READY_EMPTY,
    READY_OK,
    READY_SAMPLE,
    rule_capability,
    rule_readiness,
    scan_readiness_issues,
)
from doc_redactor.gui.steps import StepBar
from doc_redactor.gui import hf_text
from doc_redactor.gui.theme import (
    action_footer,
    BAD,
    BADGE_BUILTIN_BG,
    BADGE_BUILTIN_FG,
    BADGE_CUSTOM_BG,
    BADGE_CUSTOM_FG,
    BADGE_WARN_BG,
    BADGE_WARN_FG,
    BADGE_WORDLIST_BG,
    BADGE_WORDLIST_FG,
    BG_INSET,
    BG_PAGE,
    BG_SURFACE,
    BD,
    INK,
    INK2,
    LINE2,
    MUTED,
    PLACE,
    PRIMARY,
    WARN,
    WARN_BG,
    status_style,
)

try:
    from doc_redactor.gui.theme import save_failed_banner
except ImportError:  # pragma: no cover - sibling branch before merge
    def save_failed_banner(parent, app):  # type: ignore[misc]
        return None

_STATUS_TAG = {
    "pending": "wait",
    "running": "run",
    "scanned": "ok",
    "fail": "bad",
    "cancelled": "cx",
}

_DEMO_OUTPUT_DIR = r"D:\脱敏输出"
_STALE_HINT_PREFIXES = ("规则改过了", "文件列表改过了", "文件和规则改过了")


def _compute_rescan_hint(app) -> str | None:
    diff_fn = getattr(app, "signature_diff_flags", None)
    files_changed, rules_changed = diff_fn() if callable(diff_fn) else (None, None)
    try:
        return rescan_hint(
            from_result=app.from_result,
            cancelled=app.cancelled,
            signature_matches=app.signature_matches_memory(),
            unchecked=app.remembered_unchecks(),
            files_changed=files_changed,
            rules_changed=rules_changed,
        )
    except TypeError:
        return rescan_hint(
            from_result=app.from_result,
            cancelled=app.cancelled,
            signature_matches=app.signature_matches_memory(),
            unchecked=app.remembered_unchecks(),
        )


def _is_stale_hint(hint: str) -> bool:
    return hint.startswith(_STALE_HINT_PREFIXES)


class MainView:
    def __init__(self, app) -> None:
        self.app = app
        self.frame = ttk.Frame(app.container)
        self._rules_scroll_top = 0.0
        self._file_tree_scroll_top = 0.0
        self._file_tree_row_count = 0
        self._rule_files_scroll_top = 0.0
        self._rule_files_row_count = 0
        self._output_trace_id: str | None = None
        self._prefix_trace_id: str | None = None
        self._file_query: str = ""
        self._file_query_var: tk.StringVar | None = None
        self._file_query_trace_id: str | None = None
        self._readiness_expanded: bool = False

        # Step 1 widget refs for in-place updates (PERF-02, UX-02, UX-11, REL-10).
        self._file_tree: ttk.Treeview | None = None
        self._file_tree_scroll: ttk.Scrollbar | None = None
        self._file_tree_host: tk.Frame | None = None
        self._file_tree_visible_indices: list[int] = []
        self._file_tree_total_count: int = 0
        self._file_search_entry: tk.Entry | None = None
        self._file_search_placeholder: tk.Label | None = None
        self._file_search_clear_btn: ttk.Button | None = None
        self._file_empty_filter_frame: tk.Frame | None = None
        self._file_bar: tk.Frame | None = None
        self._file_count_lbl: tk.Label | None = None
        self._rm_sel_btn: ttk.Button | None = None
        self._output_entry: tk.Entry | None = None
        self._output_err_lbl: tk.Label | None = None
        self._prefix_hint_lbl: tk.Label | None = None
        self._next_btn: ttk.Button | None = None

        # Step 2 widget refs for in-place updates (PERF-02, UX-05, UX-12).
        self._rule_files_tree: ttk.Treeview | None = None
        self._rule_files_scroll: ttk.Scrollbar | None = None
        self._rule_files_rendered_status: list[str] = []
        self._rules_canvas: tk.Canvas | None = None
        self._rule_list_body: tk.Frame | None = None
        self._rules_pane_parent: tk.Frame | None = None
        self._rules_foot: tk.Frame | None = None
        self._scroll_host: tk.Frame | None = None
        self._readiness_frame: tk.Frame | None = None
        self._readiness_title_lbl: tk.Label | None = None
        self._readiness_detail_lbl: tk.Label | None = None
        self._readiness_btn: ttk.Button | None = None
        self._rule_vars: dict[int, tk.BooleanVar] = {}
        self._rule_badge_widgets: dict[int, tuple[tk.Label, str]] = {}
        self._rules_count_lbl: tk.Label | None = None
        self._scan_status_lbl: tk.Label | None = None
        self._scan_progress_bar: ttk.Progressbar | None = None
        self._scan_btn: ttk.Button | None = None
        self._scan_inner: tk.Frame | None = None
        self._scan_row: tk.Frame | None = None
        self._back_files_lbl: tk.Label | None = None
        self._no_rules_hint_lbl: tk.Label | None = None
        self._rescan_hint_lbl: tk.Label | None = None
        self._hf_var: tk.BooleanVar | None = None
        self._water_var: tk.BooleanVar | None = None

        # These two frames stay for the life of the window. Going back raises
        # one of them; it does not destroy the page or the files and rules on it.
        self.file_page = tk.Frame(self.frame, bg=BG_PAGE)
        self.rule_page = tk.Frame(self.frame, bg=BG_PAGE)
        self.file_page.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.rule_page.place(relx=0, rely=0, relwidth=1, relheight=1)

    def present(self) -> None:
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self._detach_output_trace()
        self._detach_prefix_trace()
        self._detach_file_query_trace()
        self.frame.pack_forget()

    def _detach_output_trace(self) -> None:
        if self._output_trace_id is not None:
            try:
                self.app.output_var.trace_remove("write", self._output_trace_id)
            except tk.TclError:
                pass
            self._output_trace_id = None

    def _detach_prefix_trace(self) -> None:
        if self._prefix_trace_id is not None:
            try:
                self.app.output_prefix_var.trace_remove("write", self._prefix_trace_id)
            except tk.TclError:
                pass
            self._prefix_trace_id = None

    def _detach_file_query_trace(self) -> None:
        if self._file_query_trace_id is not None and self._file_query_var is not None:
            try:
                self._file_query_var.trace_remove("write", self._file_query_trace_id)
            except tk.TclError:
                pass
        self._file_query_trace_id = None

    def _clear_file_refs(self) -> None:
        self._detach_output_trace()
        self._detach_prefix_trace()
        self._detach_file_query_trace()
        self._file_query_var = None
        self._file_tree = None
        self._file_tree_scroll = None
        self._file_tree_host = None
        self._file_tree_visible_indices = []
        self._file_tree_total_count = 0
        self._file_search_entry = None
        self._file_search_placeholder = None
        self._file_search_clear_btn = None
        self._file_empty_filter_frame = None
        self._file_bar = None
        self._file_count_lbl = None
        self._rm_sel_btn = None
        self._output_entry = None
        self._output_err_lbl = None
        self._prefix_hint_lbl = None
        self._next_btn = None

    def _clear_rule_refs(self) -> None:
        self._rule_files_tree = None
        self._rule_files_scroll = None
        self._rule_files_rendered_status = []
        self._rules_canvas = None
        self._rule_list_body = None
        self._rules_pane_parent = None
        self._rules_foot = None
        self._scroll_host = None
        self._readiness_frame = None
        self._readiness_title_lbl = None
        self._readiness_detail_lbl = None
        self._readiness_btn = None
        self._rule_vars = {}
        self._rule_badge_widgets = {}
        self._rules_count_lbl = None
        self._scan_status_lbl = None
        self._scan_progress_bar = None
        self._scan_btn = None
        self._scan_inner = None
        self._scan_row = None
        self._back_files_lbl = None
        self._no_rules_hint_lbl = None
        self._rescan_hint_lbl = None
        self._hf_var = None
        self._water_var = None

    def refresh(self) -> None:
        app = self.app
        app.drop_step_tip()
        use_rules = app.main_step == 1 or app.running or app.cancelled
        if use_rules:
            self._detach_output_trace()
            self._detach_prefix_trace()
            self._detach_file_query_trace()
            if self._rule_files_tree is not None and self._rule_files_tree.winfo_exists():
                try:
                    self._rule_files_scroll_top = float(self._rule_files_tree.yview()[0])
                    self._rule_files_row_count = len(self._rule_files_tree.get_children())
                except tk.TclError:
                    self._rule_files_scroll_top = 0.0
                    self._rule_files_row_count = 0
            if self._rules_canvas is not None and self._rules_canvas.winfo_exists():
                try:
                    self._rules_scroll_top = float(self._rules_canvas.yview()[0])
                except tk.TclError:
                    pass
            self._file_tree_scroll_top = 0.0
            self._file_tree_row_count = 0
        else:
            if self._file_tree is not None and self._file_tree.winfo_exists():
                try:
                    self._file_tree_scroll_top = float(self._file_tree.yview()[0])
                    self._file_tree_row_count = len(self._file_tree.get_children())
                except tk.TclError:
                    self._file_tree_scroll_top = 0.0
                    self._file_tree_row_count = 0
            self._rules_scroll_top = 0.0
            self._rule_files_scroll_top = 0.0
            self._rule_files_row_count = 0

        page = self.rule_page if use_rules else self.file_page
        for child in page.winfo_children():
            child.destroy()
        if use_rules:
            self._clear_rule_refs()
            self._build_rules(page)
            self.rule_page.tkraise()
        else:
            self._clear_file_refs()
            self._build_files(page)
            self.file_page.tkraise()

    def update_output_error(self) -> bool:
        """Update Step 1 output validation feedback in place without dropping focus."""
        app = self.app
        if app.screen != "main" or app.main_step != 0 or app.running or app.cancelled:
            return False
        if (
            self._output_entry is None
            or self._output_err_lbl is None
            or self._next_btn is None
            or not self._output_entry.winfo_exists()
            or not self._output_err_lbl.winfo_exists()
            or not self._next_btn.winfo_exists()
        ):
            return False
        has_err = bool(app.output_error)
        border = BAD if has_err else BD
        self._output_entry.configure(highlightbackground=border, highlightcolor=border)
        if has_err:
            self._output_err_lbl.configure(text=app.output_error, fg=BAD)
        else:
            self._output_err_lbl.configure(text=MSG_OUTPUT_PARENT + MSG_OUTPUT_REMEMBER, fg=INK2)
        can_next = bool(app.files) and not has_err
        self._next_btn.configure(state=("normal" if can_next else "disabled"))
        return True

    def update_file_selection(self) -> bool:
        """Update Step 1 file checkboxes and remove-selected button in place."""
        app = self.app
        if app.screen != "main" or app.main_step != 0 or app.running or app.cancelled:
            return False
        if (
            self._file_tree is None
            or self._file_bar is None
            or not self._file_tree.winfo_exists()
            or not self._file_bar.winfo_exists()
        ):
            return False
        tree = self._file_tree
        if self._file_tree_total_count != len(app.files):
            return False
        visible_iids = tree.get_children()
        if len(visible_iids) != len(self._file_tree_visible_indices):
            return False
        for iid, index in zip(visible_iids, self._file_tree_visible_indices):
            if iid != str(index) or index >= len(app.files):
                return False
            path = app.files[index]
            mark = "☑" if str(path) in app.file_selected else "☐"
            if tree.set(iid, "pick") != mark:
                tree.set(iid, "pick", mark)
        selected = len(app.file_selected)
        if selected:
            label = MSG_REMOVE_SELECTED.format(n=selected)
            if self._rm_sel_btn is not None and self._rm_sel_btn.winfo_exists():
                self._rm_sel_btn.configure(text=label)
                if not self._rm_sel_btn.winfo_manager():
                    self._rm_sel_btn.pack(side="right", padx=(0, 8), pady=4)
            else:
                self._rm_sel_btn = ttk.Button(
                    self._file_bar,
                    text=label,
                    command=app.remove_selected_files,
                )
                self._rm_sel_btn.pack(side="right", padx=(0, 8), pady=4)
        elif self._rm_sel_btn is not None:
            try:
                self._rm_sel_btn.destroy()
            except tk.TclError:
                pass
            self._rm_sel_btn = None
        return True

    def update_rule_toggles(self) -> bool:
        """Update Step 2 rule checkboxes, counts, action state, and readiness banner in place."""
        app = self.app
        if app.screen != "main" or app.main_step != 1 or app.running:
            return False
        if (
            self._rules_canvas is None
            or self._rule_list_body is None
            or self._rules_count_lbl is None
            or self._scan_btn is None
            or not self._rules_canvas.winfo_exists()
            or not self._rule_list_body.winfo_exists()
            or not self._rules_count_lbl.winfo_exists()
            or not self._scan_btn.winfo_exists()
        ):
            return False
        if len(self._rule_vars) != len(app.ruleset.rules):
            return False

        for index, rule in enumerate(app.ruleset.rules):
            var = self._rule_vars.get(index)
            if var is None:
                return False
            if bool(var.get()) != bool(rule.enabled):
                var.set(bool(rule.enabled))
            badge_info = self._rule_badge_widgets.get(index)
            if badge_info is not None:
                badge_lbl, readiness_state = badge_info
                if badge_lbl.winfo_exists():
                    bg, fg = _wordlist_badge_colors(readiness_state, rule.enabled)
                    badge_lbl.configure(bg=bg, fg=fg)
        if self._hf_var is not None and bool(self._hf_var.get()) != bool(app.remove_hf):
            self._hf_var.set(bool(app.remove_hf))
        if self._water_var is not None and bool(self._water_var.get()) != bool(app.add_watermark):
            self._water_var.set(bool(app.add_watermark))

        from doc_redactor.gui.result_view import wrap_lines  # noqa: PLC0415 - avoids an import cycle

        measure_small = app.fonts["small"].measure
        enabled_count = len(app.ruleset.enabled_rules())
        summary_text = f"已选 {enabled_count} 类。命中文字按规则替换，PDF 位置窄时会先缩小或换成短码，图片用白色遮盖。"
        wrap_w = 264
        try:
            parent_w = self._rules_count_lbl.master.winfo_width()
            if parent_w > 228:
                wrap_w = max(220, parent_w - 8)
        except tk.TclError:
            pass
        self._rules_count_lbl.configure(text="\n".join(wrap_lines(summary_text, wrap_w, measure_small)))
        self._rules_count_lbl.logical_text = summary_text

        can_go = bool(app.files) and enabled_count > 0 and not app.output_error
        self._scan_btn.configure(state=("normal" if can_go else "disabled"))

        if enabled_count == 0:
            if (
                (self._no_rules_hint_lbl is None or not self._no_rules_hint_lbl.winfo_exists())
                and self._scan_row is not None
                and self._scan_row.winfo_exists()
            ):
                lbl = tk.Label(
                    self._scan_row,
                    text="至少选一类规则",
                    bg=BG_SURFACE,
                    fg=INK2,
                    font=app.fonts["small"],
                )
                if self._back_files_lbl is not None and self._back_files_lbl.winfo_exists():
                    lbl.pack(side="left", padx=8, before=self._back_files_lbl)
                else:
                    lbl.pack(side="left", padx=8)
                self._no_rules_hint_lbl = lbl
        elif self._no_rules_hint_lbl is not None:
            try:
                self._no_rules_hint_lbl.destroy()
            except tk.TclError:
                pass
            self._no_rules_hint_lbl = None

        hint = _compute_rescan_hint(app)
        if hint and self._scan_inner is not None and self._scan_inner.winfo_exists():
            stale = _is_stale_hint(hint)
            color = WARN if stale else INK2
            prefix = "⚠ " if stale else ""
            if self._rescan_hint_lbl is not None and self._rescan_hint_lbl.winfo_exists():
                self._rescan_hint_lbl.configure(text=prefix + hint, fg=color)
            else:
                self._rescan_hint_lbl = tk.Label(
                    self._scan_inner,
                    text=prefix + hint,
                    bg=BG_SURFACE,
                    fg=color,
                    font=app.fonts["small"],
                    anchor="w",
                    justify="left",
                )
                self._rescan_hint_lbl.pack(fill="x", pady=(4, 0))
        elif self._rescan_hint_lbl is not None:
            try:
                self._rescan_hint_lbl.destroy()
            except tk.TclError:
                pass
            self._rescan_hint_lbl = None

        self._sync_readiness_banner()
        return True

    def update_scan_progress(self) -> bool:
        """Update Step 2 scan status cells and progress bar in place while scanning."""
        app = self.app
        if not app.running or app.screen != "main":
            return False
        if not getattr(app, "scan_progress_visible", True):
            return True
        if (
            self._rule_files_tree is None
            or self._scan_progress_bar is None
            or self._scan_status_lbl is None
            or not self._rule_files_tree.winfo_exists()
            or not self._scan_progress_bar.winfo_exists()
            or not self._scan_status_lbl.winfo_exists()
        ):
            return False
        tree = self._rule_files_tree
        file_count = len(app.files)
        if len(tree.get_children()) != file_count:
            return False
        if len(self._rule_files_rendered_status) < file_count:
            self._rule_files_rendered_status.extend(
                [""] * (file_count - len(self._rule_files_rendered_status))
            )
        statuses = app.file_status
        for index in range(file_count):
            state = statuses[index] if index < len(statuses) else "pending"
            if self._rule_files_rendered_status[index] == state:
                continue
            iid = str(index)
            if not tree.exists(iid):
                return False
            icon, text, _color = status_style(state)
            tag = _STATUS_TAG.get(state, "wait")
            tree.set(iid, "status", f"{icon} {text}")
            tree.item(iid, tags=(tag,))
            self._rule_files_rendered_status[index] = state
        n = file_count or 1
        done = sum(1 for state in statuses[:file_count] if state in {"scanned", "fail"})
        status_text = _scan_status_text(app)
        self._scan_progress_bar.configure(maximum=n, value=min(done, n))
        self._scan_status_lbl.configure(text=status_text)
        self._scan_status_lbl.logical_text = status_text
        return True

    def _head(self, parent) -> None:
        head = tk.Frame(parent, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        head.pack(fill="x")
        StepBar(head, self.app).frame.pack(fill="x", padx=12, pady=(8, 8))
        # A pinned tip is a separate window under the step label. Leave room so
        # it does not cover the file list title in the screenshot.
        if getattr(self.app, "pin_step_tip", None) is not None:
            tk.Frame(head, height=26, bg=BG_SURFACE).pack(fill="x")

    def _file_add_notice_bar(self, parent, fonts) -> None:
        notice = getattr(self.app, "file_add_notice", None)
        if not notice:
            return
        tone, text = notice
        if tone == "warn":
            bg, fg, border, icon = WARN_BG, WARN, "#f0c89c", "⚠ "
        else:
            bg, fg, border, icon = BG_INSET, INK, LINE2, "ⓘ "
        bar = tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=border)
        bar.pack(fill="x")
        inner = tk.Frame(bar, bg=bg)
        inner.pack(fill="x", padx=12, pady=6)
        dismiss_cmd = getattr(self.app, "dismiss_file_add_notice", None)
        btn = ttk.Button(
            inner,
            text="知道了",
            command=dismiss_cmd if dismiss_cmd is not None else self.app.refresh,
        )
        btn.pack(side="right", padx=(8, 0))
        display = icon + text
        lbl = tk.Label(
            inner,
            text=display,
            bg=bg,
            fg=fg,
            font=fonts["small"],
            anchor="w",
            justify="left",
            wraplength=640,
        )
        lbl.logical_text = display
        lbl.pack(side="left", fill="x", expand=True)

        def sync_wrap(event, label=lbl, button=btn) -> None:
            avail = max(180, event.width - button.winfo_reqwidth() - 16)
            if int(float(label.cget("wraplength") or 0)) != avail:
                label.configure(wraplength=avail)

        inner.bind("<Configure>", sync_wrap)

    def _build_files(self, parent) -> None:
        app = self.app
        fonts = app.fonts
        self._head(parent)
        save_failed_banner(parent, app)
        if app.first_run_hint:
            bar = tk.Frame(parent, bg=BG_INSET, highlightthickness=1, highlightbackground=LINE2)
            bar.pack(fill="x")
            inner = tk.Frame(bar, bg=BG_INSET)
            inner.pack(fill="x", padx=12, pady=6)
            tk.Label(
                inner,
                text="ⓘ " + MSG_FIRST,
                bg=BG_INSET,
                fg=INK,
                font=fonts["small"],
                anchor="w",
            ).pack(side="left")
            ttk.Button(inner, text="知道了", command=app.dismiss_first_run).pack(side="right")
        self._file_add_notice_bar(parent, fonts)
        body = tk.Frame(parent, bg=BG_PAGE)
        pane = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)
        if not app.files:
            self._file_query = ""
            self._empty_drop(pane, fonts)
        else:
            self._file_picker(pane, fonts)
        self._file_foot(parent, fonts)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        if (
            self._file_tree is not None
            and self._file_tree_scroll_top > 0.0
            and len(self._file_tree.get_children()) == self._file_tree_row_count
        ):
            tree = self._file_tree
            pos = self._file_tree_scroll_top
            tree.update_idletasks()
            tree.yview_moveto(pos)
            tree.after_idle(lambda t=tree, p=pos: _restore_tree_yview(t, p))

    def _empty_drop(self, parent, fonts) -> None:
        wrap = tk.Frame(parent, bg=BG_INSET, highlightthickness=1, highlightbackground=LINE2)
        wrap.pack(fill="both", expand=True, padx=8, pady=8)
        inner = tk.Frame(wrap, bg=BG_INSET)
        inner.place(relx=0.5, rely=0.5, anchor="center")
        bg_widgets: list[tk.Widget] = [inner]
        icon_lbl = tk.Label(inner, text="⤓", bg=BG_INSET, fg=MUTED, font=self.app.fonts["title"])
        icon_lbl.pack()
        title_lbl = tk.Label(inner, text="把要脱敏的文件拖到这里", bg=BG_INSET, fg=INK, font=fonts["title"])
        title_lbl.pack(pady=(8, 4))
        hint = (
            "支持 Word（.docx）、PDF、图片（.png .jpg .jpeg）和表格（.xlsx .xls .csv）。可以一次放很多个，也可以放整个文件夹。"
            if self.app.dnd_ok
            else "未装上拖入支持，请点「选择文件…」。支持 Word（.docx）、PDF、图片（.png .jpg .jpeg）和表格（.xlsx .xls .csv）。"
        )
        hint_lbl = tk.Label(
            inner,
            text=hint,
            bg=BG_INSET,
            fg=INK2,
            font=fonts["small"],
            wraplength=480,
            justify="center",
        )
        hint_lbl.pack()
        row = tk.Frame(inner, bg=BG_INSET)
        row.pack(pady=10)
        bg_widgets.extend([icon_lbl, title_lbl, hint_lbl, row])
        ttk.Button(row, text="选择文件…", style="Primary.TButton", command=self.app.browse_files).pack(side="left", padx=4)
        ttk.Button(row, text="选择文件夹…", command=self.app.browse_folder).pack(side="left", padx=4)
        if not self.app.dnd_ok:
            no_dnd_lbl = tk.Label(
                inner,
                text="当前环境没有拖入，只能用上面的按钮。",
                bg=BG_INSET,
                fg=INK2,
                font=fonts["small"],
            )
            no_dnd_lbl.pack()
            bg_widgets.append(no_dnd_lbl)
        if self.app.dnd_ok:
            def _set_drag_highlight(active: bool) -> None:
                if not wrap.winfo_exists():
                    return
                bg = BADGE_BUILTIN_BG if active else BG_INSET
                border = PRIMARY if active else LINE2
                thickness = 2 if active else 1
                try:
                    wrap.configure(
                        highlightthickness=thickness,
                        highlightbackground=border,
                        highlightcolor=border,
                        bg=bg,
                    )
                    for widget in bg_widgets:
                        if widget.winfo_exists():
                            widget.configure(bg=bg)
                except tk.TclError:
                    pass

            def on_drag_enter(_event=None) -> None:
                _set_drag_highlight(True)

            def on_drag_leave(_event=None) -> None:
                _set_drag_highlight(False)

            try:
                self.app.bind_drop(wrap, on_drag_enter=on_drag_enter, on_drag_leave=on_drag_leave)
            except TypeError:
                self.app.bind_drop(wrap)

    def _file_picker(self, parent, fonts) -> None:
        app = self.app
        bar = tk.Frame(parent, bg=BG_INSET)
        bar.pack(fill="x")
        self._file_bar = bar
        self._file_count_lbl = tk.Label(bar, text=f"已添加 {len(app.files)} 个文件", bg=BG_INSET, fg=INK, font=fonts["small"])
        self._file_count_lbl.pack(side="left", padx=10, pady=5)
        ttk.Button(bar, text="清空", command=app.clear_files).pack(side="right", padx=8, pady=4)
        ttk.Button(bar, text="添加文件…", command=app.browse_files).pack(side="right", pady=4)
        selected = len(app.file_selected)
        if selected:
            self._rm_sel_btn = ttk.Button(
                bar,
                text=MSG_REMOVE_SELECTED.format(n=selected),
                command=app.remove_selected_files,
            )
            self._rm_sel_btn.pack(side="right", padx=(0, 8), pady=4)
        else:
            self._rm_sel_btn = None

        if len(app.files) >= 8 or self._file_query:
            search_bar = tk.Frame(parent, bg=BG_INSET)
            search_bar.pack(fill="x", padx=0, pady=0)
            tk.Frame(search_bar, bg=LINE2, height=1).pack(fill="x")
            search_inner = tk.Frame(search_bar, bg=BG_INSET)
            search_inner.pack(fill="x", padx=10, pady=(4, 5))
            query_var = tk.StringVar(value=self._file_query)
            self._file_query_var = query_var
            entry = tk.Entry(
                search_inner,
                textvariable=query_var,
                font=fonts["small"],
                relief="solid",
                bd=1,
                highlightthickness=1,
                highlightbackground=BD,
                highlightcolor=BD,
                bg=BG_SURFACE,
                fg=INK,
            )
            entry.pack(side="left", fill="x", expand=True)
            self._file_search_entry = entry

            placeholder = tk.Label(
                search_inner,
                text="筛选文件名…",
                bg=BG_SURFACE,
                fg=PLACE,
                font=fonts["small"],
                cursor="xterm",
            )
            placeholder.bind("<Button-1>", lambda _e, w=entry: w.focus_set())
            self._file_search_placeholder = placeholder

            clear_btn = ttk.Button(
                search_inner,
                text="清空筛选",
                width=0,
                command=self._clear_file_filter,
            )
            self._file_search_clear_btn = clear_btn

            def on_query_change(*_args) -> None:
                if self._file_query_var is None:
                    return
                self._file_query = self._file_query_var.get()
                self._sync_file_search_chrome()
                self._apply_file_filter()

            self._detach_file_query_trace()
            self._file_query_trace_id = query_var.trace_add("write", on_query_change)
            entry.bind("<Escape>", lambda _e: self._clear_file_filter())

        tree_host = tk.Frame(parent, bg=BG_SURFACE)
        tree_host.pack(fill="both", expand=True)
        self._file_tree_host = tree_host

        columns = ("pick", "name", "type", "size", "act")
        tree = ttk.Treeview(tree_host, columns=columns, show="headings", selectmode="browse")
        tree.heading("pick", text="选")
        tree.heading("name", text="文件名")
        tree.heading("type", text="类型")
        tree.heading("size", text="大小")
        tree.heading("act", text="操作")
        tree.column("pick", width=36, stretch=False, anchor="center")
        tree.column("name", width=280, stretch=True)
        tree.column("type", width=70, stretch=False)
        tree.column("size", width=80, stretch=False, anchor="e")
        tree.column("act", width=64, stretch=False, anchor="center")

        sb = ttk.Scrollbar(tree_host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        self._file_tree = tree
        self._file_tree_scroll = sb
        self._file_tree_total_count = len(app.files)

        self._sync_file_search_chrome()
        self._apply_file_filter()

        press_target: dict[str, tuple[str, str, str] | None] = {"cell": None}

        def on_press(event):
            region = tree.identify_region(event.x, event.y)
            row = tree.identify_row(event.y)
            col = tree.identify_column(event.x)
            if region == "heading" and col == "#1":
                press_target["cell"] = ("heading", "", "#1")
            elif region in {"cell", "tree"} and row and col in {"#1", "#5"}:
                press_target["cell"] = ("cell", row, col)
            else:
                press_target["cell"] = None

        def on_release(event):
            started = press_target["cell"]
            press_target["cell"] = None
            if started is None:
                return
            region = tree.identify_region(event.x, event.y)
            row = tree.identify_row(event.y)
            col = tree.identify_column(event.x)
            kind, start_row, start_col = started
            if kind == "heading":
                if region == "heading" and col == "#1":
                    self._toggle_select_all_visible()
                return
            if region in {"cell", "tree"} and row == start_row and col == start_col:
                try:
                    index = int(row)
                except ValueError:
                    return
                if 0 <= index < len(app.files):
                    if col == "#1":
                        app.toggle_file_selected(app.files[index])
                    elif col == "#5":
                        app.remove_paths({str(app.files[index])})

        tree.bind("<ButtonPress-1>", on_press)
        tree.bind("<ButtonRelease-1>", on_release)
        if app.dnd_ok:
            app.bind_drop(tree)
        hint = tk.Frame(parent, bg=BG_INSET)
        hint.pack(fill="x")
        tk.Label(
            hint,
            text=MSG_CLEAR_FILES.format(n=len(app.files)),
            bg=BG_INSET,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
            justify="left",
        ).pack(fill="x", padx=10, pady=6)

    def _sync_file_search_chrome(self) -> None:
        entry = self._file_search_entry
        placeholder = self._file_search_placeholder
        clear_btn = self._file_search_clear_btn
        has_text = bool(self._file_query)
        if placeholder is not None and placeholder.winfo_exists() and entry is not None and entry.winfo_exists():
            if has_text:
                placeholder.place_forget()
            else:
                placeholder.place(in_=entry, relx=0.0, rely=0.5, x=6, anchor="w")
        if clear_btn is not None and clear_btn.winfo_exists():
            if has_text:
                if not clear_btn.winfo_manager():
                    clear_btn.pack(side="right", padx=(8, 0))
            else:
                clear_btn.pack_forget()

    def _clear_file_filter(self) -> None:
        self._file_query = ""
        if self._file_query_var is not None:
            if self._file_query_var.get() != "":
                self._file_query_var.set("")
                return
        self._sync_file_search_chrome()
        self._apply_file_filter()

    def _apply_file_filter(self) -> None:
        app = self.app
        tree = self._file_tree
        if tree is None or not tree.winfo_exists():
            return
        query = self._file_query.strip().lower()
        for iid in tree.get_children():
            tree.delete(iid)
        visible: list[int] = []
        for index, path in enumerate(app.files):
            if query and query not in path.name.lower():
                continue
            size = app.file_sizes[index] if index < len(app.file_sizes) else ""
            mark = "☑" if str(path) in app.file_selected else "☐"
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(mark, path.name, _type_label(path.suffix), size, "移除"),
            )
            visible.append(index)
        self._file_tree_visible_indices = visible
        self._file_tree_total_count = len(app.files)
        if self._file_count_lbl is not None and self._file_count_lbl.winfo_exists():
            if query:
                self._file_count_lbl.configure(
                    text=f"已添加 {len(app.files)} 个文件（显示 {len(visible)} 个）"
                )
            else:
                self._file_count_lbl.configure(text=f"已添加 {len(app.files)} 个文件")

        if self._file_empty_filter_frame is not None:
            try:
                self._file_empty_filter_frame.destroy()
            except tk.TclError:
                pass
            self._file_empty_filter_frame = None

        if query and not visible and self._file_tree_host is not None and self._file_tree_host.winfo_exists():
            empty = tk.Frame(self._file_tree_host, bg=BG_SURFACE)
            empty.place(in_=tree, relx=0.5, rely=0.5, anchor="center")
            tk.Label(
                empty,
                text=f"没有文件名包含「{self._file_query.strip()}」的文件",
                bg=BG_SURFACE,
                fg=INK2,
                font=app.fonts["small"],
            ).pack(pady=(0, 6))
            ttk.Button(
                empty,
                text="清空筛选",
                command=self._clear_file_filter,
            ).pack()
            self._file_empty_filter_frame = empty

    def _toggle_select_all_visible(self) -> None:
        app = self.app
        if app.running or getattr(app, "writing", False):
            return
        visible_paths = [
            str(app.files[idx])
            for idx in self._file_tree_visible_indices
            if 0 <= idx < len(app.files)
        ]
        if not visible_paths:
            return
        all_selected = all(key in app.file_selected for key in visible_paths)
        if all_selected:
            app.file_selected.difference_update(visible_paths)
        else:
            app.file_selected.update(visible_paths)
        if not self.update_file_selection():
            app.refresh()

    def _file_foot(self, parent, fonts) -> None:
        app = self.app
        left, actions = action_footer(parent)
        if not app.files:
            tk.Label(actions, text="先添加文件", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(anchor="e", pady=(0, 4))
        can_next = bool(app.files) and not app.output_error
        next_btn = ttk.Button(
            actions,
            text="下一步：选规则",
            style="Primary.TButton",
            command=app.go_rules_step,
            state=("normal" if can_next else "disabled"),
        )
        next_btn.pack(anchor="e")
        self._next_btn = next_btn

        row = tk.Frame(left, bg=BG_SURFACE)
        row.pack(fill="x")
        tk.Label(row, text="输出到", bg=BG_SURFACE, fg=INK2, font=fonts["small"], width=8, anchor="w").pack(side="left")
        entry = tk.Entry(
            row,
            textvariable=app.output_var,
            font=fonts["mono_font"],
            relief="solid",
            bd=1,
            highlightthickness=1,
            highlightbackground=BAD if app.output_error else BD,
            highlightcolor=BAD if app.output_error else BD,
        )
        entry.pack(side="left", fill="x", expand=True, padx=8)
        self._output_entry = entry

        def on_output_var_write(*_args) -> None:
            if self._output_entry is None or not self._output_entry.winfo_exists():
                return
            if app.shoot and app.output_var.get() == _DEMO_OUTPUT_DIR:
                return
            if hasattr(app, "schedule_output_check"):
                app.schedule_output_check()

        def on_output_commit(_event=None) -> None:
            if app.shoot and app.output_var.get() == _DEMO_OUTPUT_DIR:
                return
            if hasattr(app, "validate_output_now"):
                app.validate_output_now()

        self._detach_output_trace()
        self._output_trace_id = app.output_var.trace_add("write", on_output_var_write)
        entry.bind("<FocusOut>", on_output_commit)
        entry.bind("<Return>", on_output_commit)

        ttk.Button(row, text="更改…", command=app.browse_output).pack(side="left")
        prefix_row = tk.Frame(left, bg=BG_SURFACE)
        prefix_row.pack(fill="x", pady=(6, 0))
        tk.Label(prefix_row, text="输出前缀", bg=BG_SURFACE, fg=INK2, font=fonts["small"], width=8, anchor="w").pack(side="left")
        prefix_entry = tk.Entry(
            prefix_row,
            textvariable=app.output_prefix_var,
            font=fonts["mono_font"],
            relief="solid",
            bd=1,
            highlightthickness=1,
            highlightbackground=BD,
            highlightcolor=BD,
        )
        prefix_entry.pack(side="left", fill="x", expand=True, padx=8)

        def on_prefix_focus_out(_event=None):
            app.apply_prefix_input()
            if not app.shoot:
                app.persist_now()
            self._sync_prefix_hint(show_notice=True)

        prefix_entry.bind("<FocusOut>", on_prefix_focus_out)
        if app.output_error:
            out_lbl = tk.Label(left, text=app.output_error, bg=BG_SURFACE, fg=BAD, font=fonts["small"], anchor="w")
            out_lbl.pack(fill="x", pady=(4, 0))
        else:
            out_lbl = tk.Label(
                left,
                text=MSG_OUTPUT_PARENT + MSG_OUTPUT_REMEMBER,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
            )
            out_lbl.pack(fill="x", pady=(2, 0))
        self._output_err_lbl = out_lbl

        hint = tk.Label(
            left,
            text=MSG_PREFIX_HINT,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
            justify="left",
        )
        hint.pack(fill="x", pady=(2, 0))
        self._prefix_hint_lbl = hint
        self._sync_prefix_hint(show_notice=True)

        def sync_prefix_hint_wrap(event, lbl=hint) -> None:
            if not lbl.winfo_exists() or event.width <= 40:
                return
            avail = max(240, event.width - 4)
            if int(float(lbl.cget("wraplength") or 0)) != avail:
                lbl.configure(wraplength=avail)

        left.bind("<Configure>", sync_prefix_hint_wrap, add="+")

        def on_prefix_var_write(*_args) -> None:
            if self._prefix_hint_lbl is None or not self._prefix_hint_lbl.winfo_exists():
                return
            self._sync_prefix_hint(show_notice=False)

        self._detach_prefix_trace()
        trace_id = app.output_prefix_var.trace_add("write", on_prefix_var_write)
        self._prefix_trace_id = trace_id

        def on_prefix_entry_destroy(_event=None, tid=trace_id) -> None:
            if self._prefix_trace_id == tid:
                self._detach_prefix_trace()

        prefix_entry.bind("<Destroy>", on_prefix_entry_destroy, add="+")

    def _sync_prefix_hint(self, *, show_notice: bool = False) -> None:
        lbl = self._prefix_hint_lbl
        if lbl is None or not lbl.winfo_exists():
            return
        app = self.app
        if show_notice and app.prefix_notice:
            lbl.configure(text=app.prefix_notice, fg=BAD)
            return
        raw = app.output_prefix_var.get()
        cleaned, _ = sanitize_output_prefix(raw)
        if not cleaned:
            lbl.configure(text=MSG_PREFIX_HINT, fg=INK2)
            return
        sample_name, clipped = _preview_output_name(cleaned)
        if clipped:
            lbl.configure(text=f"输出示例：{sample_name}（前缀较长，写出时将自动缩短）", fg=WARN)
        else:
            lbl.configure(text=f"输出示例：{sample_name}", fg=INK2)

    def _build_rules(self, parent) -> None:
        app = self.app
        fonts = app.fonts
        running = app.running
        self._head(parent)
        save_failed_banner(parent, app)
        self._file_add_notice_bar(parent, fonts)
        self._scan_actions(parent, fonts, running)
        body = tk.Frame(parent, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=308, weight=0)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        right.grid(row=0, column=1, sticky="nsew")
        self._rule_files(left, fonts, running)
        self._rules_pane(right, fonts, running)

    def _rule_files(self, parent, fonts, running: bool) -> None:
        app = self.app
        bar = tk.Frame(parent, bg=BG_INSET)
        bar.pack(fill="x")
        tk.Label(bar, text=f"已添加的文件 {len(app.files)} 个", bg=BG_INSET, fg=INK, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        tree_host = tk.Frame(parent, bg=BG_SURFACE)
        tree_host.pack(fill="both", expand=True)
        columns = ("name", "type", "size", "status")
        tree = ttk.Treeview(tree_host, columns=columns, show="headings", selectmode="browse")
        tree.heading("name", text="文件名")
        tree.heading("type", text="类型")
        tree.heading("size", text="大小")
        tree.heading("status", text="状态")
        tree.column("name", width=220, stretch=True)
        tree.column("type", width=60, stretch=False)
        tree.column("size", width=70, stretch=False, anchor="e")
        tree.column("status", width=90, stretch=False)
        tree.tag_configure("ok", foreground="#008035")
        tree.tag_configure("bad", foreground=BAD)
        tree.tag_configure("wait", foreground="#62656b")
        tree.tag_configure("run", foreground="#1f2124")
        tree.tag_configure("cx", foreground=WARN)
        rendered: list[str] = []
        for index, path in enumerate(app.files):
            size = app.file_sizes[index] if index < len(app.file_sizes) else ""
            state = app.file_status[index] if index < len(app.file_status) else "pending"
            icon, text, _color = status_style(state)
            tag = _STATUS_TAG.get(state, "wait")
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(path.name, _type_label(path.suffix), size, f"{icon} {text}"),
                tags=(tag,),
            )
            rendered.append(state)
        sb = ttk.Scrollbar(tree_host, orient="vertical", command=tree.yview)

        shown = [False]

        def on_rule_files_yscroll(first: str, last: str) -> None:
            sb.set(first, last)
            try:
                needs = float(first) > 0.0 or float(last) < 1.0
            except (TypeError, ValueError):
                needs = False
            if needs == shown[0]:
                return
            shown[0] = needs
            try:
                if needs:
                    sb.pack(side="right", fill="y", before=tree)
                else:
                    sb.pack_forget()
            except tk.TclError:
                pass

        tree.configure(yscrollcommand=on_rule_files_yscroll)
        tree.pack(side="left", fill="both", expand=True)
        self._rule_files_tree = tree
        self._rule_files_scroll = sb
        self._rule_files_rendered_status = rendered
        if self._rule_files_scroll_top > 0.0 and len(app.files) == self._rule_files_row_count:
            pos = self._rule_files_scroll_top
            tree.update_idletasks()
            tree.yview_moveto(pos)
            tree.after_idle(lambda t=tree, p=pos: _restore_tree_yview(t, p))
        if app.dnd_ok and not running:
            app.bind_drop(tree)

    def _rules_pane(self, parent, fonts, running: bool) -> None:
        self._rules_pane_parent = parent
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text="要遮哪些内容", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        measure_small = fonts["small"].measure
        issues = scan_readiness_issues(self.app.ruleset.rules)
        if issues and not running:
            self._readiness_frame = self._readiness_banner(parent, issues, fonts, measure_small)
        else:
            self._readiness_frame = None
            if not issues:
                self._readiness_expanded = False

        # Pin bottom summary and 「规则设置…」 below the scroll canvas so they remain
        # reachable without scrolling (UX-12).
        from doc_redactor.gui.result_view import wrap_lines  # noqa: PLC0415 - avoids an import cycle

        state = "disabled" if running else "normal"
        rules_foot = tk.Frame(parent, bg=BG_SURFACE)
        rules_foot.pack(side="bottom", fill="x")
        self._rules_foot = rules_foot
        tk.Frame(rules_foot, bg=LINE2, height=1).pack(fill="x")
        foot_inner = tk.Frame(rules_foot, bg=BG_SURFACE)
        foot_inner.pack(fill="x", padx=10, pady=(6, 8))
        n = len(self.app.ruleset.enabled_rules())
        summary_text = f"已选 {n} 类。命中文字按规则替换，PDF 位置窄时会先缩小或换成短码，图片用白色遮盖。"
        summary_label = tk.Label(
            foot_inner,
            text="\n".join(wrap_lines(summary_text, 264, measure_small)),
            width=1,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            justify="left",
            anchor="w",
        )
        summary_label.logical_text = summary_text
        summary_label.pack(anchor="w", fill="x", pady=(0, 6))
        self._rules_count_lbl = summary_label
        ttk.Button(foot_inner, text="规则设置…", command=self.app.show_rules, state=state).pack(anchor="w")

        last_summary_wrap: list[tuple[int, str] | None] = [None]

        def sync_summary_wrap(event, lbl=summary_label) -> None:
            if event.widget is not foot_inner or not lbl.winfo_exists() or event.width <= 20:
                return
            avail = max(220, event.width - 8)
            text = getattr(lbl, "logical_text", "")
            if not text:
                return
            key = (avail, text)
            if last_summary_wrap[0] == key:
                return
            last_summary_wrap[0] = key
            wrapped = "\n".join(wrap_lines(text, avail, measure_small))
            if lbl.cget("text") != wrapped:
                lbl.configure(text=wrapped)

        foot_inner.bind("<Configure>", sync_summary_wrap)

        scroll_host = tk.Frame(parent, bg=BG_SURFACE)
        scroll_host.pack(fill="both", expand=True)
        self._scroll_host = scroll_host
        viewport = tk.Canvas(scroll_host, height=1, width=276, bg=BG_SURFACE, highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=viewport.yview)
        scrollbar.pack(side="right", fill="y")
        viewport.pack(side="left", fill="both", expand=True, padx=(10, 4), pady=8)
        body = tk.Frame(viewport, bg=BG_SURFACE)
        window_id = viewport.create_window(0, 0, anchor="nw", window=body)
        self._rules_canvas = viewport
        self._rule_list_body = body
        self._rule_options(body, fonts, running, measure_small)

        last_sr: list[tuple[int, int, int, int] | None] = [None]

        def update_scrollregion() -> None:
            if not (viewport.winfo_exists() and body.winfo_exists()):
                return
            req_w = max(viewport.winfo_width(), body.winfo_reqwidth())
            req_h = max(body.winfo_height(), body.winfo_reqheight())
            sr = (0, 0, req_w, req_h)
            if last_sr[0] != sr:
                last_sr[0] = sr
                viewport.configure(scrollregion=sr)

        def size_content(event):
            if event.widget is not body or not (viewport.winfo_exists() and body.winfo_exists()):
                return
            req_w = body.winfo_reqwidth()
            wanted_w = max(276, min(req_w, 420))
            if int(float(viewport.cget("width"))) != wanted_w:
                viewport.configure(width=wanted_w)
            update_scrollregion()

        def sync_viewport(event):
            if event.widget is not viewport or not (viewport.winfo_exists() and body.winfo_exists()):
                return
            target_w = max(event.width, 276)
            current_w = int(float(viewport.itemcget(window_id, "width") or 0))
            if current_w != target_w:
                viewport.itemconfigure(window_id, width=target_w)
            update_scrollregion()

        def track_scroll(first, last):
            scrollbar.set(first, last)
            self._rules_scroll_top = float(first)

        previous_top = self._rules_scroll_top
        body.bind("<Configure>", size_content)
        viewport.bind("<Configure>", sync_viewport)
        viewport.configure(yscrollcommand=track_scroll)
        if previous_top:
            # Restore the row after a checkbox refresh, once the new viewport has its final size.
            viewport.update_idletasks()
            viewport.yview_moveto(previous_top)

        def scroll(event):
            num = getattr(event, "num", None)
            delta = getattr(event, "delta", 0)
            if num not in (4, 5) and delta == 0:
                return "break"
            if viewport.yview() != (0.0, 1.0):
                if num in (4, 5):
                    up = num == 4
                    steps = 1
                else:
                    up = delta > 0
                    steps = max(1, abs(delta) // 120) if abs(delta) >= 120 else 1
                viewport.yview_scroll(-steps if up else steps, "units")
            return "break"

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            viewport.bind(sequence, scroll)
            scroll_host.bind(sequence, scroll)
        # Wheel events over embedded labels and checkboxes belong to the same viewport.
        children = [body]
        while children:
            child = children.pop()
            child.bindtags((str(viewport), *child.bindtags()))
            children.extend(child.winfo_children())

    def _readiness_banner(self, parent, issues, fonts, measure_small, *, before=None) -> tk.Frame:
        banner = tk.Frame(
            parent,
            bg=BADGE_WARN_BG,
            highlightthickness=1,
            highlightbackground="#f0c89c",
        )
        pack_kw = {"fill": "x", "padx": 10, "pady": (8, 0)}
        if before is not None:
            pack_kw["before"] = before
        banner.pack(**pack_kw)
        self._populate_readiness_banner(banner, issues, fonts, measure_small)
        return banner

    def _populate_readiness_banner(self, banner: tk.Frame, issues, fonts, measure_small) -> None:
        from doc_redactor.gui.result_view import wrap_lines  # noqa: PLC0415 - avoids an import cycle

        for child in banner.winfo_children():
            child.destroy()

        inner = tk.Frame(banner, bg=BADGE_WARN_BG)
        inner.pack(fill="x", padx=8, pady=6)

        self._readiness_detail_lbl = None
        if len(issues) == 1:
            issue = issues[0]
            tag = "待填词" if issue.state == READY_EMPTY else "仅示例词"
            row = tk.Frame(inner, bg=BADGE_WARN_BG)
            row.pack(fill="x")
            btn = ttk.Button(
                row,
                text="去填词",
                width=0,
                command=lambda name=issue.rule_name: self.app.edit_rule_by_name(name, return_to_main=True),
            )
            btn.pack(side="right", padx=(6, 0))
            title = f"⚠ {issue.rule_name}（{tag}，不拦扫描）"
            title_label = tk.Label(
                row,
                text="\n".join(wrap_lines(title, 190, measure_small)),
                bg=BADGE_WARN_BG,
                fg=BADGE_WARN_FG,
                font=fonts["small"],
                justify="left",
                anchor="w",
            )
            title_label.logical_text = title
            title_label.pack(side="left", fill="x", expand=True)
            self._readiness_title_lbl = title_label
            self._readiness_btn = btn
            return

        top = tk.Frame(inner, bg=BADGE_WARN_BG)
        top.pack(fill="x")
        toggle_text = "收起" if self._readiness_expanded else "展开详情"
        toggle_btn = ttk.Button(
            top,
            text=toggle_text,
            width=0,
            command=self._toggle_readiness_banner,
        )
        toggle_btn.pack(side="right", padx=(6, 0))
        title = f"⚠ {len(issues)} 项词表待填（不拦扫描）"
        title_label = tk.Label(
            top,
            text="\n".join(wrap_lines(title, 180, measure_small)),
            bg=BADGE_WARN_BG,
            fg=BADGE_WARN_FG,
            font=fonts["small"],
            justify="left",
            anchor="w",
        )
        title_label.logical_text = title
        title_label.pack(side="left", fill="x", expand=True)
        self._readiness_title_lbl = title_label
        self._readiness_btn = toggle_btn

        if self._readiness_expanded:
            detail_box = tk.Frame(inner, bg=BADGE_WARN_BG)
            detail_box.pack(fill="x", pady=(4, 0))
            for issue in issues:
                tag = "待填词" if issue.state == READY_EMPTY else "仅示例词"
                item_row = tk.Frame(detail_box, bg=BADGE_WARN_BG)
                item_row.pack(fill="x", pady=(2, 0))
                ttk.Button(
                    item_row,
                    text="去填词",
                    width=0,
                    command=lambda name=issue.rule_name: self.app.edit_rule_by_name(name, return_to_main=True),
                ).pack(side="right", padx=(6, 0))
                item_text = f"· {issue.rule_name}（{tag}）"
                lbl = tk.Label(
                    item_row,
                    text="\n".join(wrap_lines(item_text, 190, measure_small)),
                    bg=BADGE_WARN_BG,
                    fg=INK,
                    font=fonts["small"],
                    justify="left",
                    anchor="w",
                )
                lbl.logical_text = item_text
                lbl.pack(side="left", fill="x", expand=True)

    def _toggle_readiness_banner(self) -> None:
        self._readiness_expanded = not self._readiness_expanded
        self._sync_readiness_banner()

    def _sync_readiness_banner(self) -> None:
        app = self.app
        issues = scan_readiness_issues(app.ruleset.rules)
        if not issues or app.running:
            if not issues:
                self._readiness_expanded = False
            if self._readiness_frame is not None:
                try:
                    self._readiness_frame.destroy()
                except tk.TclError:
                    pass
                self._readiness_frame = None
                self._readiness_title_lbl = None
                self._readiness_detail_lbl = None
                self._readiness_btn = None
            return
        measure_small = app.fonts["small"].measure
        if self._readiness_frame is not None and self._readiness_frame.winfo_exists():
            self._populate_readiness_banner(self._readiness_frame, issues, app.fonts, measure_small)
            return
        if (
            self._rules_pane_parent is not None
            and self._rules_pane_parent.winfo_exists()
            and self._scroll_host is not None
            and self._scroll_host.winfo_exists()
        ):
            self._readiness_frame = self._readiness_banner(
                self._rules_pane_parent,
                issues,
                app.fonts,
                measure_small,
                before=self._scroll_host,
            )

    def _section_header(self, parent, title: str, *, bg: str, fg: str, fonts, top_pad: int = 0) -> None:
        bar = tk.Frame(parent, bg=bg)
        bar.pack(fill="x", pady=(top_pad, 4))
        tk.Label(
            bar,
            text=title,
            bg=bg,
            fg=fg,
            font=fonts["small"],
            anchor="w",
            padx=6,
            pady=3,
        ).pack(fill="x")

    def _wordlist_row(self, parent, index: int, rule, readiness, fonts, state: str, measure_small) -> None:
        row = tk.Frame(parent, bg=BG_SURFACE)
        row.pack(fill="x", pady=3)
        top = tk.Frame(row, bg=BG_SURFACE)
        top.pack(fill="x")
        btn_text = "去填词" if readiness.state == READY_EMPTY else "改词"
        ttk.Button(
            top,
            text=btn_text,
            style="Link.TButton",
            width=0,
            state=state,
            command=lambda name=rule.name: self.app.edit_rule_by_name(name, return_to_main=True),
        ).pack(side="right", padx=(4, 0))
        var = tk.BooleanVar(value=rule.enabled)
        self._rule_vars[index] = var
        ttk.Checkbutton(
            top,
            text=rule.name,
            variable=var,
            state=state,
            command=lambda i=index, v=var: self.app.toggle_rule(i, v.get()),
        ).pack(side="left", anchor="w")

        meta = tk.Frame(row, bg=BG_SURFACE)
        meta.pack(fill="x", padx=(22, 0), pady=(1, 0))
        if readiness.state == READY_EMPTY:
            badge_text = "⚠ 待填词"
            detail_text = ""
        elif readiness.state == READY_SAMPLE:
            badge_text = "⚠ 示例词"
            detail_text = f"当前：{rule.terms[0]}" if rule.terms else ""
        elif readiness.state == READY_OK:
            badge_text = f"{len(rule.terms)} 个词"
            detail_text = rule.terms[0] if rule.terms else ""
        else:
            badge_text = f"{len(rule.terms)} 个词"
            detail_text = ""
        badge_bg, badge_fg = _wordlist_badge_colors(readiness.state, rule.enabled)
        badge_lbl = tk.Label(
            meta,
            text=badge_text,
            bg=badge_bg,
            fg=badge_fg,
            font=fonts["small"],
            padx=5,
            pady=1,
        )
        badge_lbl.pack(side="left")
        self._rule_badge_widgets[index] = (badge_lbl, readiness.state)
        if detail_text:
            tk.Label(
                meta,
                text=_ellipsize(detail_text, 150, measure_small),
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
            ).pack(side="left", padx=(6, 0))

    def _builtin_row(self, parent, index: int, rule, fonts, state: str, measure_small) -> None:
        row = tk.Frame(parent, bg=BG_SURFACE)
        row.pack(fill="x", pady=2)
        var = tk.BooleanVar(value=rule.enabled)
        self._rule_vars[index] = var
        ttk.Checkbutton(
            row,
            text=rule.name,
            variable=var,
            state=state,
            command=lambda i=index, v=var: self.app.toggle_rule(i, v.get()),
        ).pack(anchor="w")
        summary = _rule_summary_text(rule)
        if summary:
            tk.Label(
                row,
                text=_ellipsize(summary, 236, measure_small),
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
            ).pack(anchor="w", padx=(22, 0))

    def _custom_row(self, parent, index: int, rule, fonts, state: str, measure_small) -> None:
        row = tk.Frame(parent, bg=BG_SURFACE)
        row.pack(fill="x", pady=2)
        top = tk.Frame(row, bg=BG_SURFACE)
        top.pack(fill="x")
        ttk.Button(
            top,
            text="改",
            style="Link.TButton",
            width=0,
            state=state,
            command=lambda name=rule.name: self.app.edit_rule_by_name(name, return_to_main=True),
        ).pack(side="right", padx=(4, 0))
        var = tk.BooleanVar(value=rule.enabled)
        self._rule_vars[index] = var
        ttk.Checkbutton(
            top,
            text=rule.name,
            variable=var,
            state=state,
            command=lambda i=index, v=var: self.app.toggle_rule(i, v.get()),
        ).pack(side="left", anchor="w")
        summary = _rule_summary_text(rule)
        if summary:
            tk.Label(
                row,
                text=_ellipsize(summary, 236, measure_small),
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
            ).pack(anchor="w", padx=(22, 0))

    def _rule_options(self, body, fonts, running: bool, measure_small) -> None:
        state = "disabled" if running else "normal"
        self._rule_vars = {}
        self._rule_badge_widgets = {}
        wordlist_items = []
        builtin_items = []
        custom_items = []
        for index, rule in enumerate(self.app.ruleset.rules):
            cap = rule_capability(rule)
            if cap.tier == CAP_WORDLIST:
                wordlist_items.append((index, rule, rule_readiness(rule)))
            elif cap.is_builtin:
                builtin_items.append((index, rule))
            else:
                custom_items.append((index, rule))

        shown_groups = 0
        if wordlist_items:
            self._section_header(
                body,
                "业务词表（按项目填词）",
                bg=BADGE_WORDLIST_BG,
                fg=BADGE_WORDLIST_FG,
                fonts=fonts,
                top_pad=(10 if shown_groups else 0),
            )
            for index, rule, readiness in wordlist_items:
                self._wordlist_row(body, index, rule, readiness, fonts, state, measure_small)
            shown_groups += 1

        if builtin_items:
            self._section_header(
                body,
                "系统内置识别（开箱即用）",
                bg=BADGE_BUILTIN_BG,
                fg=BADGE_BUILTIN_FG,
                fonts=fonts,
                top_pad=(10 if shown_groups else 0),
            )
            for index, rule in builtin_items:
                self._builtin_row(body, index, rule, fonts, state, measure_small)
            shown_groups += 1

        if custom_items:
            self._section_header(
                body,
                "自定义格式规则",
                bg=BADGE_CUSTOM_BG,
                fg=BADGE_CUSTOM_FG,
                fonts=fonts,
                top_pad=(10 if shown_groups else 0),
            )
            for index, rule in custom_items:
                self._custom_row(body, index, rule, fonts, state, measure_small)
            shown_groups += 1

        # 「去掉页眉页脚」: its own line under the rule list, not a rule (方案.md 2.11).
        tk.Frame(body, bg=LINE2, height=1).pack(fill="x", pady=(8, 6))
        hf_var = tk.BooleanVar(value=self.app.remove_hf)
        self._hf_var = hf_var
        ttk.Checkbutton(
            body,
            text=hf_text.BOX,
            variable=hf_var,
            state=state,
            command=lambda v=hf_var: self.app.set_remove_hf(v.get()),
        ).pack(anchor="w")
        from doc_redactor.gui.result_view import wrap_lines  # noqa: PLC0415 - avoids an import cycle

        hint = tk.Label(body, bg=BG_SURFACE, fg=INK2, font=fonts["small"], justify="left", anchor="w")
        # Tk wraps only at the space after "PDF"; lay the CJK lines out ourselves.
        hint.configure(text="\n".join(wrap_lines(hf_text.BOX_HINT, 248, measure_small)))
        hint.logical_text = hf_text.BOX_HINT
        hint.pack(anchor="w", padx=(20, 0))
        water_var = tk.BooleanVar(value=self.app.add_watermark)
        self._water_var = water_var
        ttk.Checkbutton(
            body,
            text="在页顶标注处理结果",
            variable=water_var,
            state=state,
            command=lambda v=water_var: self.app.set_add_watermark(v.get()),
        ).pack(anchor="w", pady=(8, 0))
        water_text = "打开后，PDF 每页和图片顶部会以英文标注筛查说明和处理时间。Word 和表格仅在文件名中标注。"
        water_hint = tk.Label(body, bg=BG_SURFACE, fg=INK2, font=fonts["small"], justify="left", anchor="w")
        water_hint.configure(text="\n".join(wrap_lines(water_text, 248, measure_small)))
        water_hint.logical_text = water_text
        water_hint.pack(anchor="w", padx=(20, 0))

    def _scan_actions(self, parent, fonts, running: bool) -> None:
        app = self.app
        inner, actions = action_footer(parent)
        self._scan_inner = inner
        if running:
            if not getattr(app, "scan_progress_visible", True):
                row = tk.Frame(inner, bg=BG_SURFACE)
                row.pack(fill="x")
                self._scan_row = row
                prep_btn = ttk.Button(
                    actions,
                    text="正在准备扫描…",
                    style="Primary.TButton",
                    state="disabled",
                )
                prep_btn.pack(side="right", fill="y")
                ttk.Button(actions, text="取消", command=app.cancel_scan).pack(
                    side="right", padx=(0, 8), fill="y"
                )
                self._scan_status_lbl = None
                self._scan_progress_bar = None
                self._scan_btn = prep_btn
                self._back_files_lbl = None
                self._no_rules_hint_lbl = None
                self._rescan_hint_lbl = None
                return
            n = len(app.files) or 1
            done = sum(1 for state in app.file_status if state in {"scanned", "fail"})
            status_text = _scan_status_text(app)
            self._scan_status_lbl = tk.Label(
                inner,
                text=status_text,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
                justify="left",
                wraplength=680,
            )
            self._scan_status_lbl.logical_text = status_text
            self._scan_status_lbl.pack(fill="x", anchor="w")
            ttk.Button(actions, text="取消", command=app.cancel_scan).pack(side="right", fill="y")
            self._scan_progress_bar = ttk.Progressbar(inner, mode="determinate", maximum=n, value=done)
            self._scan_progress_bar.pack(fill="x", pady=(4, 0))

            def sync_scan_wrap(event, lbl=self._scan_status_lbl) -> None:
                avail = max(200, event.width - 4)
                if int(float(lbl.cget("wraplength") or 0)) != avail:
                    lbl.configure(wraplength=avail)

            inner.bind("<Configure>", sync_scan_wrap)
            self._scan_btn = None
            self._scan_row = None
            self._back_files_lbl = None
            self._no_rules_hint_lbl = None
            self._rescan_hint_lbl = None
            return
        self._scan_status_lbl = None
        self._scan_progress_bar = None
        hint = _compute_rescan_hint(app)
        row = tk.Frame(inner, bg=BG_SURFACE)
        row.pack(fill="x")
        self._scan_row = row
        can_go = bool(app.files) and bool(app.ruleset.enabled_rules()) and not app.output_error
        label = "重新扫描" if (app.cancelled or app.from_result) else "开始扫描"
        scan_btn = ttk.Button(
            actions,
            text=label,
            style="Primary.TButton",
            command=app.start_scan,
            state=("normal" if can_go else "disabled"),
        )
        scan_btn.pack(side="right", fill="y")
        self._scan_btn = scan_btn
        if not app.ruleset.enabled_rules():
            self._no_rules_hint_lbl = tk.Label(
                row, text="至少选一类规则", bg=BG_SURFACE, fg=INK2, font=fonts["small"]
            )
            self._no_rules_hint_lbl.pack(side="left", padx=8)
        else:
            self._no_rules_hint_lbl = None
        ttk.Button(actions, text="‹ 返回选文件", command=app.back_to_files).pack(side="right", padx=(0, 8))
        self._back_files_lbl = tk.Label(row, text=MSG_BACK_FILES, bg=BG_SURFACE, fg=INK2, font=fonts["small"])
        self._back_files_lbl.pack(side="left", padx=8)
        if app.cancelled:
            tk.Label(row, text=MSG_CANCEL, bg=BG_SURFACE, fg=WARN, font=fonts["small"]).pack(side="left", padx=(4, 0))
            tk.Label(row, text=MSG_CANCEL_EXTRA, bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
        if app.output_error:
            err_row = tk.Frame(inner, bg=BG_SURFACE)
            err_row.pack(fill="x", pady=(4, 0))
            fix_btn = ttk.Button(err_row, text="返回改输出目录", width=0, command=app.back_to_files)
            fix_btn.pack(side="right", padx=(8, 0))
            err_lbl = tk.Label(
                err_row,
                text=app.output_error,
                bg=BG_SURFACE,
                fg=BAD,
                font=fonts["small"],
                anchor="w",
                justify="left",
                wraplength=520,
            )
            err_lbl.logical_text = app.output_error
            err_lbl.pack(side="left", fill="x", expand=True)

            def sync_err_wrap(event, lbl=err_lbl, btn=fix_btn) -> None:
                avail = max(160, event.width - btn.winfo_reqwidth() - 16)
                if int(float(lbl.cget("wraplength") or 0)) != avail:
                    lbl.configure(wraplength=avail)

            err_row.bind("<Configure>", sync_err_wrap)
        if hint:
            stale = _is_stale_hint(hint)
            color = WARN if stale else INK2
            prefix = "⚠ " if stale else ""
            self._rescan_hint_lbl = tk.Label(
                inner,
                text=prefix + hint,
                bg=BG_SURFACE,
                fg=color,
                font=fonts["small"],
                anchor="w",
                justify="left",
            )
            self._rescan_hint_lbl.pack(fill="x", pady=(4, 0))
        else:
            self._rescan_hint_lbl = None


def _scan_status_text(app) -> str:
    n = len(app.files) or 1
    statuses = app.file_status[: len(app.files)]
    done = sum(1 for state in statuses if state in {"scanned", "fail"})
    current = min(done + 1, n)
    parts = [f"正在扫描 {current} / {n} 个"]
    running_names = [
        app.files[index].name
        for index, state in enumerate(statuses)
        if state == "running" and index < len(app.files)
    ]
    current_file = str(getattr(app, "scan_current_file", "") or "").strip()
    detail = str(getattr(app, "scan_detail", "") or "").strip()
    if running_names:
        if current_file not in running_names:
            current_file = running_names[0]
            detail = ""
        if len(running_names) > 1:
            parts.append(f"{current_file} 等 {len(running_names)} 个")
        else:
            parts.append(current_file)
    elif done < n and current_file:
        parts.append(current_file)
    else:
        detail = ""
    if detail:
        parts.append(detail)
    started = getattr(app, "scan_started_at", None)
    if started is not None:
        try:
            secs = max(0, int(time.monotonic() - float(started)))
            parts.append(f"已用 {secs} 秒")
        except (TypeError, ValueError):
            pass
    return " · ".join(parts)


def _restore_tree_yview(tree: ttk.Treeview, pos: float) -> None:
    try:
        if tree.winfo_exists():
            tree.yview_moveto(pos)
    except tk.TclError:
        pass


def _wordlist_badge_colors(readiness_state: str, enabled: bool) -> tuple[str, str]:
    if not enabled:
        return BG_INSET, INK2
    if readiness_state in {READY_EMPTY, READY_SAMPLE}:
        return BADGE_WARN_BG, BADGE_WARN_FG
    if readiness_state == READY_OK:
        return BADGE_WORDLIST_BG, BADGE_WORDLIST_FG
    return BG_INSET, INK2


def _ellipsize(text: str, max_px: int, measure) -> str:
    if not text or measure(text) <= max_px:
        return text
    ellipsis = "…"
    budget = max_px - measure(ellipsis)
    if budget <= 0:
        return ellipsis
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if measure(text[:mid]) <= budget:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def _rule_summary_text(rule) -> str:
    example = rule.display_example().strip() if hasattr(rule, "display_example") else ""
    if rule.kind == "detector":
        return f"自动识别 · {example}" if example else "自动识别"
    if example:
        return f"如 {example}"
    return "自动识别"


def _type_label(suffix: str) -> str:
    lowered = suffix.lower()
    if lowered == ".docx":
        return "Word"
    if lowered == ".pdf":
        return "PDF"
    if lowered in {".png", ".jpg", ".jpeg"}:
        return "图片"
    if lowered in {".xlsx", ".xls", ".csv"}:
        return "表格"
    return lowered.lstrip(".")
