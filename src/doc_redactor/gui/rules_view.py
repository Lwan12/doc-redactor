"""Rules list, editors, common library, import, export."""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

from doc_redactor.engine import redaction_label
from doc_redactor.gui.rule_editors import (
    build_builtin_page,
    build_custom_edit_page,
    build_detector_page,
    build_words_page,
    evaluate_edit_form,
    paint_hits,
)
from doc_redactor.gui.theme import (
    BAD,
    BAD_BG,
    BD,
    BG_HOVER,
    BG_INSET,
    BG_PAGE,
    BG_SURFACE,
    INK,
    INK2,
    LINE,
    LINE2,
    MUTED,
    OK,
    WARN,
    WARN_BG,
    action_footer,
    fit_label,
)
from doc_redactor.persist import (
    MSG_IMPORT_FOOT,
    MSG_OPEN_DIR,
    MSG_PERSIST_FOOT,
    MSG_RESET_MENU,
    MSG_SAVE_FAIL,
)
from doc_redactor.ruleset import (
    CAP_BUILTIN_LOCKED,
    CAP_DETECTOR,
    CAP_WORDLIST,
    DETECTOR_REPLACEMENT_TEXT,
    DUP_OVERWRITE,
    DUP_RENAME,
    DUP_SKIP,
    HINT_ID15,
    HINT_LETTER_DIGIT,
    KIND_DETECTOR,
    MSG_IMPORT_FAIL,
    READY_EMPTY,
    READY_SAMPLE,
    UNDO_TTL_SECONDS,
    Rule,
    common_library,
    library_main_items,
    rule_capability,
    rule_readiness,
)

try:
    from doc_redactor.gui.theme import save_failed_banner
except ImportError:  # Fallback before theme.save_failed_banner merges

    def save_failed_banner(parent, app):
        if not getattr(app, "save_failed", False):
            return None
        fail = tk.Frame(parent, bg=WARN_BG)
        fail.pack(fill="x")
        row = tk.Frame(fail, bg=WARN_BG)
        row.pack(fill="x", padx=12, pady=6)
        tk.Label(
            row,
            text="⚠ " + MSG_SAVE_FAIL,
            bg=WARN_BG,
            fg=WARN,
            font=app.fonts["small"],
            anchor="w",
            wraplength=560,
            justify="left",
        ).pack(side="left", fill="x", expand=True)
        export_cmd = getattr(app, "export_rules_dialog", None)
        if callable(export_cmd):
            ttk.Button(row, text="导出…", command=export_cmd).pack(side="right")
        open_cmd = getattr(app, "open_settings_location", None)
        if callable(open_cmd):
            ttk.Button(row, text=MSG_OPEN_DIR, command=open_cmd).pack(side="right", padx=6)
        return fail


_LIST_FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("enabled", "已启用"),
    ("attention", "待完善"),
    ("wordlist", "业务词表"),
    ("builtin", "系统内置"),
)

_LIST_LEGEND = (
    "业务词表：填你的词 · 系统内置：逻辑锁定防改坏，可开关或改替换词 · "
    "图片检测：仅开关 · 格式规则：可自由修改"
)


def rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    """True when the two (x1, y1, x2, y2) boxes share any pixel."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def place_more_menu(
    *,
    button: tuple[int, int, int, int],
    menu_size: tuple[int, int],
    window: tuple[int, int, int, int],
    headings: list[tuple[int, int, int, int]],
    avoid: list[tuple[int, int, int, int]] | None = None,
    margin: int = 4,
    gap: int = 2,
) -> tuple[int, int]:
    """Top-left of the rules 「更多」 menu.

    Prefer the spot under the button, right-aligned. Never cover a table
    heading, the 操作 column, or the first data row (including 替换成).
    ``avoid`` is those extra boxes. The list opens a gap under the button
    so that slot is empty; if the slot still hits a blocked rect, shift
    left of 操作 or drop below the blocked boxes. Stay inside the window.
    ``button`` and ``window`` are (x, y, w, h). Rects are (x1, y1, x2, y2).
    """
    blocked_rects = list(headings) + list(avoid or [])
    bx, by, bw, bh = button
    mw, mh = max(menu_size[0], 1), max(menu_size[1], 1)
    wx, wy, ww, wh = window

    def clamp_x(x: int) -> int:
        left_limit = wx + margin
        right_limit = wx + ww - margin - mw
        if right_limit < left_limit:
            return left_limit
        return min(max(x, left_limit), right_limit)

    def hits(x: int, y: int) -> bool:
        rect = (x, y, x + mw, y + mh)
        return any(rects_overlap(rect, item) for item in blocked_rects)

    right_aligned = clamp_x(bx + bw - mw)
    under = by + bh
    candidates = [(right_aligned, under)]
    if avoid:
        action_left = min(item[0] for item in avoid)
        candidates.append((clamp_x(action_left - gap - mw), under))
    if headings:
        below = max(item[3] for item in headings) + gap
        candidates.append((right_aligned, below))
        if avoid:
            action_left = min(item[0] for item in avoid)
            candidates.append((clamp_x(action_left - gap - mw), below))
    candidates.append((clamp_x(bx - gap - mw), by))

    for x, y in candidates:
        if hits(x, y):
            continue
        bottom_limit = wy + wh - margin - mh
        if y > bottom_limit >= wy + margin and not hits(x, bottom_limit):
            y = bottom_limit
        return x, y

    y = under
    if blocked_rects:
        y = max(item[3] for item in blocked_rects) + gap
    return right_aligned, y


def _ensure_root_dismiss_bindings(root: tk.Misc) -> None:
    if getattr(root, "_more_menu_dismiss_bound", False):
        return

    def _on_click(event) -> None:
        popup = getattr(root, "_active_more_popup", None)
        if popup is not None:
            popup._on_root_click(event)

    def _on_escape(_event) -> None:
        popup = getattr(root, "_active_more_popup", None)
        if popup is not None and popup.is_open:
            popup.unpost()

    root.bind("<Button-1>", _on_click, add="+")
    root.bind("<Escape>", _on_escape, add="+")
    root._more_menu_dismiss_bound = True


class _MoreMenuPopup(tk.Frame):
    """In-window dropdown popup replacing tk.Menu to avoid layout jumps, Aqua hangs, and NSWindow leaks."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        fonts: dict,
        items: list[tuple[str, object]],
        trigger: tk.Widget | None = None,
        on_unpost=None,
    ) -> None:
        self._root_win = master.winfo_toplevel()
        super().__init__(
            self._root_win,
            bg=BG_SURFACE,
            highlightthickness=1,
            highlightbackground=BD,
            bd=0,
            relief="flat",
        )
        self._trigger = trigger
        self._on_unpost = on_unpost
        self._is_open = False
        self._had_focus = False
        self._item_labels: list[tk.Label] = []

        for label, command in items:
            lbl = tk.Label(
                self,
                text=label,
                bg=BG_SURFACE,
                fg=INK,
                font=fonts["small"],
                anchor="w",
                padx=12,
                pady=5,
                cursor="hand2",
            )
            lbl.pack(fill="x")
            lbl.bind("<Enter>", lambda _e, w=lbl: w.configure(bg=BG_HOVER))
            lbl.bind("<Leave>", lambda _e, w=lbl: w.configure(bg=BG_SURFACE))
            lbl.bind("<Button-1>", lambda _e, cmd=command: self._invoke(cmd))
            self._item_labels.append(lbl)

        self.bind("<Escape>", lambda _e: self.unpost())
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Unmap>", self._on_unmap_event)
        _ensure_root_dismiss_bindings(self._root_win)

    @property
    def is_open(self) -> bool:
        return self._is_open

    def _invoke(self, command) -> str:
        self.unpost()
        if callable(command):
            command()
        return "break"

    def _owns_widget(self, widget: tk.Misc | None) -> bool:
        cur = widget
        while cur is not None:
            if cur is self:
                return True
            cur = getattr(cur, "master", None)
        return False

    def _on_focus_in(self, _event=None) -> None:
        if self._is_open:
            self._had_focus = True

    def _on_focus_out(self, _event=None) -> None:
        if not self._is_open:
            return
        try:
            focused = self.focus_get()
        except (tk.TclError, KeyError):
            focused = None
        if focused is not None and not self._owns_widget(focused):
            self.unpost()
        elif focused is None and self._had_focus:
            self.unpost()

    def _on_unmap_event(self, _event=None) -> None:
        if not self._is_open:
            if callable(self._on_unpost):
                self._on_unpost()
            return
        self._is_open = False
        self._had_focus = False
        if getattr(self._root_win, "_active_more_popup", None) is self:
            self._root_win._active_more_popup = None
        if callable(self._on_unpost):
            self._on_unpost()

    def _on_root_click(self, event) -> None:
        if not self._is_open:
            return
        try:
            if not self.winfo_exists():
                return
            x, y = event.x_root, event.y_root
            px, py = self.winfo_rootx(), self.winfo_rooty()
            pw, ph = self.winfo_width(), self.winfo_height()
            if px <= x < px + pw and py <= y < py + ph:
                return
            trig = self._trigger
            if trig is not None and trig.winfo_exists():
                tx, ty = trig.winfo_rootx(), trig.winfo_rooty()
                tw, th = trig.winfo_width(), trig.winfo_height()
                if tx <= x < tx + tw and ty <= y < ty + th:
                    return
        except tk.TclError:
            pass
        self.unpost()

    def post(self, x: int, y: int, *, width: int | None = None, height: int | None = None) -> None:
        self.update_idletasks()
        w = max(width if width is not None else self.winfo_reqwidth(), 1)
        h = max(height if height is not None else self.winfo_reqheight(), 1)
        rel_x = int(x) - self._root_win.winfo_rootx()
        rel_y = int(y) - self._root_win.winfo_rooty()
        self._is_open = True
        self._had_focus = False
        self._root_win._active_more_popup = self
        self.place(x=rel_x, y=rel_y, width=w, height=h)
        self.lift()
        self.update_idletasks()

    def unpost(self) -> None:
        was_open = self._is_open
        self._is_open = False
        self._had_focus = False
        if getattr(self._root_win, "_active_more_popup", None) is self:
            self._root_win._active_more_popup = None
        for lbl in self._item_labels:
            try:
                if lbl.winfo_exists():
                    lbl.configure(bg=BG_SURFACE)
            except tk.TclError:
                pass
        try:
            if self.winfo_exists():
                self.place_forget()
        except tk.TclError:
            pass
        if was_open and callable(self._on_unpost):
            self._on_unpost()

    def destroy(self) -> None:
        self._is_open = False
        self._had_focus = False
        if getattr(self._root_win, "_active_more_popup", None) is self:
            self._root_win._active_more_popup = None
        super().destroy()


