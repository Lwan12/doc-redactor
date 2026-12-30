"""Rules list, new/edit form, wordlist, library, import, export."""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

from doc_redactor.gui.theme import (
    action_footer,
    BG_INSET,
    BG_PAGE,
    BG_SURFACE,
    BD,
    HL,
    INK,
    INK2,
    LINE,
    LINE2,
    MUTED,
    PLACE,
    fit_label,
)
from doc_redactor.engine import redaction_label
from doc_redactor.pdf_redactor import MSG_REPL_HINT
from doc_redactor.pattern_guess import (
    TEMPLATES,
    TestHit,
    evaluate_rule_form,
)
from doc_redactor.persist import (
    MSG_IMPORT_FOOT,
    MSG_OPEN_DIR,
    MSG_PERSIST_FOOT,
    MSG_RESET_MENU,
    MSG_SAVE_FAIL,
)
from doc_redactor.rule_ux import (
    ACTION_TOGGLE_ONLY,
    apply_replacement_preview,
    case_sensitive_locked,
    readiness_label,
    row_actions,
    tier_label,
)
from doc_redactor.ruleset import (
    DUP_OVERWRITE,
    DUP_RENAME,
    DUP_SKIP,
    HINT_LETTER_DIGIT,
    HINT_ID15,
    KIND_DETECTOR, KIND_WORDLIST,
    LETTER_DIGIT_NAME,
    MSG_IMPORT_FAIL,
    MSG_PLAN_EMPTY,
    PROTOCOL_LIST_NAME,
    UNDO_TTL_SECONDS,
    common_library,
    find_word_hits,
    library_main_items,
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
        self._live_test = None
        self._live_msg = None
        self._live_msg_bar = None
        self._live_save = None
        self._live_hit = None
        self._live_after = None
        self._live_desc = None
        self._live_why = None
        self._live_word_test = None
        self._live_word_hit = None
        self._live_add = None
        self._live_examples = None
        self._dup_was = None

    def present(self) -> None:
        self.frame.pack(fill="both", expand=True)
        self.refresh()

    def hide(self) -> None:
        self.frame.pack_forget()

    def refresh(self) -> None:
        for child in self.frame.winfo_children():
            child.destroy()
        page = self.app.rules_page
        if page == "list":
            self._list()
        elif page == "edit":
            self._edit()
        elif page == "words":
            self._words()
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
            fail = tk.Frame(self.frame, bg="#fdf1e5")
            fail.pack(fill="x")
            row = tk.Frame(fail, bg="#fdf1e5")
            row.pack(fill="x", padx=12, pady=6)
            tk.Label(
                row,
                text="⚠ " + MSG_SAVE_FAIL,
                bg="#fdf1e5",
                fg="#c04700",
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
                tk.Label(inner, text="上一步可撤销", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="right", padx=8)
                ttk.Button(inner, text="撤销", command=self.app.undo_words).pack(side="right")
        return head

    def _list(self) -> None:
        self._head("规则设置")
        fonts = self.app.fonts
        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        bar = tk.Frame(body, bg=BG_PAGE)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="新增规则", style="Primary.TButton", command=self.app.new_rule).pack(side="left")
        ttk.Button(bar, text="新增词表", command=self.app.new_words).pack(side="left", padx=6)
        ttk.Button(bar, text="从常用规则库添加", command=self.app.show_library).pack(side="left")
        more = ttk.Button(bar, text="更多 ▾", command=self.post_more_menu)
        more.pack(side="right")
        menu = tk.Menu(self.app.root, tearoff=0)
        menu.add_command(label="导入…", command=self.app.browse_import)
        menu.add_command(label="导出…", command=self.app.export_rules_dialog)
        menu.add_separator()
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
        pane = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)
        self._menu_pane = pane
        if not self.app.ruleset.rules:
            wrap = tk.Frame(pane, bg=BG_SURFACE)
            wrap.place(relx=0.5, rely=0.5, anchor="center")
            tk.Label(wrap, text="＋", bg=BG_SURFACE, fg=MUTED, font=fonts["title"]).pack()
            tk.Label(wrap, text="还没有规则", bg=BG_SURFACE, fg=INK, font=fonts["title"]).pack(pady=4)
            tk.Label(wrap, text="贴一两个真实的例子，工具会自己找规律。", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack()
            row = tk.Frame(wrap, bg=BG_SURFACE)
            row.pack(pady=10)
            ttk.Button(row, text="新增规则", style="Primary.TButton", command=self.app.new_rule).pack(side="left", padx=4)
            ttk.Button(row, text="从常用规则库添加", command=self.app.show_library).pack(side="left", padx=4)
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
            tree.heading("ex", text="例子")
            tree.heading("repl", text="替换成")
            tree.heading("act", text="操作")
            tree.column("on", width=80, stretch=False)
            tree.column("name", width=130, stretch=False)
            tree.column("kind", width=120, stretch=False)
            tree.column("ex", width=180, stretch=True)
            tree.column("repl", width=130, stretch=False)
            tree.column("act", width=140, stretch=False)
            tree.tag_configure("on", foreground="#008035")
            tree.tag_configure("off", foreground=MUTED)
            for i, rule in enumerate(self.app.ruleset.rules):
                on_label = "☑ ✓ 启用" if rule.enabled else "☐ ⊘ 停用"
                actions = row_actions(rule)
                ready = readiness_label(rule)
                ex = rule.display_example()
                if ready:
                    ex = f"{ready} · {ex}"
                tree.insert(
                    "",
                    "end",
                    iid=str(i),
                    values=(
                        on_label,
                        rule.name,
                        tier_label(rule),
                        ex,
                        rule.replacement_text() if actions.primary != ACTION_TOGGLE_ONLY else "—",
                        actions.cell_text(),
                    ),
                    tags=("on" if rule.enabled else "off",),
                )
            tree.pack(fill="both", expand=True)

            def on_click(event):
                row = tree.identify_row(event.y)
                col = tree.identify_column(event.x)
                if not row:
                    return
                index = int(row)
                if col == "#1":
                    self.app.toggle_rule(index, not self.app.ruleset.rules[index].enabled)
                    self.refresh()
                elif col == "#6":
                    actions = row_actions(self.app.ruleset.rules[index])
                    if actions.primary == ACTION_TOGGLE_ONLY:
                        return
                    x = event.x
                    bbox = tree.bbox(row, "act")
                    if not actions.allow_delete:
                        self.app.edit_rule(index)
                        return
                    if bbox and x < bbox[0] + bbox[2] / 2:
                        self.app.edit_rule(index)
                    else:
                        self.app.delete_rule(index)

            tree.bind("<Button-1>", on_click)
            tree.bind("<Double-1>", lambda e: self._edit_selected(tree))
        tk.Label(
            body,
            text="停用不会删掉规则，只是这次不遮。启用和停用会马上改好，并自动保存。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(anchor="w", pady=(8, 0))
        inner, actions = action_footer(self.frame)
        tk.Label(
            inner,
            text=MSG_PERSIST_FOOT,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            anchor="w",
            wraplength=680,
            justify="left",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(actions, text="‹ 返回", command=self.app.rules_back).pack(side="right")
        ttk.Button(actions, text=MSG_OPEN_DIR, command=self.app.open_settings_location).pack(side="right", padx=(0, 8))
        if self.app.settings_open_msg:
            tk.Label(
                inner,
                text=self.app.settings_open_msg,
                bg=BG_SURFACE,
                fg="#008035",
                font=fonts["small"],
            ).pack(side="right", padx=8)

    def _edit_selected(self, tree) -> None:
        sel = tree.selection()
        if sel:
            self.app.edit_rule(int(sel[0]))

    def _edit(self) -> None:
        form = self.app.rule_form
        title = "修改规则" if form.get("index") is not None else "新增规则"
        self._head(title)
        fonts = self.app.fonts
        ev = self._eval()
        body = tk.Frame(self.frame, bg=BG_PAGE)
        cols = tk.Frame(body, bg=BG_PAGE)
        cols.pack(fill="both", expand=True, padx=12, pady=8)
        cols.columnconfigure(0, weight=1)
        cols.columnconfigure(1, weight=1)
        left = tk.Frame(cols, bg=BG_PAGE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        right = tk.Frame(cols, bg=BG_PAGE)
        right.grid(row=0, column=1, sticky="nsew")

        def row(parent, label):
            r = tk.Frame(parent, bg=BG_PAGE)
            r.pack(fill="x", pady=4)
            tk.Label(r, text=label, bg=BG_PAGE, fg=INK2, font=fonts["small"], width=10, anchor="e").pack(side="left")
            cell = tk.Frame(r, bg=BG_PAGE)
            cell.pack(side="left", fill="x", expand=True, padx=8)
            return cell

        name_var = tk.StringVar(value=form.get("name", ""))
        name_cell = row(left, "规则名")
        name_entry = ttk.Entry(name_cell, textvariable=name_var)
        name_entry.pack(fill="x")
        if ev.duplicate and not form.get("overwrite"):
            name_entry.configure()  # keep
        name_var.trace_add("write", lambda *_: self._set("name", name_var.get()))

        if form.get("locked_system"):
            name_entry.configure(state="disabled")
            fit_label(
                left,
                "识别方式由系统锁定，防改坏。这里只能改替换文字；开关请回列表点启用。",
                bg=BG_PAGE,
                fg="#c04700",
                font=fonts["small"],
            ).pack(fill="x", anchor="w", pady=6)
            repl_cell = row(left, "替换成")
            repl = tk.StringVar(value=form.get("replacement") or redaction_label(form.get("name") or "规则名"))
            ttk.Entry(repl_cell, textvariable=repl, font=fonts["mono_font"]).pack(fill="x")
            repl.trace_add(
                "write",
                lambda *_: (
                    self._set("replacement", repl.get(), refresh=False),
                    self.app.root.after_idle(self._paint_after_preview),
                ),
            )
            fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
                fill="x", anchor="w", pady=(2, 0)
            )
            tk.Label(right, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(anchor="w")
            test = tk.Text(right, height=6, font=fonts["ui"], relief="solid", bd=1, wrap="word", undo=True)
            test.insert("1.0", form.get("test", ""))
            test.pack(fill="both", expand=True, pady=4)
            test.tag_configure("hit", background=HL, underline=True)
            self._live_test = test
            test.bind("<KeyRelease>", lambda _e: self._debounce_test(test))
            self._live_hit = tk.Label(right, text="", bg=BG_PAGE, fg=INK2, font=fonts["small"])
            self._live_hit.pack(anchor="w")
            tk.Label(right, text="替换后对照", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(anchor="w", pady=(8, 0))
            after = tk.Text(right, height=4, font=fonts["ui"], relief="solid", bd=1, wrap="word")
            after.pack(fill="both", expand=True, pady=4)
            after.configure(state="disabled")
            self._live_after = after
            self._paint_after_preview()
            bar = tk.Frame(body, bg=BG_INSET)
            bar.pack(fill="x", padx=12, pady=(0, 8))
            msg = fit_label(bar, "系统识别 · 只改替换文字，点确定后生效。", bg=BG_INSET, fg=INK2, font=fonts["small"])
            msg.pack(fill="x", padx=10, pady=6)
            self._live_msg_bar = bar
            self._live_msg = msg
            inner, actions = action_footer(self.frame)
            why_lbl = tk.Label(
                inner,
                text="点「确定」后替换文字才会改好并自动保存。识别方式由系统锁定，不会被改坏。",
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                wraplength=620,
                justify="left",
            )
            why_lbl.pack(side="left")
            self._live_why = why_lbl
            save_btn = ttk.Button(actions, text="确定", style="Primary.TButton", command=self.app.save_rule)
            save_btn.pack(side="right", fill="y")
            self._live_save = save_btn
            ttk.Button(actions, text="取消", command=self.app.cancel_rule_edit).pack(side="right", padx=(0, 8))
            if form.get("index") is not None:
                ttk.Button(
                    actions,
                    text="恢复默认",
                    command=lambda: self.app.restore_rule_default(form["index"]),
                ).pack(side="right", padx=(0, 8))
            body.pack(fill="both", expand=True)
            return

        mode = form.get("match_mode") or (
            "template" if form.get("template") else (
                "placeholder" if (form.get("placeholder") or "").strip() else "examples"
            )
        )
        form["match_mode"] = mode
        form["template"] = mode == "template"
        mode_cell = row(left, "怎么写")
        mode_var = tk.StringVar(value=mode)

        def set_mode() -> None:
            self._set("match_mode", mode_var.get())

        for value, label in (
            ("examples", "贴例子"),
            ("placeholder", "照样写"),
            ("template", "选模板"),
        ):
            ttk.Radiobutton(mode_cell, text=label, value=value, variable=mode_var, command=set_mode).pack(
                side="left", padx=(0, 8)
            )

        if mode == "template":
            cell = row(left, "模板")
            kind = tk.StringVar(value=form.get("template_kind", TEMPLATES[0]))
            box = ttk.Combobox(cell, values=list(TEMPLATES), textvariable=kind, state="readonly")
            box.pack(side="left")
            ttk.Button(cell, text="改回贴例子", command=lambda: self._set("match_mode", "examples")).pack(side="left", padx=8)
            kind.trace_add("write", lambda *_: self._set("template_kind", kind.get()))
            c2 = row(left, "字母几位")
            letters = tk.StringVar(value=str(form.get("letters", 3)))
            ttk.Entry(c2, textvariable=letters, width=6).pack(side="left")
            tk.Label(c2, text="位", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left", padx=4)
            letters.trace_add("write", lambda *_: self._set("letters", _int(letters.get(), 3)))
            c3 = row(left, "分隔符")
            sep = tk.StringVar(value=form.get("sep", "-"))
            ttk.Entry(c3, textvariable=sep, width=6).pack(side="left")
            tk.Label(c3, text="横线填 -，没有就留空", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left", padx=6)
            sep.trace_add("write", lambda *_: self._set("sep", sep.get()))
            c4 = row(left, "数字几位")
            d1 = tk.StringVar(value=str(form.get("digits", 4)))
            d2 = tk.StringVar(value=str(form.get("digits2", 3)))
            ttk.Entry(c4, textvariable=d1, width=6).pack(side="left")
            tk.Label(c4, text="位　再接一段：", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left")
            ttk.Entry(c4, textvariable=d2, width=6).pack(side="left")
            tk.Label(c4, text="位（没有就留空）", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left", padx=4)
            d1.trace_add("write", lambda *_: self._set("digits", _int(d1.get(), 4)))
            d2.trace_add("write", lambda *_: self._set("digits2", _int(d2.get(), 0)))
        elif mode == "placeholder":
            cell = row(left, "照样写")
            ph = tk.StringVar(value=form.get("placeholder", ""))
            ttk.Entry(cell, textvariable=ph, font=fonts["mono_font"]).pack(fill="x")
            fit_label(
                cell,
                "当前按「照样写」生效，如 PROJ-####（# 代表数字，@ 代表字母）。要改例子，请先选上面的「贴例子」。",
                bg=BG_PAGE,
                fg=INK2,
                font=fonts["small"],
            ).pack(fill="x", anchor="w")
            ph.trace_add("write", lambda *_: self._set("placeholder", ph.get()))
            self._live_examples = None
        else:
            cell = row(left, "例子")
            ex = tk.Text(cell, height=4, font=fonts["mono_font"], relief="solid", bd=1, wrap="word")
            ex.insert("1.0", form.get("examples", ""))
            ex.pack(fill="x")
            hint = tk.Frame(cell, bg=BG_PAGE)
            hint.pack(fill="x", pady=4)
            tk.Label(hint, text="当前按「贴例子」生效。例子都是你自己手上的，只在本机用。", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
                side="left"
            )
            ex.bind("<KeyRelease>", lambda _e: self._set("examples", ex.get("1.0", "end-1c")))
            self._live_examples = ex

        desc_cell = row(left, "工具猜到的")
        desc = ev.guess.description if ev.guess.ok else "—（还没猜）"
        desc_lbl = tk.Label(desc_cell, text=desc, bg=BG_PAGE, fg=INK if ev.guess.ok else MUTED, wraplength=360, justify="left")
        desc_lbl.pack(anchor="w")
        self._live_desc = desc_lbl

        cs_cell = row(left, "区分大小写")
        cs = tk.BooleanVar(value=form.get("case_sensitive", False))
        ttk.Checkbutton(
            cs_cell,
            text="区分大小写  默认不区分：宁可多遮，不能漏遮",
            variable=cs,
            command=lambda: self._set("case_sensitive", cs.get()),
        ).pack(anchor="w")

        repl_cell = row(left, "替换成")
        repl = tk.StringVar(value=form.get("replacement") or redaction_label(form.get("name") or "规则名"))
        ttk.Entry(repl_cell, textvariable=repl, font=fonts["mono_font"]).pack(fill="x")
        repl.trace_add(
            "write",
            lambda *_: (self._set("replacement", repl.get(), refresh=False), self.app.root.after_idle(self._paint_after_preview)),
        )
        fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            fill="x", anchor="w", pady=(2, 0)
        )

        ov_cell = row(left, "")
        self._ov_cell = ov_cell
        ov = tk.BooleanVar(value=form.get("overwrite", False))
        self._ov_var = ov
        ov_btn = ttk.Checkbutton(
            ov_cell,
            text=f"覆盖旧的「{form.get('name')}」",
            variable=ov,
            command=lambda: self._set("overwrite", ov.get()),
        )
        self._ov_btn = ov_btn
        if ev.duplicate:
            ov_btn.pack(anchor="w")

        adv_open = form.get("adv_open", False)
        adv_btn = ttk.Button(
            left,
            text=("▼" if adv_open else "▶") + " 高级设置（会写匹配写法的同事才需要）",
            command=lambda: self._set("adv_open", not adv_open),
        )
        adv_btn.pack(anchor="w", pady=(10, 4))
        if adv_open:
            fit_label(
                left,
                "当前以高级写法生效。直接改匹配写法，右边的高亮会跟着变。不会写就别动，用上面的贴例子/照样写/选模板。",
                bg=BG_PAGE,
                fg="#c04700",
                font=fonts["small"],
            ).pack(fill="x", anchor="w")
            adv = tk.StringVar(value=form.get("advanced") if form.get("advanced") is not None else (ev.guess.inner_pattern or ""))
            ttk.Entry(left, textvariable=adv, font=fonts["mono_font"]).pack(fill="x", pady=4)
            adv.trace_add("write", lambda *_: self._set("advanced", adv.get()))

        tk.Label(right, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(anchor="w")
        test = tk.Text(right, height=6, font=fonts["ui"], relief="solid", bd=1, wrap="word", undo=True)
        test.insert("1.0", form.get("test", ""))
        test.pack(fill="both", expand=True, pady=4)
        test.tag_configure("hit", background=HL, underline=True)
        self._paint_hits(test, ev.hits)
        test.bind("<KeyRelease>", lambda _e: self._debounce_test(test))
        self._live_test = test

        if form.get("name") == LETTER_DIGIT_NAME:
            fit_label(
                right,
                f"⚠ {HINT_LETTER_DIGIT}。这是宽松写法，只要长得像「字母加数字」都会被遮。请看高亮，确认没有把不该遮的也遮了。",
                bg=BG_PAGE,
                fg="#c04700",
                font=fonts["small"],
            ).pack(fill="x", anchor="w", pady=(0, 4))
        hit_lbl = tk.Label(right, text="", bg=BG_PAGE, fg=INK2, font=fonts["small"])
        if form.get("test") and ev.guess.ok and "命中" not in ev.message:
            hit_lbl.configure(text=f"命中 {len(ev.hits)} 处")
        hit_lbl.pack(anchor="w")
        self._live_hit = hit_lbl

        tk.Label(right, text="替换后对照", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(anchor="w", pady=(8, 0))
        after = tk.Text(right, height=4, font=fonts["ui"], relief="solid", bd=1, wrap="word")
        after.pack(fill="both", expand=True, pady=4)
        after.insert("1.0", "（输入试文字后这里显示替换后的样子）")
        after.configure(state="disabled")
        self._live_after = after
        self._paint_after_preview()

        tk.Label(right, text="提示：试的文字只在这个窗口里，不会存下来。", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            anchor="w", pady=(8, 0)
        )

        tone = {"ok": "#008035", "warn": "#c04700", "err": "#cb2f39", "n": INK2}[ev.tone]
        bar_bg = {"ok": "#e8f5ed", "warn": "#fdf1e5", "err": "#fcecec", "n": BG_INSET}[ev.tone]
        bar = tk.Frame(body, bg=bar_bg)
        bar.pack(fill="x", padx=12, pady=(0, 8))
        msg = fit_label(
            bar,
            f"{ev.icon} {ev.message}",
            bg=bar_bg,
            fg=tone,
            font=fonts["small"],
        )
        msg.pack(fill="x", padx=10, pady=6)
        self._live_msg_bar = bar
        self._live_msg = msg

        inner, actions = action_footer(self.frame)
        why = (
            "点「确定」后这条规则才会改好，并自动保存。没点之前，现有规则和原文件都不会变。"
            if ev.can_save
            else f"还不能确定：{ev.message}"
        )
        why_lbl = tk.Label(inner, text=why, bg=BG_SURFACE, fg=INK2, font=fonts["small"], wraplength=620, justify="left")
        why_lbl.pack(side="left")
        self._live_why = why_lbl
        save_btn = ttk.Button(
            actions,
            text="确定",
            style="Primary.TButton",
            command=self.app.save_rule,
            state=("normal" if (ev.can_save or form.get("locked_system")) else "disabled"),
        )
        save_btn.pack(side="right", fill="y")
        self._live_save = save_btn
        ttk.Button(actions, text="取消", command=self.app.cancel_rule_edit).pack(side="right", padx=(0, 8))
        if form.get("index") is not None and form.get("locked_system"):
            ttk.Button(
                actions,
                text="恢复默认",
                command=lambda: self.app.restore_rule_default(form["index"]),
            ).pack(side="right", padx=(0, 8))
        body.pack(fill="both", expand=True)

    def _eval(self):
        form = self.app.rule_form
        names = self.app.ruleset.names()
        editing = None
        if form.get("index") is not None:
            editing = self.app.ruleset.rules[form["index"]].name
        mode = form.get("match_mode") or (
            "template"
            if form.get("template")
            else ("placeholder" if (form.get("placeholder") or "").strip() else "examples")
        )
        use_advanced = bool(form.get("adv_open")) and form.get("advanced") is not None
        advanced = form.get("advanced") if use_advanced else None
        return evaluate_rule_form(
            name=form.get("name", ""),
            examples_text=form.get("examples", "") if mode == "examples" else "",
            placeholder=form.get("placeholder", "") if mode == "placeholder" else "",
            test_text=form.get("test", ""),
            existing_names=names,
            overwrite=bool(form.get("overwrite")),
            case_sensitive=bool(form.get("case_sensitive")),
            template=form.get("template_kind") if mode == "template" else None,
            template_letters=int(form.get("letters") or 3),
            template_sep=form.get("sep", "-"),
            template_digits=int(form.get("digits") or 4),
            template_digits2=int(form.get("digits2") or 0),
            advanced=advanced,
            guessing=bool(form.get("guessing")),
            editing_name=editing,
        )

    def _set(self, key, value, refresh=True) -> None:
        if self.app.rule_form.get(key) == value:
            return
        prev_dup = None
        if key == "name":
            prev_dup = self._eval().duplicate
        self.app.rule_form[key] = value
        if key == "match_mode":
            self.app.rule_form["template"] = value == "template"
            if value != "placeholder":
                pass  # keep placeholder text as draft; eval ignores it unless mode says so
        if key in {"examples", "placeholder", "template", "template_kind", "letters", "sep", "digits", "digits2", "match_mode"}:
            if not self.app.rule_form.get("adv_open"):
                self.app.rule_form["advanced"] = None
            self.app.rule_form["guessing"] = False
        # Structural toggles still need a full rebuild.
        if key in {"template", "adv_open", "match_mode"}:
            if refresh:
                self.app.root.after_idle(self.refresh)
            return
        if refresh:
            self.app.root.after_idle(self._live_refresh_edit)

    def _debounce_test(self, widget) -> None:
        if self._eval_job:
            self.app.root.after_cancel(self._eval_job)
        self._eval_job = self.app.root.after(
            250, lambda: self._commit_test(widget.get("1.0", "end-1c"))
        )

    def _commit_test(self, text: str) -> None:
        self._eval_job = None
        if self.app.rule_form.get("test") == text:
            self._live_refresh_edit()
            return
        self.app.rule_form["test"] = text
        self._live_refresh_edit()

    def _set_word_test(self, text: str) -> None:
        if self._live_add is not None:
            try:
                self.app.word_form["incoming"] = self._live_add.get("1.0", "end-1c")
            except tk.TclError:
                pass
        if self.app.word_form.get("test") == text:
            self._live_refresh_words()
            return
        self.app.word_form["test"] = text
        self._live_refresh_words()

    def _sync_word_incoming(self, widget) -> None:
        try:
            self.app.word_form["incoming"] = widget.get("1.0", "end-1c")
        except tk.TclError:
            pass

    def _set_live_message(self, text: str, bg: str, fg: str) -> None:
        widget = self._live_msg
        if widget is None:
            return
        try:
            widget.configure(bg=bg)
        except tk.TclError:
            pass
        targets = [widget]
        try:
            targets.extend(widget.winfo_children())
        except tk.TclError:
            pass
        for item in targets:
            try:
                item.configure(text=text, bg=bg, fg=fg)
            except tk.TclError:
                continue

    def _sync_overwrite_check(self, ev) -> None:
        btn = getattr(self, "_ov_btn", None)
        if btn is None:
            return
        form = self.app.rule_form
        show = bool(ev.duplicate)
        try:
            if show:
                btn.configure(text=f"覆盖旧的「{form.get('name', '')}」")
                if not btn.winfo_ismapped():
                    btn.pack(anchor="w")
            elif btn.winfo_ismapped():
                btn.pack_forget()
        except tk.TclError:
            pass

    def _live_refresh_edit(self) -> None:
        """Update hits / messages / save state without destroying the form (keeps focus)."""
        if self.app.rules_page != "edit":
            return
        form = self.app.rule_form
        if form.get("locked_system"):
            # Replacement-only: just keep form state; no pattern re-eval needed for hits from lock.
            if self._live_why is not None:
                try:
                    self._live_why.configure(
                        text="点「确定」后替换文字才会改好并自动保存。识别方式由系统锁定，不会被改坏。"
                    )
                except tk.TclError:
                    pass
            if self._live_save is not None:
                try:
                    self._live_save.configure(state="normal")
                except tk.TclError:
                    pass
            self._paint_after_preview()
            return
        ev = self._eval()
        test = self._live_test
        if test is not None:
            try:
                self._paint_hits(test, ev.hits)
            except tk.TclError:
                pass
        if self._live_hit is not None:
            try:
                if form.get("test") and ev.guess.ok and "命中" not in ev.message:
                    self._live_hit.configure(text=f"命中 {len(ev.hits)} 处")
                else:
                    self._live_hit.configure(text="")
            except tk.TclError:
                pass
        if self._live_msg is not None and self._live_msg_bar is not None:
            tone = {"ok": "#008035", "warn": "#c04700", "err": "#cb2f39", "n": INK2}[ev.tone]
            bar_bg = {"ok": "#e8f5ed", "warn": "#fdf1e5", "err": "#fcecec", "n": BG_INSET}[ev.tone]
            try:
                self._live_msg_bar.configure(bg=bar_bg)
                self._set_live_message(f"{ev.icon} {ev.message}", bar_bg, tone)
            except tk.TclError:
                pass
        if self._live_desc is not None:
            try:
                desc = ev.guess.description if ev.guess.ok else "—（还没猜）"
                self._live_desc.configure(text=desc, fg=INK if ev.guess.ok else MUTED)
            except tk.TclError:
                pass
        if self._live_save is not None:
            try:
                self._live_save.configure(state=("normal" if ev.can_save else "disabled"))
            except tk.TclError:
                pass
        if self._live_why is not None:
            why = (
                "点「确定」后这条规则才会改好，并自动保存。没点之前，现有规则和原文件都不会变。"
                if ev.can_save
                else f"还不能确定：{ev.message}"
            )
            try:
                self._live_why.configure(text=why)
            except tk.TclError:
                pass
        self._sync_overwrite_check(ev)
        self._paint_after_preview()

    def _paint_after_preview(self) -> None:
        if self._live_after is None or self._live_test is None:
            return
        form = self.app.rule_form
        try:
            text = self._live_test.get("1.0", "end-1c")
        except tk.TclError:
            return
        if form.get("locked_system") and form.get("lock_pattern"):
            from doc_redactor.pattern_guess import TestHit
            import regex as _re

            pattern = form.get("lock_pattern") or ""
            hits = []
            preview_error = ""
            if pattern and text:
                flags = 0 if form.get("case_sensitive") else _re.IGNORECASE
                try:
                    compiled = _re.compile(pattern, flags)
                    for match in compiled.finditer(text):
                        if match.start() == match.end():
                            continue
                        hits.append(TestHit(start=match.start(), end=match.end(), text=match.group(0)))
                except _re.error as exc:
                    preview_error = "对照没法计算：" + str(exc)
                    hits = []
            if self._live_test is not None:
                try:
                    self._paint_hits(self._live_test, hits)
                except tk.TclError:
                    pass
            repl = form.get("replacement") or ""
            if preview_error:
                after = preview_error
            else:
                after = apply_replacement_preview(text, hits, repl) if hits else text
            try:
                self._live_after.configure(state="normal")
                self._live_after.delete("1.0", "end")
                self._live_after.insert("1.0", after or "（输入试文字后这里显示替换后的样子）")
                self._live_after.configure(state="disabled")
            except tk.TclError:
                pass
            if preview_error and self._live_msg is not None:
                self._set_live_message("✕ " + preview_error, "#fcecec", "#cb2f39")
            return
        ev = self._eval()
        repl = form.get("replacement") or ""
        after = apply_replacement_preview(text, ev.hits, repl) if ev.hits else text
        try:
            self._live_after.configure(state="normal")
            self._live_after.delete("1.0", "end")
            self._live_after.insert("1.0", after if text else "（输入试文字后这里显示替换后的样子）")
            self._live_after.configure(state="disabled")
        except tk.TclError:
            pass

    def _live_refresh_words(self) -> None:
        if self.app.rules_page != "words":
            return
        form = self.app.word_form
        words = form.get("words") or []
        test = self._live_word_test
        if test is None:
            return
        try:
            text = test.get("1.0", "end-1c")
        except tk.TclError:
            return
        form["test"] = text
        hits = find_word_hits(words, text, case_sensitive=bool(form.get("case_sensitive")))
        from doc_redactor.pattern_guess import TestHit

        try:
            self._paint_hits(test, [TestHit(start=s, end=e, text=t) for s, e, t in hits])
        except tk.TclError:
            pass
        if self._live_word_hit is not None:
            try:
                if text:
                    if hits:
                        self._live_word_hit.configure(
                            text=f"✓ 命中 {len(hits)} 处。", fg="#008035"
                        )
                    else:
                        self._live_word_hit.configure(
                            text="⚠ 这段文字里没有命中。请检查词表里有没有这个词，或换一段文字再试。",
                            fg="#c04700",
                        )
                else:
                    self._live_word_hit.configure(text="")
            except tk.TclError:
                pass

    def _paint_hits(self, widget, hits) -> None:
        widget.tag_remove("hit", "1.0", "end")
        for hit in hits:
            start = f"1.0+{hit.start}c"
            end = f"1.0+{hit.end}c"
            widget.tag_add("hit", start, end)

    def _words(self) -> None:
        form = self.app.word_form
        title = "新增词表" if form.get("index") is None else f"修改词表：{form.get('name') or ''}"
        self._head(title)
        fonts = self.app.fonts
        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        left = tk.Frame(body, bg=BG_PAGE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        right.grid(row=0, column=1, sticky="nsew")

        def labeled(text):
            r = tk.Frame(left, bg=BG_PAGE)
            r.pack(fill="x", pady=4)
            tk.Label(r, text=text, bg=BG_PAGE, fg=INK2, font=fonts["small"], width=10, anchor="e").pack(side="left")
            cell = tk.Frame(r, bg=BG_PAGE)
            cell.pack(side="left", fill="x", expand=True, padx=8)
            return cell

        name_var = tk.StringVar(value=form.get("name", ""))
        ttk.Entry(labeled("词表名"), textvariable=name_var).pack(fill="x")
        name_var.trace_add("write", lambda *_: form.__setitem__("name", name_var.get()))
        lock_reason = case_sensitive_locked(form.get("name") or "")
        cs = tk.BooleanVar(value=False if lock_reason else form.get("case_sensitive", False))
        cs_cell = labeled("区分大小写")
        if lock_reason:
            form["case_sensitive"] = False
            ttk.Checkbutton(
                cs_cell,
                text="区分大小写（已锁定）",
                variable=cs,
                state="disabled",
            ).pack(anchor="w")
            fit_label(cs_cell, lock_reason, bg=BG_PAGE, fg="#c04700", font=fonts["small"]).pack(
                fill="x", anchor="w", pady=(2, 0)
            )
        else:
            ttk.Checkbutton(
                cs_cell,
                text="区分大小写  默认不区分：宁可多遮，不能漏遮",
                variable=cs,
                command=lambda: (
                    form.__setitem__("case_sensitive", cs.get()),
                    self._live_refresh_words(),
                ),
            ).pack(anchor="w")
        repl_var = tk.StringVar(value=form.get("replacement") or redaction_label(form.get("name") or "规则名"))
        repl_cell = labeled("替换成")
        ttk.Entry(repl_cell, textvariable=repl_var, font=fonts["mono_font"]).pack(fill="x")
        repl_var.trace_add("write", lambda *_: form.__setitem__("replacement", repl_var.get()))
        fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
            fill="x", anchor="w", pady=(2, 0)
        )
        add_cell = labeled("加词")
        is_plan = (form.get("name") == PROTOCOL_LIST_NAME) or form.get("kind") == "plan"
        box = tk.Text(add_cell, height=5, relief="solid", bd=1, wrap="word")
        box.insert("1.0", form.get("incoming", ""))
        box.pack(fill="x")
        self._live_add = box
        box.bind("<KeyRelease>", lambda _e: self._sync_word_incoming(box))
        fit_label(
            add_cell,
            "每行写一个方案号，比如 AAA0000。可以一次粘贴一整列。"
            if is_plan
            else "每行写一个词，比如「华曜医药」。可以一次粘贴很多行。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=(2, 0))
        btns = tk.Frame(add_cell, bg=BG_PAGE)
        btns.pack(fill="x", pady=4)
        ttk.Button(btns, text="添加", style="Primary.TButton", command=lambda: self.app.add_word_lines(box.get("1.0", "end-1c"))).pack(
            side="left"
        )
        ttk.Button(btns, text="从文本文件导入…", command=self.app.import_word_file).pack(side="left", padx=8)
        msg = form.get("message")
        if msg:
            tone, text = msg
            color = {"ok": "#008035", "warn": "#c04700", "n": INK2, "err": "#cb2f39"}[tone]
            icon = {"ok": "✓ ", "warn": "⚠ ", "n": "ⓘ ", "err": "✕ "}[tone]
            tk.Label(left, text=icon + text, bg=BG_PAGE, fg=color, font=fonts["small"], wraplength=360, justify="left").pack(
                anchor="w", pady=6
            )
        fit_label(
            left,
            "词表里的词，在文件里出现一次就遮一次。写得越全越好：全称、简称、英文名都放进去。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=8)

        words = form.get("words") or []
        sel = set(form.get("sel") or [])
        rh = tk.Frame(right, bg=BG_INSET)
        rh.pack(fill="x")
        tk.Label(rh, text=f"词表 共 {len(words)} 个词", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        ttk.Button(
            rh,
            text=f"删除所选（{len(sel)}）" if sel else "删除所选",
            command=self.app.delete_selected_words,
            state=("normal" if sel else "disabled"),
        ).pack(side="right", padx=8, pady=4)
        if words:
            tree = ttk.Treeview(right, columns=("ck", "w"), show="headings", selectmode="extended")
            tree.heading("ck", text="选")
            tree.heading("w", text="词")
            tree.column("ck", width=36, stretch=False, anchor="center")
            tree.column("w", width=200, stretch=True)
            for i, word in enumerate(words):
                tree.insert("", "end", iid=str(i), values=("☑" if i in sel else "☐", word))
            tree.pack(fill="both", expand=True)

            def toggle(event):
                row = tree.identify_row(event.y)
                if not row:
                    return
                i = int(row)
                current = set(form.get("sel") or [])
                if i in current:
                    current.remove(i)
                else:
                    current.add(i)
                form["sel"] = list(current)
                if self._live_add is not None:
                    try:
                        form["incoming"] = self._live_add.get("1.0", "end-1c")
                    except tk.TclError:
                        pass
                self.refresh()

            tree.bind("<Button-1>", toggle)
        else:
            wrap = tk.Frame(right, bg=BG_SURFACE)
            wrap.pack(fill="both", expand=True)
            inner = tk.Frame(wrap, bg=BG_SURFACE)
            inner.pack(expand=True, fill="x", padx=16)
            tk.Label(inner, text="＋", bg=BG_SURFACE, fg=MUTED, font=fonts["title"]).pack()
            empty_title = MSG_PLAN_EMPTY if is_plan else "词表还是空的"
            empty_next = (
                "清单为空时不会命中。在左边每行写一个方案号点「添加」，或点「从文本文件导入…」。"
                if is_plan
                else "在左边的框里每行写一个词，点「添加」。也可以点「从文本文件导入…」，文件里每行一个词。"
            )
            tk.Label(inner, text=empty_title, bg=BG_SURFACE, fg=INK, font=fonts["title"]).pack(pady=4)
            fit_label(
                inner,
                empty_next,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                justify="center",
            ).pack(fill="x")

        tk.Label(left, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(anchor="w", pady=(8, 0))
        test = tk.Text(left, height=4, relief="solid", bd=1, wrap="word")
        test.insert("1.0", form.get("test", ""))
        test.pack(fill="x", pady=4)
        test.tag_configure("hit", background=HL, underline=True)
        hits = find_word_hits(words, form.get("test") or "", case_sensitive=bool(form.get("case_sensitive")))
        self._paint_hits(test, [TestHit(start=s, end=e, text=t) for s, e, t in hits])
        self._live_word_test = test
        test.bind(
            "<KeyRelease>",
            lambda _e: self._set_word_test(test.get("1.0", "end-1c")),
        )
        hit_msg = ""
        hit_fg = INK2
        if form.get("test"):
            if hits:
                hit_msg = f"✓ 命中 {len(hits)} 处。"
                hit_fg = "#008035"
            else:
                hit_msg = "⚠ 这段文字里没有命中。请检查词表里有没有这个词，或换一段文字再试。"
                hit_fg = "#c04700"
        word_hit = tk.Label(left, text=hit_msg, bg=BG_PAGE, fg=hit_fg, font=fonts["small"], wraplength=360, justify="left")
        word_hit.pack(anchor="w")
        self._live_word_hit = word_hit

        inner, actions = action_footer(self.frame)
        name = form.get("name", "").strip()
        dup = form.get("index") is None and name in self.app.ruleset.names()
        if dup:
            why = f"已经有一条叫「{name}」的规则了。请换个名字。"
        elif not name:
            why = "还不能确定：请先写词表名。"
        elif not words:
            why = f"还不能确定：{MSG_PLAN_EMPTY}。" if is_plan else "还不能确定：词表还是空的，先加几个词。"
        else:
            why = "点「确定」后这条规则才会改好，并自动保存。没点之前，现有规则不变。"
        tk.Label(inner, text=why, bg=BG_SURFACE, fg=INK2, font=fonts["small"], wraplength=560, justify="left").pack(
            side="left"
        )
        ttk.Button(
            actions,
            text="确定",
            style="Primary.TButton",
            command=self.app.save_words,
            state=("disabled" if (not name or not words or dup) else "normal"),
        ).pack(side="right", fill="y")
        ttk.Button(actions, text="取消", command=self.app.cancel_rule_edit).pack(side="right", padx=(0, 8))

    def _touch_words(self) -> None:
        if self._live_add is not None:
            try:
                self.app.word_form["incoming"] = self._live_add.get("1.0", "end-1c")
            except tk.TclError:
                pass
        self.app.root.after_idle(self.refresh)

    def _lib(self) -> None:
        self._head("常用规则库")
        fonts = self.app.fonts
        items = common_library()
        checked = self.app.lib_checked
        if len(checked) != len(items):
            checked = [item.default_checked for item in items]
            self.app.lib_checked = checked
        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        fit_label(
            body,
            "勾上要用的，点「添加到我的规则」。例子都是占位的，加进去后可以再改。方案号清单、申办方、药名是词表：每行写一个词（或一个号）就行，不用写规则。",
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
        tree.column("ck", width=40, stretch=False, anchor="center")
        tree.column("name", width=200, stretch=False)
        tree.column("kind", width=56, stretch=False)
        tree.column("ex", width=220, stretch=True)
        tree.column("def", width=220, stretch=False)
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
            placeholder = item.replacement or redaction_label(item.name)
            if item.is_subitem:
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
                    "词表" if item.kind == KIND_WORDLIST else ("检测" if item.kind == "detector" else "规则"),
                    item.example,
                    note,
                ),
                tags=("off" if gated else ()),
            )
        tree.pack(fill="both", expand=True)
        fit_label(
            body,
            f"字母加数字：⚠ {HINT_LETTER_DIGIT}。至少 2 个字母 + 3～4 位数字，可带横杠和后缀；默认不勾。方案号清单没勾时不可勾。",
            bg=BG_PAGE,
            fg="#c04700",
            font=fonts["small"],
        ).pack(fill="x", pady=(6, 0))
        fit_label(
            body,
            f"15 位旧身份证号：⚠ {HINT_ID15}。",
            bg=BG_PAGE,
            fg="#c04700",
            font=fonts["small"],
        ).pack(fill="x", pady=(2, 0))

        def toggle(event):
            row = tree.identify_row(event.y)
            if not row:
                return
            self.app.toggle_library(int(row))

        tree.bind("<Button-1>", toggle)
        mains = library_main_items(items)
        n = sum(1 for item, on in zip(items, checked) if on and not item.is_subitem)
        sub_n = sum(1 for item, on in zip(items, checked) if on and item.is_subitem)
        extra = "，另选了备选子项 1 个" if sub_n else ""
        inner, actions = action_footer(self.frame)
        tk.Label(
            inner,
            text=f"已选 {n} / {len(mains)} 条{extra}。字母加数字是方案号清单的备选子项，不单独占条数。",
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            wraplength=620,
            justify="left",
        ).pack(side="left")
        total = n + sub_n
        ttk.Button(
            actions,
            text=f"添加到我的规则（{total} 条）",
            style="Primary.TButton",
            command=self.app.add_library,
            state=("normal" if total else "disabled"),
        ).pack(side="right", fill="y")
        ttk.Button(actions, text="取消", command=lambda: self.app.show_rules_page("list")).pack(side="right", padx=(0, 8))

    def _import(self) -> None:
        self._head("导入规则")
        fonts = self.app.fonts
        preview = self.app.import_preview
        body = tk.Frame(self.frame, bg=BG_PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=8)
        if preview is None or preview.failed:
            msg = (preview.message if preview else MSG_IMPORT_FAIL)
            bar = tk.Frame(body, bg="#fcecec", highlightthickness=1, highlightbackground="#cb2f39")
            bar.pack(fill="x")
            tk.Label(bar, text="✕ " + msg, bg="#fcecec", fg="#cb2f39", font=fonts["small"], wraplength=800, justify="left").pack(
                side="left", padx=12, pady=8
            )
            ttk.Button(bar, text="重新选择文件…", command=self.app.browse_import).pack(side="right", padx=8)
            inner, actions = action_footer(self.frame)
            ttk.Button(actions, text="返回", style="Primary.TButton", command=lambda: self.app.show_rules_page("list")).pack(
                side="right"
            )
            return
        tk.Label(
            body,
            text=f"文件：{preview.path}　先看一遍，点「确认导入」才会写入。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(anchor="w")
        counts = tk.Frame(body, bg=BG_PAGE)
        counts.pack(fill="x", pady=8)
        tk.Label(counts, text=f"＋ 新增 {preview.new_count} 条", bg=BG_PAGE, fg="#008035", font=fonts["small"]).pack(
            side="left", padx=(0, 16)
        )
        tk.Label(counts, text=f"⚠ 重名 {preview.dup_count} 条", bg=BG_PAGE, fg="#c04700", font=fonts["small"]).pack(
            side="left", padx=(0, 16)
        )
        tk.Label(counts, text=f"✕ 无效 {preview.bad_count} 条", bg=BG_PAGE, fg="#cb2f39", font=fonts["small"]).pack(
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
                st, how = "＋ 新增", "直接导入"
            elif item.status == "dup":
                st, how = "⚠ 重名", item.action
            else:
                st, how = "✕ 无效", "无法导入，已跳过"
            tree.insert("", "end", iid=str(i), values=(st, item.name, item.example, how))
        tree.pack(fill="both", expand=True)
        action_row = tk.Frame(body, bg=BG_PAGE)
        action_row.pack(fill="x", pady=6)
        tk.Label(action_row, text="选中重名行后选择怎么处理：", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left")
        how = tk.StringVar(value=DUP_SKIP)
        box = ttk.Combobox(action_row, values=[DUP_SKIP, DUP_RENAME, DUP_OVERWRITE], textvariable=how, state="readonly", width=12)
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
        ttk.Button(actions, text="取消", command=lambda: self.app.show_rules_page("list")).pack(side="right", padx=(0, 8))


    def heading_rects(self) -> list[tuple[int, int, int, int]]:
        """Root boxes of each rules-table heading, from the column's left to its right.

        The bottom edge is the top of the first data row, so the whole heading
        strip (例子, 操作, and the rest) is included, including padding between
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


def _int(value: str, default: int) -> int:
    try:
        return int(value)
    except ValueError:
        return default
