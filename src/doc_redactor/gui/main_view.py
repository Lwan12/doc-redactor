"""File step and rule step. The page frames are created once and only raised."""

from __future__ import annotations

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
from doc_redactor.output_names import MSG_PREFIX_HINT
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
    BADGE_BUILTIN_BG,
    BADGE_BUILTIN_FG,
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
    status_style,
)


class MainView:
    def __init__(self, app) -> None:
        self.app = app
        self.frame = ttk.Frame(app.container)
        self._rules_scroll_top = 0.0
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
        self.frame.pack_forget()

    def refresh(self) -> None:
        app = self.app
        app.drop_step_tip()
        use_rules = app.main_step == 1 or app.running or app.cancelled
        page = self.rule_page if use_rules else self.file_page
        for child in page.winfo_children():
            child.destroy()
        if use_rules:
            self._build_rules(page)
            self.rule_page.tkraise()
        else:
            self._rules_scroll_top = 0.0
            self._build_files(page)
            self.file_page.tkraise()

    def _head(self, parent) -> None:
        head = tk.Frame(parent, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        head.pack(fill="x")
        StepBar(head, self.app).frame.pack(fill="x", padx=12, pady=(8, 8))
        # A pinned tip is a separate window under the step label. Leave room so
        # it does not cover the file list title in the screenshot.
        if getattr(self.app, "pin_step_tip", None) is not None:
            tk.Frame(head, height=26, bg=BG_SURFACE).pack(fill="x")

    def _build_files(self, parent) -> None:
        app = self.app
        fonts = app.fonts
        self._head(parent)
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
        body = tk.Frame(parent, bg=BG_PAGE)
        pane = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
        pane.pack(fill="both", expand=True)
        if not app.files:
            self._empty_drop(pane, fonts)
        else:
            self._file_picker(pane, fonts)
        self._file_foot(parent, fonts)
        body.pack(fill="both", expand=True, padx=12, pady=8)

    def _empty_drop(self, parent, fonts) -> None:
        wrap = tk.Frame(parent, bg=BG_INSET)
        wrap.pack(fill="both", expand=True, padx=8, pady=8)
        inner = tk.Frame(wrap, bg=BG_INSET)
        inner.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(inner, text="⤓", bg=BG_INSET, fg=MUTED, font=self.app.fonts["title"]).pack()
        tk.Label(inner, text="把要脱敏的文件拖到这里", bg=BG_INSET, fg=INK, font=fonts["title"]).pack(pady=(8, 4))
        hint = (
            "支持 Word（.docx）、PDF、图片（.png .jpg .jpeg）和表格（.xlsx .xls .csv）。可以一次放很多个，也可以放整个文件夹。"
            if self.app.dnd_ok
            else "未装上拖入支持，请点「选择文件…」。支持 Word（.docx）、PDF、图片（.png .jpg .jpeg）和表格（.xlsx .xls .csv）。"
        )
        tk.Label(inner, text=hint, bg=BG_INSET, fg=INK2, font=fonts["small"], wraplength=480, justify="center").pack()
        row = tk.Frame(inner, bg=BG_INSET)
        row.pack(pady=10)
        ttk.Button(row, text="选择文件…", style="Primary.TButton", command=self.app.browse_files).pack(side="left", padx=4)
        ttk.Button(row, text="选择文件夹…", command=self.app.browse_folder).pack(side="left", padx=4)
        if not self.app.dnd_ok:
            tk.Label(
                inner,
                text="当前环境没有拖入，只能用上面的按钮。",
                bg=BG_INSET,
                fg=INK2,
                font=fonts["small"],
            ).pack()
        if self.app.dnd_ok:
            self.app.bind_drop(wrap)

    def _file_picker(self, parent, fonts) -> None:
        app = self.app
        bar = tk.Frame(parent, bg=BG_INSET)
        bar.pack(fill="x")
        tk.Label(bar, text=f"已添加 {len(app.files)} 个文件", bg=BG_INSET, fg=INK, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        ttk.Button(bar, text="清空", command=app.clear_files).pack(side="right", padx=8, pady=4)
        ttk.Button(bar, text="添加文件…", command=app.browse_files).pack(side="right", pady=4)
        selected = len(app.file_selected)
        if selected:
            ttk.Button(
                bar,
                text=MSG_REMOVE_SELECTED.format(n=selected),
                command=app.remove_selected_files,
            ).pack(side="right", padx=(0, 8), pady=4)
        columns = ("pick", "name", "type", "size", "act")
        tree = ttk.Treeview(parent, columns=columns, show="headings", selectmode="browse")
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
        for index, path in enumerate(app.files):
            size = app.file_sizes[index] if index < len(app.file_sizes) else ""
            mark = "☑" if str(path) in app.file_selected else "☐"
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(mark, path.name, _type_label(path.suffix), size, "移除"),
            )
        tree.pack(fill="both", expand=True)

        def on_click(event):
            row = tree.identify_row(event.y)
            col = tree.identify_column(event.x)
            if not row:
                return
            index = int(row)
            if index >= len(app.files):
                return
            if col == "#1":
                app.toggle_file_selected(app.files[index])
            elif col == "#5":
                app.remove_paths({str(app.files[index])})

        tree.bind("<Button-1>", on_click)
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

    def _file_foot(self, parent, fonts) -> None:
        app = self.app
        left, actions = action_footer(parent)
        if not app.files:
            tk.Label(actions, text="先添加文件", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(anchor="e", pady=(0, 4))
        can_next = bool(app.files) and not app.output_error
        ttk.Button(
            actions,
            text="下一步：选规则",
            style="Primary.TButton",
            command=app.go_rules_step,
            state=("normal" if can_next else "disabled"),
        ).pack(anchor="e")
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
            highlightbackground="#cb2f39" if app.output_error else BD,
            highlightcolor="#cb2f39" if app.output_error else BD,
        )
        entry.pack(side="left", fill="x", expand=True, padx=8)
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
            notice = app.prefix_notice
            app.apply_prefix_input()
            if not app.shoot:
                app.persist_now()
            if app.prefix_notice != notice:
                app.refresh()

        prefix_entry.bind("<FocusOut>", on_prefix_focus_out)
        if app.output_error:
            tk.Label(left, text=app.output_error, bg=BG_SURFACE, fg="#cb2f39", font=fonts["small"], anchor="w").pack(
                fill="x", pady=(4, 0)
            )
        else:
            tk.Label(
                left,
                text=MSG_OUTPUT_PARENT + MSG_OUTPUT_REMEMBER,
                bg=BG_SURFACE,
                fg=INK2,
                font=fonts["small"],
                anchor="w",
            ).pack(fill="x", pady=(2, 0))
        prefix_msg = app.prefix_notice or MSG_PREFIX_HINT
        prefix_color = "#cb2f39" if app.prefix_notice else INK2
        hint = tk.Label(
            left,
            text=prefix_msg,
            bg=BG_SURFACE,
            fg=prefix_color,
            font=fonts["small"],
            anchor="w",
        )
        hint.pack(fill="x", pady=(2, 0))

    def _build_rules(self, parent) -> None:
        app = self.app
        fonts = app.fonts
        running = app.running
        self._head(parent)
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
        columns = ("name", "type", "size", "status")
        tree = ttk.Treeview(parent, columns=columns, show="headings", selectmode="browse")
        tree.heading("name", text="文件名")
        tree.heading("type", text="类型")
        tree.heading("size", text="大小")
        tree.heading("status", text="状态")
        tree.column("name", width=220, stretch=True)
        tree.column("type", width=60, stretch=False)
        tree.column("size", width=70, stretch=False, anchor="e")
        tree.column("status", width=90, stretch=False)
        tree.tag_configure("ok", foreground="#008035")
        tree.tag_configure("bad", foreground="#cb2f39")
        tree.tag_configure("wait", foreground="#62656b")
        tree.tag_configure("run", foreground="#1f2124")
        tree.tag_configure("cx", foreground="#c04700")
        for index, path in enumerate(app.files):
            size = app.file_sizes[index] if index < len(app.file_sizes) else ""
            state = app.file_status[index] if index < len(app.file_status) else "pending"
            icon, text, _color = status_style(state)
            tag = {"pending": "wait", "running": "run", "scanned": "ok", "fail": "bad", "cancelled": "cx"}.get(
                state, "wait"
            )
            tree.insert("", "end", values=(path.name, _type_label(path.suffix), size, f"{icon} {text}"), tags=(tag,))
        tree.pack(fill="both", expand=True)
        if app.dnd_ok and not running:
            app.bind_drop(tree)

    def _rules_pane(self, parent, fonts, running: bool) -> None:
        head = tk.Frame(parent, bg=BG_INSET)
        head.pack(fill="x")
        tk.Label(head, text="要遮哪些内容", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=10, pady=5
        )
        measure_small = fonts["small"].measure
        issues = scan_readiness_issues(self.app.ruleset.rules)
        if issues and not running:
            self._readiness_banner(parent, issues, fonts, measure_small)

        scroll_host = tk.Frame(parent, bg=BG_SURFACE)
        scroll_host.pack(fill="both", expand=True)
        viewport = tk.Canvas(scroll_host, height=1, width=276, bg=BG_SURFACE, highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=viewport.yview)
        scrollbar.pack(side="right", fill="y")
        viewport.pack(side="left", fill="both", expand=True, padx=(10, 4), pady=8)
        body = tk.Frame(viewport, bg=BG_SURFACE)
        window_id = viewport.create_window(0, 0, anchor="nw", window=body)
        self._rule_options(body, fonts, running, measure_small)

        def update_scrollregion() -> None:
            req_w = max(viewport.winfo_width(), body.winfo_reqwidth())
            req_h = max(body.winfo_height(), body.winfo_reqheight())
            viewport.configure(scrollregion=(0, 0, req_w, req_h))

        def size_content(event):
            if event.widget is not body:
                return
            req_w = body.winfo_reqwidth()
            wanted_w = max(276, min(req_w, 420))
            if int(float(viewport.cget("width"))) != wanted_w:
                viewport.configure(width=wanted_w)
            update_scrollregion()

        def sync_viewport(event):
            if event.widget is not viewport:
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
            if viewport.yview() != (0.0, 1.0):
                up = event.num == 4 or event.delta > 0
                viewport.yview_scroll(-1 if up else 1, "units")
            return "break"

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            viewport.bind(sequence, scroll)
        # Wheel events over embedded labels and checkboxes belong to the same viewport.
        children = [body]
        while children:
            child = children.pop()
            child.bindtags((str(viewport), *child.bindtags()))
            children.extend(child.winfo_children())

    def _readiness_banner(self, parent, issues, fonts, measure_small) -> None:
        from doc_redactor.gui.result_view import wrap_lines  # noqa: PLC0415 - avoids an import cycle

        banner = tk.Frame(
            parent,
            bg=BADGE_WARN_BG,
            highlightthickness=1,
            highlightbackground="#f0c89c",
        )
        banner.pack(fill="x", padx=10, pady=(8, 0))
        inner = tk.Frame(banner, bg=BADGE_WARN_BG)
        inner.pack(fill="x", padx=8, pady=6)

        title = f"⚠ {len(issues)} 项词表待填真实内容（不拦扫描）"
        title_label = tk.Label(
            inner,
            text="\n".join(wrap_lines(title, 260, measure_small)),
            bg=BADGE_WARN_BG,
            fg=BADGE_WARN_FG,
            font=fonts["small"],
            justify="left",
            anchor="w",
        )
        title_label.logical_text = title
        title_label.pack(fill="x", anchor="w")

        row = tk.Frame(inner, bg=BADGE_WARN_BG)
        row.pack(fill="x", pady=(4, 0))
        first_name = issues[0].rule_name
        ttk.Button(
            row,
            text="去填词",
            width=0,
            command=lambda name=first_name: self.app.edit_rule_by_name(name, return_to_main=True),
        ).pack(side="right", padx=(6, 0))

        shown_names = "、".join(issue.rule_name for issue in issues[:3])
        if len(issues) > 3:
            shown_names += f" 等 {len(issues)} 项"
        detail = f"涉及：{shown_names}"
        detail_label = tk.Label(
            row,
            text="\n".join(wrap_lines(detail, 196, measure_small)),
            bg=BADGE_WARN_BG,
            fg=INK,
            font=fonts["small"],
            justify="left",
            anchor="w",
        )
        detail_label.logical_text = detail
        detail_label.pack(side="left", fill="x", expand=True)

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
            badge_bg = BADGE_WARN_BG if rule.enabled else BG_INSET
            badge_fg = BADGE_WARN_FG if rule.enabled else INK2
            detail_text = ""
        elif readiness.state == READY_SAMPLE:
            badge_text = "⚠ 示例词"
            badge_bg = BADGE_WARN_BG if rule.enabled else BG_INSET
            badge_fg = BADGE_WARN_FG if rule.enabled else INK2
            detail_text = f"当前：{rule.terms[0]}" if rule.terms else ""
        elif readiness.state == READY_OK:
            badge_text = f"{len(rule.terms)} 个词"
            badge_bg = BADGE_WORDLIST_BG if rule.enabled else BG_INSET
            badge_fg = BADGE_WORDLIST_FG if rule.enabled else INK2
            detail_text = rule.terms[0] if rule.terms else ""
        else:
            badge_text = f"{len(rule.terms)} 个词"
            badge_bg = BG_INSET
            badge_fg = INK2
            detail_text = ""
        tk.Label(
            meta,
            text=badge_text,
            bg=badge_bg,
            fg=badge_fg,
            font=fonts["small"],
            padx=5,
            pady=1,
        ).pack(side="left")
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

    def _rule_options(self, body, fonts, running: bool, measure_small) -> None:
        state = "disabled" if running else "normal"
        wordlist_items = []
        other_items = []
        for index, rule in enumerate(self.app.ruleset.rules):
            cap = rule_capability(rule)
            if cap.tier == CAP_WORDLIST:
                wordlist_items.append((index, rule, rule_readiness(rule)))
            else:
                other_items.append((index, rule))

        if wordlist_items:
            self._section_header(
                body,
                "业务词表（按项目填词）",
                bg=BADGE_WORDLIST_BG,
                fg=BADGE_WORDLIST_FG,
                fonts=fonts,
                top_pad=0,
            )
            for index, rule, readiness in wordlist_items:
                self._wordlist_row(body, index, rule, readiness, fonts, state, measure_small)

        if other_items:
            self._section_header(
                body,
                "内置识别与格式规则（开箱即用）",
                bg=BADGE_BUILTIN_BG,
                fg=BADGE_BUILTIN_FG,
                fonts=fonts,
                top_pad=(10 if wordlist_items else 0),
            )
            for index, rule in other_items:
                self._builtin_row(body, index, rule, fonts, state, measure_small)

        # 「去掉页眉页脚」: its own line under the rule list, not a rule (方案.md 2.11).
        tk.Frame(body, bg=LINE2, height=1).pack(fill="x", pady=(8, 6))
        hf_var = tk.BooleanVar(value=self.app.remove_hf)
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
        tk.Frame(body, bg=LINE2, height=1).pack(fill="x", pady=(8, 0))
        n = len(self.app.ruleset.enabled_rules())
        summary_text = f"已选 {n} 类。命中文字按规则替换，PDF 位置窄时会先缩小或换成短码，图片用白色遮盖。"
        summary_label = tk.Label(
            body,
            text="\n".join(wrap_lines(summary_text, 264, measure_small)),
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            justify="left",
            anchor="w",
        )
        summary_label.logical_text = summary_text
        summary_label.pack(anchor="w", pady=(10, 8))
        ttk.Button(body, text="规则设置…", command=self.app.show_rules, state=state).pack(anchor="w", pady=(0, 4))

    def _scan_actions(self, parent, fonts, running: bool) -> None:
        app = self.app
        inner, actions = action_footer(parent)
        if running:
            n = len(app.files) or 1
            done = sum(1 for state in app.file_status if state in {"scanned", "fail"})
            current = min(done + 1, n)
            tk.Label(inner, text=f"正在扫描 {current} / {n} 个", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(
                side="left"
            )
            ttk.Button(actions, text="取消", command=app.cancel_scan).pack(side="right", fill="y")
            ttk.Progressbar(inner, mode="determinate", maximum=n, value=done).pack(
                side="left", fill="x", expand=True, padx=10
            )
            return
        hint = rescan_hint(
            from_result=app.from_result,
            cancelled=app.cancelled,
            signature_matches=app.signature_matches_memory(),
            unchecked=app.remembered_unchecks(),
        )
        row = tk.Frame(inner, bg=BG_SURFACE)
        row.pack(fill="x")
        can_go = bool(app.files) and bool(app.ruleset.enabled_rules()) and not app.output_error
        label = "重新扫描" if (app.cancelled or app.from_result) else "开始扫描"
        ttk.Button(
            actions,
            text=label,
            style="Primary.TButton",
            command=app.start_scan,
            state=("normal" if can_go else "disabled"),
        ).pack(side="right", fill="y")
        if not app.ruleset.enabled_rules():
            tk.Label(row, text="至少选一类规则", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
        ttk.Button(actions, text="‹ 返回选文件", command=app.back_to_files).pack(side="right", padx=(0, 8))
        tk.Label(row, text=MSG_BACK_FILES, bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
        if app.cancelled:
            tk.Label(row, text=MSG_CANCEL, bg=BG_SURFACE, fg="#c04700", font=fonts["small"]).pack(side="left", padx=(4, 0))
            tk.Label(row, text=MSG_CANCEL_EXTRA, bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(side="left", padx=8)
        if hint:
            color = "#c04700" if hint.startswith("规则改过了") else INK2
            prefix = "⚠ " if hint.startswith("规则改过了") else ""
            tk.Label(
                inner,
                text=prefix + hint,
                bg=BG_SURFACE,
                fg=color,
                font=fonts["small"],
                anchor="w",
                justify="left",
            ).pack(fill="x", pady=(4, 0))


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