class RulesView:
    def __init__(self, app) -> None:
        self.app = app
        self.frame = ttk.Frame(app.container)
        self._eval_job = None
        self._pending_eval = None
        self._test = None
        self._msg = None
        self._more_menu = None
        self._more_btn = None
        self._rules_tree = None
        self._lib_tree = None
        self._words_tree = None
        self._import_tree = None
        self._list_summary_lbl = None
        self._title_lbl = None
        self._list_filter: str = "all"
        self._list_query: str = ""
        self._list_search_var = None
        self._list_search_entry = None
        self._words_search_var = None
        self._words_search_entry = None
        self._menu_gap = None
        self._menu_pane = None
        self._placing_menu = False
        self._vars: list[tk.Variable] = []
        self._flush_callbacks: list = []
        self._saved_scroll: dict[str, float] = {}
        self._tree_context: dict[str, int] = {}
        self._scroll_context: dict[str, int] = {}
        self._last_page: str | None = None

    def register_flush(self, callback) -> None:
        self._flush_callbacks.append(callback)

    def schedule_eval(self, callback, delay_ms: int = 150) -> None:
        """Debounce live editor evaluation by ``delay_ms`` milliseconds."""
        self._cancel_eval_job()
        self._pending_eval = callback

        def _fire() -> None:
            self._eval_job = None
            cb = self._pending_eval
            self._pending_eval = None
            if callable(cb):
                try:
                    cb()
                except tk.TclError:
                    pass

        self._eval_job = self.app.root.after(delay_ms, _fire)

    def _cancel_eval_job(self) -> None:
        if self._eval_job is not None:
            try:
                self.app.root.after_cancel(self._eval_job)
            except tk.TclError:
                pass
            self._eval_job = None
        self._pending_eval = None

    def flush_eval(self) -> bool:
        """Execute any pending debounced editor evaluation immediately."""
        cb = self._pending_eval
        if self._eval_job is not None:
            try:
                self.app.root.after_cancel(self._eval_job)
            except tk.TclError:
                pass
            self._eval_job = None
        self._pending_eval = None
        if callable(cb):
            try:
                cb()
            except tk.TclError:
                pass
            return True
        return False

    def flush_pending_edits(self) -> None:
        for cb in list(self._flush_callbacks):
            try:
                cb()
            except tk.TclError:
                pass
        self.flush_eval()

    def _capture_scroll(self) -> None:
        for key, tree in (
            ("list", self._rules_tree),
            ("lib", self._lib_tree),
            ("words", self._words_tree),
        ):
            if tree is None:
                continue
            try:
                if tree.winfo_exists():
                    self._saved_scroll[key] = float(tree.yview()[0])
                    if key in self._tree_context:
                        self._scroll_context[key] = self._tree_context[key]
            except (tk.TclError, IndexError, TypeError, ValueError):
                pass

    def _restore_scroll(self, key: str, tree: ttk.Treeview, *, context_id: int | None = None) -> None:
        if context_id is not None and self._scroll_context.get(key) != context_id:
            return
        top = self._saved_scroll.get(key)
        if not top or top <= 0.0:
            return

        def _apply() -> None:
            try:
                if tree.winfo_exists():
                    tree.yview_moveto(top)
            except tk.TclError:
                pass

        try:
            tree.update_idletasks()
            tree.yview_moveto(top)
        except tk.TclError:
            return
        try:
            self.app.root.after_idle(_apply)
        except tk.TclError:
            pass

    def _destroy_more_menu(self) -> None:
        menu = self._more_menu
        self._more_menu = None
        if menu is not None:
            try:
                if menu.winfo_exists():
                    menu.destroy()
            except tk.TclError:
                pass

    def present(self) -> None:
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self.flush_pending_edits()
        self._capture_scroll()
        self._destroy_more_menu()
        self._cancel_jobs()
        self._flush_callbacks.clear()
        self._vars.clear()
        self.frame.pack_forget()

    def _cancel_jobs(self) -> None:
        self._cancel_eval_job()

    def refresh(self) -> None:
        self.flush_pending_edits()
        self._capture_scroll()
        self._destroy_more_menu()
        self._cancel_jobs()
        self._flush_callbacks.clear()
        self._vars.clear()
        self._rules_tree = None
        self._lib_tree = None
        self._words_tree = None
        self._import_tree = None
        self._list_summary_lbl = None
        self._title_lbl = None
        self._list_search_var = None
        self._list_search_entry = None
        self._words_search_var = None
        self._words_search_entry = None
        self._more_btn = None
        self._menu_gap = None
        self._menu_pane = None
        for child in self.frame.winfo_children():
            child.destroy()
        page = self.app.rules_page
        prev_page = self._last_page
        if page == "list":
            self._list()
        elif page == "edit":
            build_custom_edit_page(self)
        elif page == "words":
            build_words_page(self)
        elif page == "builtin":
            build_builtin_page(self)
        elif page == "detector":
            build_detector_page(self)
        elif page == "lib":
            self._lib(restore_scroll=(prev_page == "lib"))
        elif page == "import":
            self._import()
        else:
            self._list()
        self._last_page = page

    def _head(self, title: str) -> tk.Frame:
        fonts = self.app.fonts
        head = tk.Frame(self.frame, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        head.pack(fill="x")
        inner = tk.Frame(head, bg=BG_SURFACE)
        inner.pack(fill="x", padx=12, pady=8)
        title_lbl = tk.Label(inner, text=title, bg=BG_SURFACE, fg=INK, font=fonts["title"])
        title_lbl.pack(side="left", padx=12)
        self._title_lbl = title_lbl
        save_failed_banner(self.frame, self.app)
        label = self.app.ruleset.undo_label()
        if label and self.app.rules_page == "list":
            ttk.Button(inner, text="撤销", command=self.app.undo_rules).pack(side="right")
            tk.Label(
                inner,
                text=label,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                wraplength=420,
                justify="right",
            ).pack(side="right", padx=8)
        elif self.app.rules_page == "words":
            form = self.app.word_form
            now = time.monotonic()
            raw_stack = form.get("snap_stack")
            valid_stack: list = []
            if isinstance(raw_stack, list) and raw_stack:
                for entry in raw_stack:
                    if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                        ts = entry[1]
                        if ts and now - ts >= UNDO_TTL_SECONDS:
                            continue
                    valid_stack.append(entry)
                if len(valid_stack) != len(raw_stack):
                    form["snap_stack"] = valid_stack
                    if valid_stack:
                        top = valid_stack[-1]
                        form["snap"] = top[0] if isinstance(top, (tuple, list)) and len(top) >= 1 else top
                        form["snap_at"] = top[1] if isinstance(top, (tuple, list)) and len(top) >= 2 else None
                    else:
                        form["snap"] = None
                        form["snap_at"] = None
            depth = len(valid_stack)
            if depth == 0 and form.get("snap") is not None:
                snap_at = form.get("snap_at") or 0
                if snap_at and now - snap_at >= UNDO_TTL_SECONDS:
                    form["snap"] = None
                    form["snap_at"] = None
                else:
                    depth = 1
            btn_text = f"撤销（{depth}）" if depth > 1 else "撤销"
            ttk.Button(
                inner,
                text=btn_text,
                command=self.app.undo_words,
                state=("normal" if depth > 0 else "disabled"),
            ).pack(side="right")
            if depth > 0:
                tk.Label(inner, text="上一步可撤销", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(
                    side="right", padx=8
                )
        return head

    def _list(self) -> None:
        self._head("规则设置")
        fonts = self.app.fonts

        # Pack footer BEFORE body so bottom-right buttons never clip at 960x640
        inner, actions = action_footer(self.frame)
        if self.app.settings_open_msg:
            tk.Label(
                inner,
                text=self.app.settings_open_msg,
                bg=BG_SURFACE,
                fg=OK,
                font=fonts["small"],
            ).pack(side="right", padx=8)
        fit_label(
            inner,
            MSG_PERSIST_FOOT,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(actions, text="‹ 返回", command=self.app.rules_back).pack(side="right")
        ttk.Button(actions, text=MSG_OPEN_DIR, command=self.app.open_settings_location).pack(side="right", padx=(0, 8))

        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)

        bar = tk.Frame(body, bg=BG_PAGE)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="新增规则", style="Primary.TButton", command=self.app.new_rule).pack(side="left")
        ttk.Button(bar, text="新增词表", command=self.app.new_words).pack(side="left", padx=6)
        ttk.Button(bar, text="从常用规则库添加", command=self.app.show_library).pack(side="left")
        ttk.Button(bar, text="导入…", command=self.app.browse_import).pack(side="left", padx=6)
        ttk.Button(bar, text="导出…", command=self.app.export_rules_dialog).pack(side="left")
        more = ttk.Button(bar, text="更多 ▾", command=self._toggle_more_menu)
        more.pack(side="right")
        menu = _MoreMenuPopup(
            self.app.root,
            fonts=fonts,
            items=[(MSG_RESET_MENU, lambda: self.app.ask_restore_defaults())],
            trigger=more,
            on_unpost=self._on_more_unmap,
        )
        self._more_btn = more
        self._more_menu = menu
        n = len(self.app.ruleset.rules)
        on = len(self.app.ruleset.enabled_rules())
        summary_lbl = tk.Label(bar, text=f"共 {n} 条 · 启用 {on}", bg=BG_PAGE, fg=INK2, font=fonts["small"])
        summary_lbl.pack(side="right", padx=8)
        self._list_summary_lbl = summary_lbl

        self._rules_tree = None
        gap = tk.Frame(body, bg=BG_PAGE, height=1)
        gap.pack_propagate(False)
        self._menu_gap = gap  # not packed until the menu opens

        pane_wrap = tk.Frame(body, bg=BG_PAGE)
        pane_wrap.pack(fill="both", expand=True)
        self._menu_pane = pane_wrap

        prev_ctx = self._tree_context.get("list")
        if prev_ctx is not None and prev_ctx != id(self.app.ruleset):
            self._list_filter = "all"
            self._list_query = ""

        # Compact filter pills + search box (UX-11)
        filter_bar = tk.Frame(pane_wrap, bg=BG_PAGE)
        filter_bar.pack(fill="x", pady=(0, 6))
        pill_buttons: dict[str, ttk.Button] = {}
        search_var = tk.StringVar(value=self._list_query)
        self._vars.append(search_var)
        self._list_search_var = search_var

        # Compact 1-line mutability legend strip (moves down with the table when menu opens)
        legend_bar = tk.Frame(pane_wrap, bg=BG_INSET, highlightthickness=1, highlightbackground=LINE)
        legend_bar.pack(fill="x", pady=(0, 6))
        fit_label(
            legend_bar,
            _LIST_LEGEND,
            bg=BG_INSET,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", padx=10, pady=4)

        pane = tk.Frame(pane_wrap, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)

        if not self.app.ruleset.rules:
            filter_bar.pack_forget()
            wrap = tk.Frame(pane, bg=BG_SURFACE)
            wrap.place(relx=0.5, rely=0.5, anchor="center")
            tk.Label(wrap, text="＋", bg=BG_SURFACE, fg=MUTED, font=fonts["title"]).pack()
            tk.Label(wrap, text="还没有规则", bg=BG_SURFACE, fg=INK, font=fonts["title"]).pack(pady=4)
            tk.Label(
                wrap,
                text="贴一两个真实的例子，工具会自己找规律。",
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
            ).pack()
            row_btns = tk.Frame(wrap, bg=BG_SURFACE)
            row_btns.pack(pady=10)
            ttk.Button(row_btns, text="新增规则", style="Primary.TButton", command=self.app.new_rule).pack(
                side="left", padx=4
            )
            ttk.Button(row_btns, text="从常用规则库添加", command=self.app.show_library).pack(side="left", padx=4)
        else:
            tree_holder = tk.Frame(pane, bg=BG_SURFACE)
            tree_holder.pack(fill="both", expand=True)
            empty_filter = tk.Frame(pane, bg=BG_SURFACE)
            empty_inner = tk.Frame(empty_filter, bg=BG_SURFACE)
            empty_inner.place(relx=0.5, rely=0.5, anchor="center")
            tk.Label(
                empty_inner,
                text="没有符合条件的规则",
                bg=BG_SURFACE,
                fg=INK,
                font=fonts["bold"],
            ).pack(pady=(0, 8))

            tree = ttk.Treeview(
                tree_holder,
                columns=("on", "name", "kind", "ex", "repl", "act"),
                show="headings",
                selectmode="browse",
            )
            self._rules_tree = tree
            self._tree_context["list"] = id(self.app.ruleset)
            tree.heading("on", text="启用")
            tree.heading("name", text="规则名")
            tree.heading("kind", text="类型")
            tree.heading("ex", text="状态 / 示例")
            tree.heading("repl", text="替换成")
            tree.heading("act", text="操作")
            tree.column("on", width=78, minwidth=70, stretch=False)
            tree.column("name", width=155, minwidth=125, stretch=False)
            tree.column("kind", width=78, minwidth=70, stretch=False)
            tree.column("ex", width=230, minwidth=170, stretch=True)
            tree.column("repl", width=158, minwidth=130, stretch=False)
            tree.column("act", width=128, minwidth=112, stretch=False)

            tree.tag_configure("on", foreground=OK)
            tree.tag_configure("warn", foreground=WARN, background=WARN_BG)
            tree.tag_configure("off", foreground=MUTED)

            vsb = ttk.Scrollbar(tree_holder, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=vsb.set)
            vsb.pack(side="right", fill="y")
            tree.pack(side="left", fill="both", expand=True)

            def _sync_filter_pills() -> None:
                for key, btn in pill_buttons.items():
                    btn.configure(style=("Primary.TButton" if key == self._list_filter else "TButton"))

            def _populate_rules_tree() -> None:
                if not tree.winfo_exists():
                    return
                self._list_query = search_var.get()
                matched = [
                    (i, rule)
                    for i, rule in enumerate(self.app.ruleset.rules)
                    if self._rule_matches_filter(rule)
                ]
                tree.delete(*tree.get_children())
                if not matched:
                    if tree_holder.winfo_manager():
                        tree_holder.pack_forget()
                    if not empty_filter.winfo_manager():
                        empty_filter.pack(fill="both", expand=True)
                else:
                    if empty_filter.winfo_manager():
                        empty_filter.pack_forget()
                    if not tree_holder.winfo_manager():
                        tree_holder.pack(fill="both", expand=True)
                    for i, rule in matched:
                        values, row_tag = self._rule_row_data(i, rule)
                        tree.insert(
                            "",
                            "end",
                            iid=str(i),
                            values=values,
                            tags=(row_tag,),
                        )
                self._update_list_summary(shown=len(matched))

            def _select_filter(key: str) -> None:
                if self._list_filter == key:
                    return
                self._list_filter = key
                _sync_filter_pills()
                _populate_rules_tree()

            def _clear_filters() -> None:
                self._list_filter = "all"
                self._list_query = ""
                if search_var.get() != "":
                    search_var.set("")
                _sync_filter_pills()
                _populate_rules_tree()

            ttk.Button(empty_inner, text="清空筛选", command=_clear_filters).pack()

            for key, label in _LIST_FILTERS:
                btn = ttk.Button(
                    filter_bar,
                    text=label,
                    style=("Primary.TButton" if key == self._list_filter else "TButton"),
                    command=lambda k=key: _select_filter(k),
                )
                btn.pack(side="left", padx=(0, 4))
                pill_buttons[key] = btn

            search_entry = ttk.Entry(filter_bar, textvariable=search_var, width=18)
            search_entry.pack(side="right")
            self._list_search_entry = search_entry
            tk.Label(
                filter_bar,
                text="搜规则名…",
                bg=BG_PAGE,
                fg=INK2,
                font=fonts["small"],
            ).pack(side="right", padx=(8, 4))
            search_var.trace_add("write", lambda *_: _populate_rules_tree())

            _populate_rules_tree()
            self._restore_scroll("list", tree, context_id=id(self.app.ruleset))

            def on_click(event):
                row_id = tree.identify_row(event.y)
                col = tree.identify_column(event.x)
                if not row_id:
                    return
                index = int(row_id)
                if index < 0 or index >= len(self.app.ruleset.rules):
                    return
                rule = self.app.ruleset.rules[index]
                if col == "#1":
                    self.app.toggle_rule(index, not rule.enabled)
                elif col == "#6":
                    cap = rule_capability(rule)
                    if not cap.can_delete:
                        self.app.edit_rule(index)
                        return
                    bbox = tree.bbox(row_id, "act")
                    if not bbox:
                        self.app.edit_rule(index)
                        return
                    primary_w = fonts["small"].measure(cap.action_primary)
                    gap_w = fonts["small"].measure("   ")
                    del_w = fonts["small"].measure("删除")
                    cell_pad = 4
                    split_offset = min(cell_pad + primary_w + gap_w // 2, max(12, bbox[2] - del_w - 2))
                    if event.x < bbox[0] + split_offset:
                        self.app.edit_rule(index)
                    else:
                        self.app.delete_rule(index)

            def on_double_click(event):
                col = tree.identify_column(event.x)
                if col in ("#1", "#6"):
                    return "break"
                row_id = tree.identify_row(event.y)
                if not row_id:
                    return None
                self._edit_selected(tree)
                return None

            def on_space(_event):
                sel = tree.selection()
                row_id = sel[0] if sel else tree.focus()
                if not row_id:
                    return "break"
                try:
                    index = int(row_id)
                except ValueError:
                    return "break"
                if 0 <= index < len(self.app.ruleset.rules):
                    rule = self.app.ruleset.rules[index]
                    self.app.toggle_rule(index, not rule.enabled)
                    try:
                        if tree.winfo_exists() and tree.exists(row_id):
                            tree.selection_set(row_id)
                            tree.focus(row_id)
                            tree.focus_set()
                    except tk.TclError:
                        pass
                return "break"

            def on_return(_event):
                self._edit_selected(tree)
                return "break"

            tree.bind("<Button-1>", on_click)
            tree.bind("<Double-1>", on_double_click)
            tree.bind("<space>", on_space)
            tree.bind("<Return>", on_return)

        tk.Label(
            body,
            text="停用不会删掉规则，只是这次不遮。列表勾选会立即生效并自动保存；进入编辑需点「确定」保存。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
        ).pack(fill="x", anchor="w", pady=(6, 0))

    def _rule_matches_filter(self, rule: Rule) -> bool:
        flt = self._list_filter
        if flt == "enabled" and not rule.enabled:
            return False
        if flt == "attention" and not rule_readiness(rule).needs_attention:
            return False
        if flt == "wordlist" and rule_capability(rule).tier != CAP_WORDLIST:
            return False
        if flt == "builtin" and rule_capability(rule).tier not in (CAP_BUILTIN_LOCKED, CAP_DETECTOR):
            return False
        query = (self._list_query or "").strip().casefold()
        if query and query not in rule.name.casefold():
            return False
        return True

    def _update_list_summary(self, *, shown: int | None = None) -> None:
        summary = self._list_summary_lbl
        if summary is None:
            return
        try:
            if not summary.winfo_exists():
                return
            rules = self.app.ruleset.rules
            n = len(rules)
            on = len(self.app.ruleset.enabled_rules())
            is_filtered = self._list_filter != "all" or bool((self._list_query or "").strip())
            if is_filtered and shown is not None:
                summary.configure(text=f"显示 {shown} / 共 {n} 条 · 启用 {on}")
            else:
                summary.configure(text=f"共 {n} 条 · 启用 {on}")
        except tk.TclError:
            pass

    def _rule_row_data(self, index: int, rule: Rule) -> tuple[tuple[str, str, str, str, str, str], str]:
        cap = rule_capability(rule)
        readiness = rule_readiness(rule)
        modified = self.app.ruleset.is_rule_modified(index, desktop=True)

        on_label = "☑ 启用" if rule.enabled else "☐ 停用"
        name_label = f"{rule.name} · 已改" if modified else rule.name
        if readiness.state == READY_EMPTY:
            ex_label = "⚠ 待填词 · 不会命中"
        elif readiness.state == READY_SAMPLE:
            ex_label = f"⚠ 仅示例词 · {rule.display_example()}"
        elif cap.tier == CAP_DETECTOR:
            ex_label = cap.summary_desc or rule.display_example()
        else:
            ex_label = rule.display_example() or cap.summary_desc

        act_label = f"{cap.action_primary}   删除" if cap.can_delete else cap.action_primary
        if not rule.enabled:
            row_tag = "off"
        elif readiness.needs_attention:
            row_tag = "warn"
        else:
            row_tag = "on"

        return (
            on_label,
            name_label,
            cap.kind_badge,
            ex_label,
            rule.display_replacement(),
            act_label,
        ), row_tag

    def update_list_row(self, index: int) -> bool:
        """Update a single rule row and summary count in place without destroying the table."""
        tree = self._rules_tree
        if tree is None:
            return False
        try:
            if not tree.winfo_exists():
                return False
        except tk.TclError:
            return False
        rules = self.app.ruleset.rules
        if index < 0 or index >= len(rules):
            return False
        iid = str(index)
        try:
            if not tree.exists(iid):
                return False
            top = tree.yview()[0]
            sel = tree.selection()
            focus_item = tree.focus()
            values, row_tag = self._rule_row_data(index, rules[index])
            tree.item(iid, values=values, tags=(row_tag,))
            if sel:
                tree.selection_set(sel)
            if focus_item and tree.exists(focus_item):
                tree.focus(focus_item)
            tree.yview_moveto(top)
        except tk.TclError:
            return False
        self._update_list_summary(shown=len(tree.get_children()))
        return True

    def _edit_selected(self, tree) -> None:
        sel = tree.selection()
        if sel:
            self.app.edit_rule(int(sel[0]))

    def _eval(self):
        return evaluate_edit_form(self.app)

    def _paint_hits(self, widget, hits) -> None:
        paint_hits(widget, hits)

    def _lib(self, *, restore_scroll: bool = False) -> None:
        self._head("常用规则库")
        fonts = self.app.fonts
        items = common_library()
        checked = self.app.lib_checked
        if len(checked) != len(items):
            checked = [item.default_checked for item in items]
            self.app.lib_checked = checked

        mains = library_main_items(items)
        n = sum(1 for item, on in zip(items, checked) if on and not item.is_subitem)
        sub_n = sum(1 for item, on in zip(items, checked) if on and item.is_subitem)
        extra = f"，另选了备选子项 {sub_n} 个" if sub_n else ""
        total = n + sub_n

        # Pack footer BEFORE body so bottom-right buttons never clip at 960x640
        inner, actions = action_footer(self.frame)
        fit_label(
            inner,
            (
                f"已选 {n} / {len(mains)} 条{extra}。"
                "「字母加数字」从属「方案号清单」，「15 位旧身份证号」从属「身份证号」，不单独占条数。"
            ),
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            actions,
            text=f"添加到我的规则（{total} 条）",
            style="Primary.TButton",
            command=self.app.add_library,
            state=("normal" if total else "disabled"),
        ).pack(side="right", fill="y")
        ttk.Button(actions, text="取消", command=lambda: self.app.show_rules_page("list")).pack(
            side="right", padx=(0, 8)
        )

        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        fit_label(
            body,
            "勾上要用的，点「添加到我的规则」。例子都是占位的，加进去后可以再改。方案号清单、申办方、药名是业务词表：每行写一个词（或一个号）就行。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", pady=(0, 8))
        pane = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)
        tree = ttk.Treeview(pane, columns=("ck", "name", "kind", "ex", "def"), show="headings")
        self._lib_tree = tree
        self._tree_context["lib"] = id(self.app.ruleset)
        tree.heading("ck", text="选")
        tree.heading("name", text="规则")
        tree.heading("kind", text="类型")
        tree.heading("ex", text="例子")
        tree.heading("def", text="默认 / 提醒")
        tree.column("ck", width=40, minwidth=36, stretch=False, anchor="center")
        tree.column("name", width=185, minwidth=150, stretch=False)
        tree.column("kind", width=78, minwidth=70, stretch=False)
        tree.column("ex", width=210, minwidth=160, stretch=True)
        tree.column("def", width=275, minwidth=220, stretch=False)
        tree.tag_configure("off", foreground=MUTED)
        existing_names = set(self.app.ruleset.names())
        parent_on = {
            item.name: bool(checked[i]) for i, item in enumerate(items) if not item.is_subitem
        }
        for i, item in enumerate(items):
            gated = item.is_subitem and not parent_on.get(item.parent_name, False)
            if gated:
                mark = "—"
            else:
                mark = "☑" if checked[i] else "☐"
            display = f"└ {item.name}" if item.is_subitem else item.name
            cap = rule_capability(
                Rule(
                    name=item.name,
                    kind=item.kind,
                    terms=list(item.terms),
                    placeholder=item.placeholder,
                    pattern=item.pattern,
                    replacement=item.replacement,
                )
            )
            if item.kind == KIND_DETECTOR:
                placeholder = DETECTOR_REPLACEMENT_TEXT
            else:
                placeholder = item.replacement or redaction_label(item.name)

            if item.is_subitem:
                if gated:
                    note = f"⚠ 需先勾「{item.parent_name}」"
                else:
                    note = f"⚠ 可能误伤 · {placeholder}"
            else:
                prefix = "默认勾上" if item.default_checked else "同事自己开"
                note = f"{prefix} · {placeholder}"
            if item.name in existing_names:
                note = f"✓ 已添加 · {note}"

            tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    mark,
                    display,
                    cap.kind_badge,
                    item.example,
                    note,
                ),
                tags=("off" if gated else ()),
            )
        vsb = ttk.Scrollbar(pane, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        if restore_scroll:
            self._restore_scroll("lib", tree, context_id=id(self.app.ruleset))

        fit_label(
            body,
            f"字母加数字：⚠ {HINT_LETTER_DIGIT}。至少 2 个字母 + 3～4 位数字，可带横杠和后缀；默认不勾，需先勾「方案号清单」。",
            bg=BG_PAGE,
            fg=WARN,
            font=fonts["small"],
        ).pack(fill="x", pady=(6, 0))
        fit_label(
            body,
            f"15 位旧身份证号：⚠ {HINT_ID15}。",
            bg=BG_PAGE,
            fg=WARN,
            font=fonts["small"],
        ).pack(fill="x", pady=(2, 0))

        def toggle(event):
            row_id = tree.identify_row(event.y)
            if not row_id:
                return
            self.app.toggle_library(int(row_id))

        tree.bind("<Button-1>", toggle)

    def _import(self) -> None:
        self._head("导入规则")
        fonts = self.app.fonts
        preview = self.app.import_preview
        if preview is None or preview.failed:
            inner, actions = action_footer(self.frame)
            ttk.Button(
                actions,
                text="返回",
                style="Primary.TButton",
                command=lambda: self.app.show_rules_page("list"),
            ).pack(side="right")

            body = tk.Frame(self.frame, bg=BG_PAGE)
            body.pack(fill="both", expand=True, padx=12, pady=8)
            msg = preview.message if preview else MSG_IMPORT_FAIL
            bar = tk.Frame(body, bg=BAD_BG, highlightthickness=1, highlightbackground=BAD)
            bar.pack(fill="x")
            tk.Label(
                bar,
                text="✕ " + msg,
                bg=BAD_BG,
                fg=BAD,
                font=fonts["small"],
                wraplength=760,
                justify="left",
            ).pack(side="left", padx=12, pady=8)
            ttk.Button(bar, text="重新选择文件…", command=self.app.browse_import).pack(side="right", padx=8)
            return

        n = preview.will_import_count()
        inner, actions = action_footer(self.frame)
        foot_lbl = tk.Label(
            inner,
            text=MSG_IMPORT_FOOT.format(n=n),
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
        )
        foot_lbl.pack(side="left")
        confirm_btn = ttk.Button(
            actions,
            text=f"确认导入（{n} 条）",
            style="Primary.TButton",
            command=self.app.confirm_import,
            state=("normal" if n else "disabled"),
        )
        confirm_btn.pack(side="right", fill="y")
        ttk.Button(actions, text="取消", command=lambda: self.app.show_rules_page("list")).pack(
            side="right", padx=(0, 8)
        )

        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        tk.Label(
            body,
            text=f"文件：{preview.path}　先看一遍，点「确认导入」才会写入。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(anchor="w")
        counts = tk.Frame(body, bg=BG_PAGE)
        counts.pack(fill="x", pady=8)
        tk.Label(counts, text=f"＋ 新增 {preview.new_count} 条", bg=BG_PAGE, fg=OK, font=fonts["small"]).pack(
            side="left", padx=(0, 16)
        )
        tk.Label(counts, text=f"⚠ 重名 {preview.dup_count} 条", bg=BG_PAGE, fg=WARN, font=fonts["small"]).pack(
            side="left", padx=(0, 16)
        )
        tk.Label(counts, text=f"✕ 无效 {preview.bad_count} 条", bg=BG_PAGE, fg=BAD, font=fonts["small"]).pack(
            side="left"
        )
        pane = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)
        tree = ttk.Treeview(
            pane,
            columns=("st", "name", "ex", "how", "note"),
            show="headings",
            selectmode="extended",
        )
        self._import_tree = tree
        tree.heading("st", text="状态")
        tree.heading("name", text="规则名")
        tree.heading("ex", text="例子")
        tree.heading("how", text="怎么处理")
        tree.heading("note", text="原因 / 备注")
        tree.column("st", width=82, minwidth=72, stretch=False)
        tree.column("name", width=130, minwidth=105, stretch=False)
        tree.column("ex", width=180, minwidth=140, stretch=True)
        tree.column("how", width=116, minwidth=100, stretch=False)
        tree.column("note", width=210, minwidth=160, stretch=True)
        tree.tag_configure("new", foreground=OK)
        tree.tag_configure("dup", foreground=WARN)
        tree.tag_configure("bad", foreground=BAD)

        def _row_cells(item) -> tuple[str, str, str]:
            if item.status == "new":
                return "＋ 新增", "直接导入", ""
            if item.status == "dup":
                target = item.rename_to or f"{item.name} (2)"
                note_text = f"改名为「{target}」" if item.action == DUP_RENAME else ""
                return "⚠ 重名", item.action, note_text
            return "✕ 无效", "无法导入，已跳过", (item.error or "规则内容无效")

        for i, item in enumerate(preview.items):
            st, how_text, note_text = _row_cells(item)
            row_tag = item.status if item.status in ("new", "dup", "bad") else "bad"
            tree.insert(
                "",
                "end",
                iid=str(i),
                values=(st, item.name, item.example, how_text, note_text),
                tags=(row_tag,),
            )

        vsb = ttk.Scrollbar(pane, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        action_row = tk.Frame(body, bg=BG_PAGE)
        action_row.pack(fill="x", pady=6)
        tk.Label(action_row, text="选中重名行后选择怎么处理：", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            side="left"
        )
        how = tk.StringVar(value=DUP_SKIP)
        self._vars.append(how)
        box = ttk.Combobox(
            action_row,
            values=[DUP_SKIP, DUP_RENAME, DUP_OVERWRITE],
            textvariable=how,
            state="disabled",
            width=12,
        )
        box.pack(side="left", padx=8)

        def _sync_footer() -> None:
            cnt = preview.will_import_count()
            foot_lbl.configure(text=MSG_IMPORT_FOOT.format(n=cnt))
            confirm_btn.configure(
                text=f"确认导入（{cnt} 条）",
                state=("normal" if cnt else "disabled"),
            )

        def _selected_dup_indices() -> list[int]:
            indices: list[int] = []
            for row_id in tree.selection():
                try:
                    idx = int(row_id)
                except ValueError:
                    continue
                if 0 <= idx < len(preview.items) and preview.items[idx].status == "dup":
                    indices.append(idx)
            return indices

        def _sync_selection(_e=None) -> None:
            dups = _selected_dup_indices()
            if not dups:
                box.configure(state="disabled")
                return
            box.configure(state="readonly")
            first_action = preview.items[dups[0]].action
            if how.get() != first_action:
                how.set(first_action)

        def _apply_item_action(index: int, action: str) -> None:
            item = preview.items[index]
            item.action = action
            _st, how_text, note_text = _row_cells(item)
            iid = str(index)
            if tree.exists(iid):
                tree.set(iid, "how", how_text)
                tree.set(iid, "note", note_text)

        def apply_how(_e=None) -> None:
            dups = _selected_dup_indices()
            if not dups:
                return
            chosen = how.get()
            for idx in dups:
                _apply_item_action(idx, chosen)
            _sync_footer()

        def apply_batch(action: str) -> None:
            for idx, item in enumerate(preview.items):
                if item.status == "dup":
                    _apply_item_action(idx, action)
            _sync_selection()
            _sync_footer()

        tree.bind("<<TreeviewSelect>>", _sync_selection)
        box.bind("<<ComboboxSelected>>", apply_how)

        if preview.dup_count > 1:
            batch_box = tk.Frame(action_row, bg=BG_PAGE)
            batch_box.pack(side="right")
            ttk.Button(batch_box, text="重名全部跳过", command=lambda: apply_batch(DUP_SKIP)).pack(
                side="left", padx=(0, 4)
            )
            ttk.Button(batch_box, text="重名全部改名", command=lambda: apply_batch(DUP_RENAME)).pack(
                side="left", padx=(0, 4)
            )
            ttk.Button(batch_box, text="重名全部覆盖", command=lambda: apply_batch(DUP_OVERWRITE)).pack(
                side="left"
            )

    def heading_rects(self) -> list[tuple[int, int, int, int]]:
        """Root boxes of each rules-table heading, from the column's left to its right.

        The bottom edge is the top of the first data row, so the whole heading
        strip (状态 / 示例, 操作, and the rest) is included, including padding between
        the heading text and the first row.
        """
        tree = self._rules_tree
        if tree is None:
            return []
        try:
            if not tree.winfo_exists():
                return []
        except tk.TclError:
            return []
        tree.update_idletasks()
        kids = tree.get_children()
        if not kids:
            return []
        row = tree.bbox(kids[0])
        if not row or row[1] <= 0:
            return []
        header_bottom = row[1]
        rx = tree.winfo_rootx()
        ry = tree.winfo_rooty()
        rects = []
        for col in tree.cget("columns"):
            cell = tree.bbox(kids[0], col)
            if not cell or cell[2] <= 0:
                continue
            rects.append((rx + cell[0], ry, rx + cell[0] + cell[2], ry + header_bottom))
        if rects:
            return rects
        return [(rx, ry, rx + max(tree.winfo_width(), 1), ry + header_bottom)]

    def first_row_rects(self) -> list[tuple[int, int, int, int]]:
        """Root boxes of every cell in the first data row, column order.

        Includes 替换成 and 操作. The menu must miss all of them.
        """
        tree = self._rules_tree
        if tree is None:
            return []
        try:
            if not tree.winfo_exists():
                return []
        except tk.TclError:
            return []
        tree.update_idletasks()
        kids = tree.get_children()
        if not kids:
            return []
        rx = tree.winfo_rootx()
        ry = tree.winfo_rooty()
        rects = []
        for col in tree.cget("columns"):
            cell = tree.bbox(kids[0], col)
            if not cell or cell[2] <= 0 or cell[3] <= 0:
                continue
            rects.append((rx + cell[0], ry + cell[1], rx + cell[0] + cell[2], ry + cell[1] + cell[3]))
        return rects

    def action_rects(self) -> list[tuple[int, int, int, int]]:
        """Root box of the 操作 column from the first data row down.

        「修改」「删除」 live in that column. The menu must miss the first
        row's cell and the same cells on the rows under it.
        """
        tree = self._rules_tree
        if tree is None:
            return []
        try:
            if not tree.winfo_exists():
                return []
        except tk.TclError:
            return []
        tree.update_idletasks()
        kids = tree.get_children()
        if not kids:
            return []
        cell = tree.bbox(kids[0], "act")
        if not cell or cell[2] <= 0 or cell[3] <= 0:
            return []
        rx = tree.winfo_rootx()
        ry = tree.winfo_rooty()
        x1 = rx + cell[0]
        y1 = ry + cell[1]
        y2 = ry + max(tree.winfo_height(), cell[1] + cell[3])
        return [(x1, y1, x1 + cell[2], y2)]

    def _open_menu_gap(self, height: int = 0) -> None:
        """Retained for API compatibility; popup never pushes the table down."""
        return

    def _close_menu_gap(self) -> None:
        gap = self._menu_gap
        if gap is not None:
            try:
                if gap.winfo_exists() and gap.winfo_manager():
                    gap.pack_forget()
                    gap.configure(height=1)
                    gap.update_idletasks()
            except tk.TclError:
                pass
        menu = self._more_menu
        if menu is not None and getattr(menu, "is_open", False):
            try:
                menu.unpost()
            except tk.TclError:
                pass

    def _on_more_unmap(self) -> None:
        if self._placing_menu:
            return
        gap = self._menu_gap
        if gap is not None:
            try:
                if gap.winfo_exists() and gap.winfo_manager():
                    gap.pack_forget()
                    gap.configure(height=1)
            except tk.TclError:
                pass

    def _toggle_more_menu(self) -> None:
        menu = self._more_menu
        if menu is not None and getattr(menu, "is_open", False):
            menu.unpost()
            return
        self.post_more_menu()

    def post_more_menu(self) -> None:
        btn = self._more_btn
        menu = self._more_menu
        if btn is None or menu is None:
            return
        self._placing_menu = True
        try:
            btn.update_idletasks()
            root = btn.winfo_toplevel()
            root.update_idletasks()
            menu.update_idletasks()
            width = max(menu.winfo_reqwidth(), 1)
            height = max(menu.winfo_reqheight(), 1)
            headings = self.heading_rects()
            x, y = place_more_menu(
                button=(btn.winfo_rootx(), btn.winfo_rooty(), btn.winfo_width(), btn.winfo_height()),
                menu_size=(width, height),
                window=(root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height()),
                headings=headings,
                avoid=self.action_rects() + self.first_row_rects(),
            )
            menu.post(x, y, width=width, height=height)
        finally:
            self._placing_menu = False
