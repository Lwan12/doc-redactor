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
    CAP_DETECTOR,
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


class RulesView:
    def __init__(self, app) -> None:
        self.app = app
        self.frame = ttk.Frame(app.container)
        self._eval_job = None
        self._test = None
        self._msg = None
        self._more_menu = None
        self._more_btn = None
        self._rules_tree = None
        self._menu_gap = None
        self._menu_pane = None
        self._placing_menu = False

    def present(self) -> None:
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self._cancel_jobs()
        self.frame.pack_forget()

    def _cancel_jobs(self) -> None:
        if self._eval_job is not None:
            try:
                self.app.root.after_cancel(self._eval_job)
            except tk.TclError:
                pass
            self._eval_job = None

    def refresh(self) -> None:
        self._cancel_jobs()
        for child in self.frame.winfo_children():
            child.destroy()
        page = self.app.rules_page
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
            self._lib()
        elif page == "import":
            self._import()
        else:
            self._list()

    def _head(self, title: str) -> tk.Frame:
        fonts = self.app.fonts
        head = tk.Frame(self.frame, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        head.pack(fill="x")
        inner = tk.Frame(head, bg=BG_SURFACE)
        inner.pack(fill="x", padx=12, pady=8)
        tk.Label(inner, text=title, bg=BG_SURFACE, fg=INK, font=fonts["title"]).pack(side="left", padx=12)
        if self.app.save_failed and self.app.rules_page == "list":
            fail = tk.Frame(self.frame, bg=WARN_BG)
            fail.pack(fill="x")
            row = tk.Frame(fail, bg=WARN_BG)
            row.pack(fill="x", padx=12, pady=6)
            tk.Label(
                row,
                text="⚠ " + MSG_SAVE_FAIL,
                bg=WARN_BG,
                fg=WARN,
                font=fonts["small"],
                anchor="w",
                wraplength=560,
                justify="left",
            ).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="导出…", command=self.app.export_rules_dialog).pack(side="right")
            ttk.Button(row, text=MSG_OPEN_DIR, command=self.app.open_settings_location).pack(side="right", padx=6)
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
        elif self.app.rules_page == "words" and self.app.word_form.get("snap") is not None:
            snap_at = self.app.word_form.get("snap_at") or 0
            if snap_at and time.monotonic() - snap_at >= UNDO_TTL_SECONDS:
                self.app.word_form["snap"] = None
                self.app.word_form["snap_at"] = None
            else:
                tk.Label(inner, text="上一步可撤销", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(
                    side="right", padx=8
                )
                ttk.Button(inner, text="撤销", command=self.app.undo_words).pack(side="right")
        return head

    def _list(self) -> None:
        self._head("规则设置")
        fonts = self.app.fonts

        # Pack footer BEFORE body so bottom-right buttons never clip at 960x640
        inner, actions = action_footer(self.frame)
        tk.Label(
            inner,
            text=MSG_PERSIST_FOOT,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
            wraplength=640,
            justify="left",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(actions, text="‹ 返回", command=self.app.rules_back).pack(side="right")
        ttk.Button(actions, text=MSG_OPEN_DIR, command=self.app.open_settings_location).pack(side="right", padx=(0, 8))
        if self.app.settings_open_msg:
            tk.Label(
                inner,
                text=self.app.settings_open_msg,
                bg=BG_SURFACE,
                fg=OK,
                font=fonts["small"],
            ).pack(side="right", padx=8)

        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)

        bar = tk.Frame(body, bg=BG_PAGE)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="新增规则", style="Primary.TButton", command=self.app.new_rule).pack(side="left")
        ttk.Button(bar, text="新增词表", command=self.app.new_words).pack(side="left", padx=6)
        ttk.Button(bar, text="从常用规则库添加", command=self.app.show_library).pack(side="left")
        ttk.Button(bar, text="导入…", command=self.app.browse_import).pack(side="left", padx=6)
        ttk.Button(bar, text="导出…", command=self.app.export_rules_dialog).pack(side="left")
        more = ttk.Button(bar, text="更多 ▾", command=self.post_more_menu)
        more.pack(side="right")
        menu = tk.Menu(self.app.root, tearoff=0)
        menu.add_command(label=MSG_RESET_MENU, command=self.app.ask_restore_defaults)
        menu.bind("<Unmap>", lambda _e: self._on_more_unmap())
        self._more_btn = more
        self._more_menu = menu
        n = len(self.app.ruleset.rules)
        on = len(self.app.ruleset.enabled_rules())
        tk.Label(bar, text=f"共 {n} 条 · 启用 {on}", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            side="right", padx=8
        )

        self._rules_tree = None
        gap = tk.Frame(body, bg=BG_PAGE, height=1)
        gap.pack_propagate(False)
        self._menu_gap = gap  # not packed until the menu opens

        pane_wrap = tk.Frame(body, bg=BG_PAGE)
        pane_wrap.pack(fill="both", expand=True)
        self._menu_pane = pane_wrap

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
            tree = ttk.Treeview(
                pane,
                columns=("on", "name", "kind", "ex", "repl", "act"),
                show="headings",
                selectmode="browse",
            )
            self._rules_tree = tree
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

            for i, rule in enumerate(self.app.ruleset.rules):
                cap = rule_capability(rule)
                readiness = rule_readiness(rule)
                modified = self.app.ruleset.is_rule_modified(i, desktop=True)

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

                tree.insert(
                    "",
                    "end",
                    iid=str(i),
                    values=(
                        on_label,
                        name_label,
                        cap.kind_badge,
                        ex_label,
                        rule.display_replacement(),
                        act_label,
                    ),
                    tags=(row_tag,),
                )

            vsb = ttk.Scrollbar(pane, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=vsb.set)
            vsb.pack(side="right", fill="y")
            tree.pack(side="left", fill="both", expand=True)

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
                    self.refresh()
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
                    split_offset = max(18, min(6 + primary_w + gap_w // 2, max(18, bbox[2] - 24)))
                    if event.x < bbox[0] + split_offset:
                        self.app.edit_rule(index)
                    else:
                        self.app.delete_rule(index)

            tree.bind("<Button-1>", on_click)
            tree.bind("<Double-1>", lambda _e: self._edit_selected(tree))

        tk.Label(
            body,
            text="停用不会删掉规则，只是这次不遮。列表勾选会立即生效并自动保存；进入编辑需点「确定」保存。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
        ).pack(fill="x", anchor="w", pady=(6, 0))

    def _edit_selected(self, tree) -> None:
        sel = tree.selection()
        if sel:
            self.app.edit_rule(int(sel[0]))

    def _eval(self):
        return evaluate_edit_form(self.app)

    def _paint_hits(self, widget, hits) -> None:
        paint_hits(widget, hits)

    def _lib(self) -> None:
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
        tk.Label(
            inner,
            text=(
                f"已选 {n} / {len(mains)} 条{extra}。"
                "「字母加数字」从属「方案号清单」，「15 位旧身份证号」从属「身份证号」，不单独占条数。"
            ),
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            wraplength=600,
            justify="left",
            anchor="w",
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
        tree.heading("ck", text="选")
        tree.heading("name", text="规则")
        tree.heading("kind", text="类型")
        tree.heading("ex", text="例子")
        tree.heading("def", text="默认 / 提醒")
        tree.column("ck", width=40, minwidth=36, stretch=False, anchor="center")
        tree.column("name", width=185, minwidth=150, stretch=False)
        tree.column("kind", width=78, minwidth=70, stretch=False)
        tree.column("ex", width=210, minwidth=160, stretch=True)
        tree.column("def", width=250, minwidth=200, stretch=False)
        tree.tag_configure("off", foreground=MUTED)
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
        tk.Label(
            inner,
            text=MSG_IMPORT_FOOT.format(n=n),
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
        ).pack(side="left")
        ttk.Button(
            actions,
            text=f"确认导入（{n} 条）",
            style="Primary.TButton",
            command=self.app.confirm_import,
            state=("normal" if n else "disabled"),
        ).pack(side="right", fill="y")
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
        tree = ttk.Treeview(pane, columns=("st", "name", "ex", "how"), show="headings")
        tree.heading("st", text="状态")
        tree.heading("name", text="规则名")
        tree.heading("ex", text="例子")
        tree.heading("how", text="怎么处理")
        tree.column("st", width=90, stretch=False)
        tree.column("name", width=140, stretch=False)
        tree.column("ex", width=200, stretch=True)
        tree.column("how", width=140, stretch=False)
        for i, item in enumerate(preview.items):
            if item.status == "new":
                st, how_text = "＋ 新增", "直接导入"
            elif item.status == "dup":
                st, how_text = "⚠ 重名", item.action
            else:
                st, how_text = "✕ 无效", "无法导入，已跳过"
            tree.insert("", "end", iid=str(i), values=(st, item.name, item.example, how_text))
        tree.pack(fill="both", expand=True)
        action_row = tk.Frame(body, bg=BG_PAGE)
        action_row.pack(fill="x", pady=6)
        tk.Label(action_row, text="选中重名行后选择怎么处理：", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            side="left"
        )
        how = tk.StringVar(value=DUP_SKIP)
        box = ttk.Combobox(
            action_row,
            values=[DUP_SKIP, DUP_RENAME, DUP_OVERWRITE],
            textvariable=how,
            state="readonly",
            width=12,
        )
        box.pack(side="left", padx=8)

        def apply_how(_e=None):
            sel = tree.selection()
            if not sel:
                return
            i = int(sel[0])
            item = preview.items[i]
            if item.status != "dup":
                return
            item.action = how.get()
            self.refresh()

        box.bind("<<ComboboxSelected>>", apply_how)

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

    def _open_menu_gap(self, height: int) -> None:
        gap = self._menu_gap
        if gap is None:
            return
        try:
            if not gap.winfo_exists():
                return
            gap.configure(height=max(int(height), 1))
            if not gap.winfo_manager():
                gap.pack(fill="x", before=self._menu_pane)
            gap.update_idletasks()
        except tk.TclError:
            return

    def _close_menu_gap(self) -> None:
        gap = self._menu_gap
        if gap is None:
            return
        try:
            if gap.winfo_exists():
                gap.pack_forget()
                gap.configure(height=1)
                gap.update_idletasks()
        except tk.TclError:
            return

    def _on_more_unmap(self) -> None:
        if self._placing_menu:
            return
        self._close_menu_gap()

    def post_more_menu(self) -> None:
        btn = self._more_btn
        menu = self._more_menu
        if btn is None or menu is None:
            return
        btn.update_idletasks()
        root = btn.winfo_toplevel()
        root.update_idletasks()
        self._placing_menu = True
        try:
            # A menu reports width 1 until it has been posted once.
            y0 = btn.winfo_rooty() + btn.winfo_height()
            menu.post(btn.winfo_rootx(), y0)
            menu.update_idletasks()
            width = max(menu.winfo_width(), menu.winfo_reqwidth(), 1)
            height = max(menu.winfo_height(), menu.winfo_reqheight(), 1)
            menu.unpost()
            # Push the table down so the slot under the button is empty.
            self._open_menu_gap(height + 4)
            root.update_idletasks()
            root.update()

            def place(mw: int, mh: int) -> tuple[int, int]:
                headings = self.heading_rects()
                if self._rules_tree is not None and not headings:
                    root.update()
                    headings = self.heading_rects()
                return place_more_menu(
                    button=(btn.winfo_rootx(), btn.winfo_rooty(), btn.winfo_width(), btn.winfo_height()),
                    menu_size=(mw, mh),
                    window=(root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height()),
                    headings=headings,
                    avoid=self.action_rects() + self.first_row_rects(),
                )

            x, y = place(width, height)
            menu.post(x, y)
            menu.update_idletasks()
            actual_w = max(menu.winfo_width(), width)
            actual_h = max(menu.winfo_height(), height)
            if (actual_w, actual_h) != (width, height):
                self._open_menu_gap(actual_h + 4)
                root.update_idletasks()
                x, y = place(actual_w, actual_h)
                menu.unpost()
                menu.post(x, y)
        finally:
            self._placing_menu = False
