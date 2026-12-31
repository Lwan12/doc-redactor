"""Dedicated rule editors: detector read-only, built-in locked, custom rule, and wordlist."""

from __future__ import annotations

from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from doc_redactor.engine import redaction_label
from doc_redactor.gui.theme import (
    BAD,
    BAD_BG,
    BADGE_BUILTIN_BG,
    BADGE_BUILTIN_FG,
    BADGE_WARN_BG,
    BADGE_WARN_FG,
    BG_INSET,
    BG_LOCKED,
    BG_PAGE,
    BG_SURFACE,
    HL,
    INK,
    INK2,
    LINE,
    LINE2,
    LOCKED_FG,
    MUTED,
    OK,
    OK_BG,
    WARN,
    WARN_BG,
    action_footer,
    fit_label,
)
from doc_redactor.pattern_guess import (
    MODE_ADVANCED,
    MODE_EXAMPLES,
    MODE_PLACEHOLDER,
    MODE_TEMPLATE,
    MSG_DUP,
    TEMPLATE_DATE,
    TEMPLATE_DIGITS,
    TEMPLATES,
    TestHit,
    evaluate_rule_form,
    find_rule_test_hits,
    preview_replacement,
)
from doc_redactor.pdf_redactor import MSG_REPL_HINT
from doc_redactor.ruleset import (
    DETECTOR_REPLACEMENT_TEXT,
    HINT_LETTER_DIGIT,
    KIND_WORDLIST,
    LETTER_DIGIT_NAME,
    MSG_PLAN_EMPTY,
    PROTOCOL_LIST_NAME,
    READY_EMPTY,
    READY_SAMPLE,
    Rule,
    find_word_hits,
    rule_capability,
    rule_readiness,
)

_TONE_STYLE = {
    "ok": (OK, OK_BG),
    "warn": (WARN, WARN_BG),
    "err": (BAD, BAD_BG),
    "n": (INK2, BG_INSET),
}


def _int(value: str, default: int) -> int:
    try:
        return int(value)
    except ValueError:
        return default


def _keep_var(view, var: tk.Variable):
    """Hold a strong reference on the view so Tk variables are never garbage-collected early."""
    if not hasattr(view, "_vars"):
        view._vars = []
    view._vars.append(var)
    return var


_LIVE_DEBOUNCE_MS = 150


def _schedule_editor_eval(view, callback, delay_ms: int = _LIVE_DEBOUNCE_MS) -> None:
    if hasattr(view, "schedule_eval"):
        view.schedule_eval(callback, delay_ms)
    else:
        callback()


def _cancel_editor_eval(view) -> None:
    if hasattr(view, "_cancel_eval_job"):
        view._cancel_eval_job()


def _draft_restored_banner(parent, app, form: dict, *, padx: int = 12, pady: tuple[int, int] = (8, 0)):
    """Compact info strip shown when an unsaved editor draft was restored (REL-08)."""
    if not form.get("_draft_restored"):
        return None
    fonts = app.fonts
    banner = tk.Frame(parent, bg=BADGE_BUILTIN_BG, highlightthickness=1, highlightbackground=LINE2)
    banner.pack(fill="x", padx=padx, pady=pady)
    inner = tk.Frame(banner, bg=BADGE_BUILTIN_BG)
    inner.pack(fill="x", padx=10, pady=5)
    ttk.Button(
        inner,
        text="放弃草稿",
        command=lambda: app.discard_editor_draft(),
    ).pack(side="right", padx=(8, 0))
    fit_label(
        inner,
        "ⓘ 已恢复上次未保存草稿",
        bg=BADGE_BUILTIN_BG,
        fg=BADGE_BUILTIN_FG,
        font=fonts["small"],
    ).pack(side="left", fill="x", expand=True)
    return banner


def _apply_name_to_eval(base_ev, *, name: str, existing_names: list[str], editing_name: str | None, overwrite: bool):
    """Derive a FormEval when only rule name / overwrite changed without re-running regex matching."""
    if base_ev.status in ("guessing", "invalid", "empty", "unsure"):
        return base_ev
    trimmed = name.strip()
    duplicate = bool(trimmed) and any(item == trimmed and item != editing_name for item in existing_names)
    if duplicate and not overwrite:
        return replace(
            base_ev,
            status="dup",
            message=MSG_DUP.format(name=trimmed),
            icon="✕",
            tone="err",
            can_save=False,
            duplicate=True,
        )
    can_save = bool(trimmed) and bool(base_ev.pattern) and (base_ev.guess.ok or base_ev.status != "empty")
    return replace(
        base_ev,
        can_save=can_save,
        duplicate=duplicate,
    )


def _bind_text_sync(view, widget: tk.Text, sync_fn, *, initial: str):
    """Sync tk.Text on key, focus-out, paste, cut, modified, and pre-refresh flush."""
    state = {"last": initial, "busy": False}

    def _sync_if_changed(_event=None) -> None:
        if state["busy"]:
            return
        try:
            if not widget.winfo_exists():
                return
            current = widget.get("1.0", "end-1c")
        except tk.TclError:
            return
        if current == state["last"]:
            return
        state["busy"] = True
        try:
            state["last"] = current
            sync_fn()
        finally:
            state["busy"] = False

    def _sync_now(_event=None) -> None:
        if state["busy"]:
            return
        try:
            if not widget.winfo_exists():
                return
            current = widget.get("1.0", "end-1c")
        except tk.TclError:
            return
        state["busy"] = True
        try:
            state["last"] = current
            sync_fn()
        finally:
            state["busy"] = False

    def _on_modified(_event=None) -> None:
        try:
            if not widget.winfo_exists():
                return
            if not widget.edit_modified():
                return
            widget.edit_modified(False)
        except tk.TclError:
            return
        _sync_if_changed()

    def _on_clipboard(_event=None) -> None:
        try:
            if widget.winfo_exists():
                widget.after_idle(_sync_if_changed)
        except tk.TclError:
            pass

    try:
        widget.edit_modified(False)
    except tk.TclError:
        pass

    widget.bind("<KeyRelease>", _sync_now)
    widget.bind("<FocusOut>", _sync_if_changed)
    widget.bind("<<Paste>>", _on_clipboard)
    widget.bind("<<Cut>>", _on_clipboard)
    widget.bind("<<Modified>>", _on_modified)

    if hasattr(view, "register_flush"):
        view.register_flush(_sync_if_changed)

    def _mark_synced(value: str) -> None:
        state["last"] = value

    _mark_synced.flush = _sync_if_changed
    return _mark_synced


_EDIT_TEXT_STYLE = {
    "bg": BG_SURFACE,
    "fg": INK,
    "insertbackground": INK,
    "selectbackground": HL,
    "selectforeground": INK,
    "relief": "solid",
    "bd": 1,
    "highlightthickness": 0,
    "padx": 6,
    "pady": 4,
    "wrap": "word",
}

_AFTER_TEXT_STYLE = {
    "bg": BG_INSET,
    "fg": INK,
    "selectbackground": HL,
    "selectforeground": INK,
    "relief": "solid",
    "bd": 1,
    "highlightthickness": 0,
    "padx": 6,
    "pady": 4,
    "wrap": "word",
    "state": "disabled",
}


def paint_hits(widget: tk.Text, hits: list[TestHit]) -> None:
    widget.tag_remove("hit", "1.0", "end")
    for hit in hits:
        widget.tag_add("hit", f"1.0+{hit.start}c", f"1.0+{hit.end}c")


def _render_after_preview(widget: tk.Text, text: str, hits: list[TestHit], replacement: str) -> None:
    rendered = preview_replacement(text, hits, replacement)
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", rendered)
    widget.tag_remove("repl", "1.0", "end")
    if hits and replacement:
        ordered = sorted(hits, key=lambda h: (h.start, h.end))
        offset = 0
        last_end = -1
        repl_len = len(replacement)
        for hit in ordered:
            if hit.start < last_end:
                continue
            start = hit.start + offset
            end = start + repl_len
            widget.tag_add("repl", f"1.0+{start}c", f"1.0+{end}c")
            offset += repl_len - (hit.end - hit.start)
            last_end = hit.end
    widget.configure(state="disabled")


def _set_fit_label(
    frame: tk.Frame,
    *,
    text: str | None = None,
    bg: str | None = None,
    fg: str | None = None,
) -> None:
    if bg is not None:
        frame.configure(bg=bg)
    children = frame.winfo_children()
    if not children:
        return
    msg = children[0]
    kw = {}
    if text is not None:
        kw["text"] = text
    if bg is not None:
        kw["bg"] = bg
    if fg is not None:
        kw["fg"] = fg
    if kw:
        msg.configure(**kw)


def _build_name_field(
    parent_cell,
    *,
    form: dict,
    name_var: tk.StringVar,
    fonts: dict,
    is_new: bool,
    is_preset: bool,
    lock_reason: str = "",
    on_rename_commit=None,
) -> ttk.Entry | None:
    """Render rule/wordlist name by mode: new entry, locked preset label, or progressive rename."""
    if is_new:
        name_entry = ttk.Entry(parent_cell, textvariable=name_var)
        name_entry.pack(fill="x")
        return name_entry

    if is_preset:
        box = tk.Frame(parent_cell, bg=BG_PAGE)
        box.pack(fill="x")
        tk.Label(
            box,
            text=name_var.get().strip(),
            bg=BG_PAGE,
            fg=INK,
            font=fonts["bold"],
            anchor="w",
        ).pack(side="left")
        tk.Label(
            box,
            text=lock_reason or "预置名称，无需修改",
            bg=BG_LOCKED,
            fg=LOCKED_FG,
            font=fonts["small"],
            padx=6,
            pady=1,
        ).pack(side="left", padx=(8, 0))
        return None

    display_box = tk.Frame(parent_cell, bg=BG_PAGE)
    edit_box = tk.Frame(parent_cell, bg=BG_PAGE)
    before = [name_var.get()]

    def _show_edit() -> None:
        display_box.pack_forget()
        done_btn.pack(side="right", padx=(6, 0))
        name_entry.pack(side="left", fill="x", expand=True)
        edit_box.pack(fill="x")

    def _show_display() -> None:
        name_entry.pack_forget()
        done_btn.pack_forget()
        edit_box.pack_forget()
        display_box.pack(fill="x")

    def _enter_rename() -> None:
        before[0] = name_var.get()
        form["_renaming_name"] = True
        _show_edit()
        name_entry.focus_set()
        name_entry.selection_range(0, "end")
        name_entry.icursor("end")

    def _finish_rename(_event=None) -> str:
        trimmed = name_var.get().strip()
        if not trimmed:
            name_entry.focus_set()
            return "break"
        if name_var.get() != trimmed:
            name_var.set(trimmed)
        name_lbl.configure(text=trimmed)
        form["_renaming_name"] = False
        _show_display()
        if callable(on_rename_commit):
            on_rename_commit(trimmed)
        return "break"

    def _cancel_rename(_event=None) -> str:
        name_var.set(before[0])
        name_lbl.configure(text=before[0].strip())
        form["_renaming_name"] = False
        _show_display()
        return "break"

    name_lbl = tk.Label(
        display_box,
        text=name_var.get().strip(),
        bg=BG_PAGE,
        fg=INK,
        font=fonts["bold"],
        anchor="w",
    )
    name_lbl.pack(side="left")
    ttk.Button(
        display_box,
        text="重命名",
        style="Link.TButton",
        width=0,
        command=_enter_rename,
    ).pack(side="left", padx=(8, 0))

    done_btn = ttk.Button(edit_box, text="完成", width=0, command=_finish_rename)
    name_entry = ttk.Entry(edit_box, textvariable=name_var)
    name_entry.bind("<Return>", _finish_rename)
    name_entry.bind("<Escape>", _cancel_rename)

    if form.get("_renaming_name") or not name_var.get().strip():
        _show_edit()
        return name_entry
    display_box.pack(fill="x")
    return None


def resolve_edit_mode(form: dict) -> str:
    """Resolve active input mode cleanly while staying backward-compatible with legacy shoot forms."""
    mode = form.get("input_mode")
    if mode == MODE_ADVANCED or (form.get("adv_open") and form.get("advanced") is not None):
        return MODE_ADVANCED
    if mode == MODE_TEMPLATE or (form.get("template") and not form.get("_mode_explicit")):
        return MODE_TEMPLATE
    if mode == MODE_PLACEHOLDER:
        return MODE_PLACEHOLDER
    if not form.get("_mode_explicit") and form.get("placeholder") and not form.get("examples"):
        return MODE_PLACEHOLDER
    if mode == MODE_EXAMPLES:
        return MODE_EXAMPLES
    return MODE_EXAMPLES


def _base_mode_for_form(form: dict) -> str:
    saved = form.get("_base_mode")
    if saved in (MODE_EXAMPLES, MODE_PLACEHOLDER, MODE_TEMPLATE):
        return saved
    if form.get("template"):
        return MODE_TEMPLATE
    if form.get("placeholder") and not form.get("examples"):
        return MODE_PLACEHOLDER
    return MODE_EXAMPLES


def evaluate_edit_form(app, *, mode: str | None = None):
    form = app.rule_form
    active_mode = mode or resolve_edit_mode(form)
    names = app.ruleset.names()
    editing = None
    idx = form.get("index")
    if idx is not None and 0 <= idx < len(app.ruleset.rules):
        editing = app.ruleset.rules[idx].name
    return evaluate_rule_form(
        name=form.get("name", ""),
        examples_text=form.get("examples", ""),
        placeholder=form.get("placeholder", ""),
        test_text=form.get("test", ""),
        existing_names=names,
        overwrite=bool(form.get("overwrite")),
        case_sensitive=bool(form.get("case_sensitive")),
        template=form.get("template_kind", TEMPLATES[0]) if active_mode == MODE_TEMPLATE else None,
        template_letters=_int(str(form.get("letters", 3)), 3),
        template_sep=form.get("sep", "-"),
        template_digits=_int(str(form.get("digits", 4)), 4),
        template_digits2=_int(str(form.get("digits2", 0)), 0),
        advanced=form.get("advanced"),
        guessing=bool(form.get("guessing")),
        editing_name=editing,
        input_mode=active_mode,
    )


def build_detector_page(view) -> None:
    """Dedicated read-only page for image/region detector rules."""
    app = view.app
    idx = app.detector_form.get("index")
    if idx is None or not (0 <= idx < len(app.ruleset.rules)):
        view._list()
        return
    rule = app.ruleset.rules[idx]
    cap = rule_capability(rule)
    modified = app.ruleset.is_rule_modified(idx, desktop=True)
    fonts = app.fonts

    view._head(f"查看规则：{rule.name}")

    info, actions = action_footer(view.frame)
    tk.Label(
        info,
        text="启用或停用开关会立即生效并自动保存。",
        bg=BG_SURFACE,
        fg=INK2,
        font=fonts["small"],
        anchor="w",
    ).pack(side="left", fill="x", expand=True)
    ttk.Button(actions, text="‹ 返回", command=app.cancel_rule_edit).pack(side="right")
    if modified:
        ttk.Button(
            actions,
            text="恢复默认",
            command=lambda i=idx: app.reset_single_rule(i),
        ).pack(side="right", padx=(0, 8))

    body = tk.Frame(view.frame, bg=BG_PAGE)
    body.pack(fill="both", expand=True, padx=16, pady=12)

    card = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
    card.pack(fill="x", anchor="n")

    banner = tk.Frame(card, bg=BG_LOCKED)
    banner.pack(fill="x")
    banner_in = tk.Frame(banner, bg=BG_LOCKED)
    banner_in.pack(fill="x", padx=16, pady=12)
    tk.Label(
        banner_in,
        text=rule.name,
        bg=BG_LOCKED,
        fg=INK,
        font=fonts["title"],
    ).pack(side="left")
    tk.Label(
        banner_in,
        text="图片检测 · 系统内置（识别方式锁定）",
        bg=BADGE_BUILTIN_BG,
        fg=BADGE_BUILTIN_FG,
        font=fonts["small"],
        padx=8,
        pady=2,
    ).pack(side="left", padx=(10, 0))
    tk.Frame(card, bg=LINE2, height=1).pack(fill="x")

    content = tk.Frame(card, bg=BG_SURFACE)
    content.pack(fill="x", padx=16, pady=14)

    def detail_row(label: str) -> tk.Frame:
        r = tk.Frame(content, bg=BG_SURFACE)
        r.pack(fill="x", pady=6)
        tk.Label(
            r,
            text=label,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            width=10,
            anchor="e",
        ).pack(side="left", anchor="n", pady=2)
        cell = tk.Frame(r, bg=BG_SURFACE)
        cell.pack(side="left", fill="x", expand=True, padx=(10, 0))
        return cell

    toggle_cell = detail_row("当前状态")
    enabled_var = _keep_var(view, tk.BooleanVar(value=bool(rule.enabled)))
    ttk.Checkbutton(
        toggle_cell,
        text="启用此项图片检测（开启后扫描时会自动识别并白色遮盖）",
        variable=enabled_var,
        command=lambda: app.toggle_detector_in_form(enabled_var.get()),
    ).pack(anchor="w")

    desc_cell = detail_row("识别范围")
    desc_text = cap.summary_desc or rule.display_example() or "自动检测页面中的目标图像区域。"
    fit_label(desc_cell, desc_text, bg=BG_SURFACE, fg=INK, font=fonts["ui"]).pack(fill="x", anchor="w")

    repl_cell = detail_row("遮盖方式")
    tk.Label(
        repl_cell,
        text=DETECTOR_REPLACEMENT_TEXT,
        bg=BG_SURFACE,
        fg=INK,
        font=fonts["ui"],
        anchor="w",
    ).pack(anchor="w")

    note_box = tk.Frame(content, bg=BG_LOCKED, highlightthickness=1, highlightbackground=LINE)
    note_box.pack(fill="x", pady=(12, 0))
    note_inner = tk.Frame(note_box, bg=BG_LOCKED)
    note_inner.pack(fill="x", padx=12, pady=10)
    fit_label(
        note_inner,
        "🔒 此项用于识别图片或页面区域并直接白色遮盖，不使用替换文字，也无需填写例子。",
        bg=BG_LOCKED,
        fg=LOCKED_FG,
        font=fonts["small"],
    ).pack(fill="x", anchor="w")
    if cap.edit_scope_hint:
        fit_label(
            note_inner,
            cap.edit_scope_hint,
            bg=BG_LOCKED,
            fg=LOCKED_FG,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=(4, 0))


def build_builtin_page(view) -> None:
    """Dedicated editor for built-in locked rules: replacement editing + live real-engine test."""
    app = view.app
    form = app.builtin_form
    idx = form.get("index")
    if idx is None or not (0 <= idx < len(app.ruleset.rules)):
        view._list()
        return
    rule = app.ruleset.rules[idx]
    cap = rule_capability(rule)
    modified = app.ruleset.is_rule_modified(idx, desktop=True)
    fonts = app.fonts

    view._head(f"修改替换词：{rule.name}")

    info, actions = action_footer(view.frame)
    fit_label(
        info,
        "只修改命中后的替换文字，系统内置识别逻辑保持不变。点「确定」后生效并自动保存。",
        bg=BG_SURFACE,
        fg=INK2,
        font=fonts["small"],
    ).pack(side="left", fill="x", expand=True)
    ttk.Button(
        actions,
        text="确定",
        style="Primary.TButton",
        command=lambda: (
            view.flush_pending_edits() if hasattr(view, "flush_pending_edits") else None,
            view.flush_eval() if hasattr(view, "flush_eval") else None,
            app.save_builtin_rule(),
        ),
    ).pack(side="right", fill="y")
    ttk.Button(actions, text="取消", command=app.cancel_rule_edit).pack(side="right", padx=(0, 8))
    if modified:
        ttk.Button(
            actions,
            text="恢复默认",
            command=lambda i=idx: app.reset_single_rule(i),
        ).pack(side="right", padx=(0, 12))

    body = tk.Frame(view.frame, bg=BG_PAGE)
    body.pack(fill="both", expand=True)

    cols = tk.Frame(body, bg=BG_PAGE)
    cols.pack(fill="both", expand=True, padx=12, pady=10)
    cols.columnconfigure(0, weight=1, uniform="cols")
    cols.columnconfigure(1, weight=1, uniform="cols")
    cols.rowconfigure(0, weight=1)

    left = tk.Frame(cols, bg=BG_PAGE)
    left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    right = tk.Frame(cols, bg=BG_PAGE)
    right.grid(row=0, column=1, sticky="nsew")

    # Left: Locked info card
    lock_card = tk.Frame(left, bg=BG_LOCKED, highlightthickness=1, highlightbackground=LINE2)
    lock_card.pack(fill="x", pady=(0, 12))
    lock_in = tk.Frame(lock_card, bg=BG_LOCKED)
    lock_in.pack(fill="x", padx=12, pady=10)

    lock_head = tk.Frame(lock_in, bg=BG_LOCKED)
    lock_head.pack(fill="x", pady=(0, 6))
    tk.Label(
        lock_head,
        text=cap.kind_badge,
        bg=BADGE_BUILTIN_BG,
        fg=BADGE_BUILTIN_FG,
        font=fonts["small"],
        padx=6,
        pady=1,
    ).pack(side="right", anchor="n", padx=(8, 0))
    fit_label(
        lock_head,
        "🔒 识别方式 · 系统内置（已锁定，防止误改失效）",
        bg=BG_LOCKED,
        fg=LOCKED_FG,
        font=fonts["bold"],
    ).pack(side="left", fill="x", expand=True)

    if cap.summary_desc:
        fit_label(lock_in, cap.summary_desc, bg=BG_LOCKED, fg=INK, font=fonts["small"]).pack(
            fill="x", anchor="w", pady=(0, 4)
        )
    sample_ex = rule.display_example() or rule.name
    if rule.display_example():
        fit_label(
            lock_in,
            f"识别示例：{rule.display_example()}",
            bg=BG_LOCKED,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=(0, 4))
    if cap.edit_scope_hint:
        fit_label(lock_in, cap.edit_scope_hint, bg=BG_LOCKED, fg=LOCKED_FG, font=fonts["small"]).pack(
            fill="x", anchor="w", pady=(0, 2)
        )
    if cap.delete_lock_reason:
        fit_label(
            lock_in,
            f"ⓘ {cap.delete_lock_reason}",
            bg=BG_LOCKED,
            fg=WARN,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=(4, 0))

    # Left: Editable replacement
    repl_row = tk.Frame(left, bg=BG_PAGE)
    repl_row.pack(fill="x", pady=(2, 4))
    tk.Label(
        repl_row,
        text="替换成",
        bg=BG_PAGE,
        fg=INK2,
        font=fonts["small"],
        width=9,
        anchor="e",
    ).pack(side="left", anchor="n", pady=4)
    repl_cell = tk.Frame(repl_row, bg=BG_PAGE)
    repl_cell.pack(side="left", fill="x", expand=True, padx=(8, 0))

    initial_repl = form.get("replacement")
    if initial_repl is None:
        initial_repl = rule.replacement_text()
        form["replacement"] = initial_repl
    repl_var = _keep_var(view, tk.StringVar(value=initial_repl))
    repl_entry = ttk.Entry(repl_cell, textvariable=repl_var, font=fonts["mono_font"])
    repl_entry.pack(fill="x")
    fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
        fill="x", anchor="w", pady=(3, 0)
    )

    effect_box = tk.Frame(left, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE)
    effect_box.pack(fill="x", pady=(8, 8))
    effect_in = tk.Frame(effect_box, bg=BG_SURFACE)
    effect_in.pack(fill="x", padx=12, pady=8)
    tk.Label(effect_in, text="替换效果：", bg=BG_SURFACE, fg=INK2, font=fonts["small"]).pack(
        side="left", anchor="n", pady=1
    )
    effect_lbl = fit_label(effect_in, "", bg=BG_SURFACE, fg=INK, font=fonts["mono_font"])
    effect_lbl.pack(side="left", fill="x", expand=True)

    fit_label(
        left,
        "ⓘ 此内置规则自动处理格式与校验，无需手动改大小写。",
        bg=BG_PAGE,
        fg=LOCKED_FG,
        font=fonts["small"],
    ).pack(fill="x", anchor="w", pady=(4, 0))

    # Right: Test box with orig/after preview toggle
    rhead = tk.Frame(right, bg=BG_PAGE)
    rhead.pack(fill="x", pady=(0, 4))
    tk.Label(rhead, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(side="left")

    mode_var = _keep_var(
        view, tk.StringVar(value=form.get("preview_mode") if form.get("preview_mode") in ("orig", "after") else "orig")
    )
    toggle_box = tk.Frame(rhead, bg=BG_PAGE)
    toggle_box.pack(side="right")
    ttk.Radiobutton(
        toggle_box,
        text="原文高亮",
        value="orig",
        variable=mode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left", padx=(0, 8))
    ttk.Radiobutton(
        toggle_box,
        text="替换后效果",
        value="after",
        variable=mode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left")

    preview_slot = tk.Frame(right, bg=BG_PAGE)
    preview_slot.pack(fill="both", expand=True, pady=(0, 4))

    test_text = tk.Text(
        preview_slot, width=20, height=10, font=fonts["ui"], undo=True, **_EDIT_TEXT_STYLE
    )
    test_text.insert("1.0", form.get("test", ""))
    test_text.tag_configure("hit", background=HL, foreground=INK, underline=True)

    after_text = tk.Text(
        preview_slot,
        width=20,
        height=10,
        font=fonts["ui"],
        **_AFTER_TEXT_STYLE,
    )
    after_text.tag_configure("repl", background=OK_BG, foreground=OK)

    hit_lbl = fit_label(right, "", bg=BG_PAGE, fg=INK2, font=fonts["small"])
    hit_lbl.pack(fill="x", anchor="w", pady=(2, 0))
    tk.Label(
        right,
        text="提示：试的文字只在这个窗口里，不会存下来。",
        bg=BG_PAGE,
        fg=INK2,
        font=fonts["small"],
        anchor="w",
    ).pack(fill="x", anchor="w", pady=(4, 0))

    cache = {
        "test_key": None,
        "hits": [],
        "after_key": None,
    }

    def update_live(*_args) -> None:
        if not test_text.winfo_exists():
            return
        raw_repl = repl_var.get()
        form["replacement"] = raw_repl
        effective_repl = raw_repl.strip() or redaction_label(rule.name)
        raw_test = test_text.get("1.0", "end-1c")
        form["test"] = raw_test
        pmode = mode_var.get()
        form["preview_mode"] = pmode

        _set_fit_label(effect_lbl, text=f"{sample_ex}  →  {effective_repl}")

        if cache["test_key"] != raw_test:
            cache["hits"] = find_rule_test_hits(rule, raw_test)
            cache["test_key"] = raw_test
            paint_hits(test_text, cache["hits"])
            cache["after_key"] = None
        hits = cache["hits"]

        if pmode == "after":
            after_key = (raw_test, effective_repl, id(hits))
            if cache["after_key"] != after_key:
                _render_after_preview(after_text, raw_test, hits, effective_repl)
                cache["after_key"] = after_key
            if test_text.winfo_manager():
                test_text.pack_forget()
            if not after_text.winfo_manager():
                after_text.pack(fill="both", expand=True)
        else:
            if after_text.winfo_manager():
                after_text.pack_forget()
            if not test_text.winfo_manager():
                test_text.pack(fill="both", expand=True)

        if not raw_test:
            _set_fit_label(hit_lbl, text="贴一段包含待检信息的文字，即可验证实际命中效果。", fg=INK2)
        elif hits:
            suffix = "（当前为替换后预览，切回「原文高亮」可继续编辑）" if pmode == "after" else ""
            _set_fit_label(hit_lbl, text=f"✓ 命中 {len(hits)} 处{suffix}", fg=OK)
        else:
            _set_fit_label(
                hit_lbl,
                text="⚠ 这段文字里没有命中。请确认内容格式符合内置校验规则，或换一段文字再试。",
                fg=WARN,
            )

    def on_repl_typed(*_args) -> None:
        form["replacement"] = repl_var.get()
        _schedule_editor_eval(view, update_live)

    def on_test_typed() -> None:
        if test_text.winfo_exists():
            form["test"] = test_text.get("1.0", "end-1c")
        _schedule_editor_eval(view, update_live)

    def on_mode_clicked(*_args) -> None:
        _cancel_editor_eval(view)
        update_live()

    repl_var.trace_add("write", on_repl_typed)
    mode_var.trace_add("write", on_mode_clicked)
    _bind_text_sync(view, test_text, on_test_typed, initial=form.get("test", ""))
    update_live()


def build_custom_edit_page(view) -> None:
    """Custom rule editor with explicit 3-way mode selector and in-place live updates."""
    app = view.app
    form = app.rule_form
    idx = form.get("index")
    title = "修改规则" if idx is not None else "新增规则"
    fonts = app.fonts

    active_mode = resolve_edit_mode(form)
    form["input_mode"] = active_mode
    if active_mode in (MODE_EXAMPLES, MODE_PLACEHOLDER, MODE_TEMPLATE):
        form["_base_mode"] = active_mode
    form["template"] = active_mode == MODE_TEMPLATE
    ev = evaluate_edit_form(app, mode=active_mode)

    modified = idx is not None and app.ruleset.is_rule_modified(idx, desktop=True)

    view._head(title)

    # Pack footer BEFORE body so bottom-right buttons never clip at 960x640
    info, actions = action_footer(view.frame)
    why_lbl = fit_label(info, "", bg=BG_SURFACE, fg=INK2, font=fonts["small"])
    why_lbl.pack(side="left", fill="x", expand=True)
    save_btn = ttk.Button(
        actions,
        text="确定",
        style="Primary.TButton",
        command=lambda: (
            view.flush_pending_edits() if hasattr(view, "flush_pending_edits") else None,
            view.flush_eval() if hasattr(view, "flush_eval") else None,
            app.save_rule(),
        ),
        state=("normal" if ev.can_save else "disabled"),
    )
    save_btn.pack(side="right", fill="y")
    ttk.Button(actions, text="取消", command=app.cancel_rule_edit).pack(side="right", padx=(0, 8))
    if modified:
        ttk.Button(
            actions,
            text="恢复默认",
            command=lambda i=idx: app.reset_single_rule(i),
        ).pack(side="right", padx=(0, 12))

    body = tk.Frame(view.frame, bg=BG_PAGE)

    # Pack status bar at bottom of body BEFORE cols so it never clips
    tone_fg, tone_bg = _TONE_STYLE[ev.tone]
    status_bar = tk.Frame(body, bg=tone_bg)
    status_bar.pack(side="bottom", fill="x", padx=12, pady=(0, 8))
    status_msg = fit_label(
        status_bar,
        f"{ev.icon} {ev.message}",
        bg=tone_bg,
        fg=tone_fg,
        font=fonts["small"],
    )
    status_msg.pack(fill="x", padx=10, pady=6)

    _draft_restored_banner(body, app, form, padx=12, pady=(8, 0))

    cols = tk.Frame(body, bg=BG_PAGE)
    cols.pack(fill="both", expand=True, padx=12, pady=(8, 4))
    cols.columnconfigure(0, weight=1, uniform="cols")
    cols.columnconfigure(1, weight=1, uniform="cols")
    cols.rowconfigure(0, weight=1)
    left = tk.Frame(cols, bg=BG_PAGE)
    left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    right = tk.Frame(cols, bg=BG_PAGE)
    right.grid(row=0, column=1, sticky="nsew")

    def row(parent, label: str) -> tk.Frame:
        r = tk.Frame(parent, bg=BG_PAGE)
        r.pack(fill="x", pady=3)
        tk.Label(
            r,
            text=label,
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
            width=10,
            anchor="e",
        ).pack(side="left", anchor="n", pady=3)
        cell = tk.Frame(r, bg=BG_PAGE)
        cell.pack(side="left", fill="x", expand=True, padx=8)
        return cell

    existing_rule = (
        app.ruleset.rules[idx]
        if isinstance(idx, int) and 0 <= idx < len(app.ruleset.rules)
        else None
    )
    existing_cap = rule_capability(existing_rule) if existing_rule is not None else None
    is_new = existing_rule is None
    is_preset = existing_cap is not None and not existing_cap.can_edit_name
    if is_preset:
        form["name"] = existing_rule.name

    # Rule name
    name_var = _keep_var(
        view,
        tk.StringVar(value=existing_rule.name if is_preset else form.get("name", "")),
    )
    name_focus = _build_name_field(
        row(left, "规则名"),
        form=form,
        name_var=name_var,
        fonts=fonts,
        is_new=is_new,
        is_preset=is_preset,
        lock_reason=existing_cap.name_lock_reason if existing_cap else "",
        on_rename_commit=lambda _n: run_sync("name"),
    )

    # Explicit 3-way mode selector
    mode_row_cell = row(left, "识别方式")
    base_mode = _base_mode_for_form(form)
    radio_var = _keep_var(view, tk.StringVar(value=base_mode))
    mode_row_cell._radio_var = radio_var
    is_adv_active = active_mode == MODE_ADVANCED

    mode_radios: list[ttk.Radiobutton] = []
    for label_text, value in (
        ("贴几个例子", MODE_EXAMPLES),
        ("照样写格式", MODE_PLACEHOLDER),
        ("选模板", MODE_TEMPLATE),
    ):
        rb = ttk.Radiobutton(
            mode_row_cell,
            text=label_text,
            value=value,
            variable=radio_var,
            style="Mode.TRadiobutton",
            state=("disabled" if is_adv_active else "normal"),
            command=lambda v=value: switch_basic_mode(v),
        )
        rb.pack(side="left", padx=(0, 10))
        mode_radios.append(rb)

    # Slots rebuilt in place (created here to preserve natural tab order above desc_row)
    adv_banner_slot = tk.Frame(left, bg=BG_PAGE)
    basic_inputs_slot = tk.Frame(left, bg=BG_PAGE)

    # Tool-guessed description
    desc_cell = row(left, "工具猜到的")
    desc_row = desc_cell.master
    desc_lbl = fit_label(desc_cell, "", bg=BG_PAGE, fg=INK, font=fonts["small"])
    desc_lbl.pack(fill="x", anchor="w")

    # Case sensitive
    cs_cell = row(left, "区分大小写")
    cs_var = _keep_var(view, tk.BooleanVar(value=bool(form.get("case_sensitive", False))))
    ttk.Checkbutton(
        cs_cell,
        text="区分大小写  默认不区分：宁可多遮，不能漏遮",
        variable=cs_var,
    ).pack(anchor="w")

    # Replacement
    repl_cell = row(left, "替换成")
    if "_user_edited_repl" not in form:
        form["_user_edited_repl"] = bool((form.get("replacement") or "").strip())
    repl_init = (
        form.get("replacement") or ""
        if form["_user_edited_repl"]
        else (form.get("replacement") or redaction_label((form.get("name") or "").strip() or "规则名"))
    )
    repl_var = _keep_var(view, tk.StringVar(value=repl_init))
    repl_entry = ttk.Entry(repl_cell, textvariable=repl_var, font=fonts["mono_font"])
    repl_entry.pack(fill="x")
    fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
        fill="x", anchor="w", pady=(2, 0)
    )

    # Duplicate overwrite slot (shown/hidden in place without losing focus)
    dup_slot = tk.Frame(left, bg=BG_PAGE)
    dup_slot.pack(fill="x")
    dup_row = tk.Frame(dup_slot, bg=BG_PAGE)
    tk.Label(dup_row, text="", bg=BG_PAGE, width=10).pack(side="left")
    ov_var = _keep_var(view, tk.BooleanVar(value=bool(form.get("overwrite", False))))
    ov_chk = ttk.Checkbutton(
        dup_row,
        text=f"覆盖旧的「{form.get('name', '').strip()}」",
        variable=ov_var,
    )
    ov_chk.pack(side="left", padx=8)

    # Advanced drawer slots (rebuilt in place on toggle/mode change without full refresh)
    adv_toggle_slot = tk.Frame(left, bg=BG_PAGE)
    adv_toggle_slot.pack(fill="x", pady=(8, 3))
    adv_drawer_slot = tk.Frame(left, bg=BG_PAGE)

    # Right pane: Test box + orig/after toggle
    rhead = tk.Frame(right, bg=BG_PAGE)
    rhead.pack(fill="x", pady=(0, 4))
    tk.Label(rhead, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(side="left")

    pmode_var = _keep_var(
        view,
        tk.StringVar(
            value=form.get("preview_mode") if form.get("preview_mode") in ("orig", "after") else "orig"
        ),
    )
    ptoggle = tk.Frame(rhead, bg=BG_PAGE)
    ptoggle.pack(side="right")
    ttk.Radiobutton(
        ptoggle,
        text="原文高亮",
        value="orig",
        variable=pmode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left", padx=(0, 8))
    ttk.Radiobutton(
        ptoggle,
        text="替换后效果",
        value="after",
        variable=pmode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left")

    preview_slot = tk.Frame(right, bg=BG_PAGE)
    preview_slot.pack(fill="both", expand=True, pady=(0, 4))

    test_widget = tk.Text(
        preview_slot, width=20, height=9, font=fonts["ui"], undo=True, **_EDIT_TEXT_STYLE
    )
    test_widget.insert("1.0", form.get("test", ""))
    test_widget.tag_configure("hit", background=HL, foreground=INK, underline=True)

    after_widget = tk.Text(
        preview_slot,
        width=20,
        height=9,
        font=fonts["ui"],
        **_AFTER_TEXT_STYLE,
    )
    after_widget.tag_configure("repl", background=OK_BG, foreground=OK)

    ld_warn_slot = tk.Frame(right, bg=BG_PAGE)
    ld_warn_slot.pack(fill="x")
    ld_warn = fit_label(
        ld_warn_slot,
        f"⚠ {HINT_LETTER_DIGIT}。这是宽松写法，只要长得像「字母加数字」都会被遮。请看高亮，确认没有把不该遮的也遮了。",
        bg=BG_PAGE,
        fg=WARN,
        font=fonts["small"],
    )

    hit_lbl = fit_label(right, "", bg=BG_PAGE, fg=INK2, font=fonts["small"])
    hit_lbl.pack(fill="x", anchor="w")
    tk.Label(
        right,
        text="提示：试的文字只在这个窗口里，不会存下来。",
        bg=BG_PAGE,
        fg=INK2,
        font=fonts["small"],
        anchor="w",
    ).pack(fill="x", anchor="w", pady=(4, 0))

    editing_name = None
    if idx is not None and 0 <= idx < len(app.ruleset.rules):
        editing_name = app.ruleset.rules[idx].name

    def _current_match_sig(cur_mode: str) -> tuple:
        return (
            cur_mode,
            form.get("examples", "") if cur_mode == MODE_EXAMPLES else "",
            form.get("placeholder", "") if cur_mode == MODE_PLACEHOLDER else "",
            form.get("template_kind", TEMPLATES[0]) if cur_mode == MODE_TEMPLATE else "",
            _int(str(form.get("letters", 3)), 3) if cur_mode == MODE_TEMPLATE else 0,
            form.get("sep", "-") if cur_mode == MODE_TEMPLATE else "",
            _int(str(form.get("digits", 4)), 4) if cur_mode == MODE_TEMPLATE else 0,
            _int(str(form.get("digits2", 0)), 0) if cur_mode == MODE_TEMPLATE else 0,
            form.get("advanced") if cur_mode == MODE_ADVANCED else None,
            bool(form.get("case_sensitive")),
            form.get("test", ""),
            bool(form.get("guessing")),
        )

    cache = {
        "match_sig": _current_match_sig(active_mode),
        "last_ev": ev,
        "base_ev": ev if ev.status != "dup" else None,
        "last_name_key": (form.get("name", ""), bool(form.get("overwrite"))),
        "painted_sig": None,
        "after_key": None,
    }
    refs: dict[str, object] = {
        "ex_widget": None,
        "flush_ex": None,
        "flush_test": None,
        "ph_var": None,
        "ph_entry": None,
        "tpl_kind_var": None,
        "tpl_box": None,
        "letters_var": None,
        "sep_var": None,
        "digits_var": None,
        "digits2_var": None,
        "adv_var": None,
        "adv_entry": None,
        "basic_traces": [],
        "adv_traces": [],
        "toggle_sig": None,
    }
    syncing = {"busy": False}
    pending_sources: set[str] = set()

    def _clear_traces(bucket_key: str) -> None:
        items = refs.get(bucket_key) or []
        for var, trace_id in items:
            try:
                var.trace_remove("write", trace_id)
            except tk.TclError:
                pass
        refs[bucket_key] = []

    def _clear_slot(slot: tk.Frame) -> None:
        for child in list(slot.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass

    def _flush_text_widgets() -> None:
        flush_ex = refs.get("flush_ex")
        if callable(flush_ex):
            flush_ex()
        flush_test = refs.get("flush_test")
        if callable(flush_test):
            flush_test()

    def _rebuild_adv_banner_slot(adv_now: bool) -> None:
        _clear_slot(adv_banner_slot)
        if not adv_now:
            if adv_banner_slot.winfo_manager():
                adv_banner_slot.pack_forget()
            return
        adv_banner = tk.Frame(adv_banner_slot, bg=WARN_BG, highlightthickness=1, highlightbackground=LINE2)
        adv_banner.pack(fill="x", pady=(4, 4))
        adv_banner_in = tk.Frame(adv_banner, bg=WARN_BG)
        adv_banner_in.pack(fill="x", padx=10, pady=6)
        ttk.Button(
            adv_banner_in,
            text="切回基础方式",
            command=lambda: switch_basic_mode(_base_mode_for_form(form), save_adv=True),
        ).pack(side="right", padx=(8, 0))
        fit_label(
            adv_banner_in,
            "ⓘ 当前按高级匹配写法生效（基础方式已暂锁）",
            bg=WARN_BG,
            fg=WARN,
            font=fonts["small"],
        ).pack(side="left", fill="x", expand=True)
        if not adv_banner_slot.winfo_manager():
            adv_banner_slot.pack(fill="x", before=desc_row)

    def _rebuild_basic_inputs_slot() -> None:
        _clear_traces("basic_traces")
        refs["ex_widget"] = None
        refs["flush_ex"] = None
        refs["ph_var"] = None
        refs["ph_entry"] = None
        refs["tpl_kind_var"] = None
        refs["tpl_box"] = None
        refs["letters_var"] = None
        refs["sep_var"] = None
        refs["digits_var"] = None
        refs["digits2_var"] = None
        _clear_slot(basic_inputs_slot)

        def _track_basic_var(var: tk.Variable, cb) -> None:
            tid = var.trace_add("write", cb)
            refs["basic_traces"].append((var, tid))

        base = _base_mode_for_form(form)
        if base == MODE_TEMPLATE:
            tpl_cell = row(basic_inputs_slot, "模板")
            tpl_kind_var = tk.StringVar(value=form.get("template_kind", TEMPLATES[0]))
            refs["tpl_kind_var"] = tpl_kind_var
            tpl_box = ttk.Combobox(tpl_cell, values=list(TEMPLATES), textvariable=tpl_kind_var, state="readonly")
            tpl_box.pack(side="left")
            tpl_box.bind("<<ComboboxSelected>>", on_tpl_kind)
            refs["tpl_box"] = tpl_box
            cur_tpl = tpl_kind_var.get()
            if cur_tpl == TEMPLATE_DIGITS:
                c4 = row(basic_inputs_slot, "数字几位")
                digits_var = tk.StringVar(value=str(form.get("digits", 4)))
                refs["digits_var"] = digits_var
                _track_basic_var(digits_var, lambda *_: schedule_live("template"))
                ttk.Entry(c4, textvariable=digits_var, width=6).pack(side="left")
                tk.Label(c4, text="位", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left", padx=4)
            elif cur_tpl == TEMPLATE_DATE:
                c3 = row(basic_inputs_slot, "分隔符")
                sep_var = tk.StringVar(value=form.get("sep", "-"))
                refs["sep_var"] = sep_var
                _track_basic_var(sep_var, lambda *_: schedule_live("template"))
                ttk.Entry(c3, textvariable=sep_var, width=6).pack(side="left")
                fit_label(c3, "如 -、/ 或 .（如 2026-09-12）", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
                    side="left", fill="x", expand=True, padx=(6, 0)
                )
            else:
                c2 = row(basic_inputs_slot, "字母几位")
                letters_var = tk.StringVar(value=str(form.get("letters", 3)))
                refs["letters_var"] = letters_var
                _track_basic_var(letters_var, lambda *_: schedule_live("template"))
                ttk.Entry(c2, textvariable=letters_var, width=6).pack(side="left")
                tk.Label(c2, text="位", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left", padx=4)

                c3 = row(basic_inputs_slot, "分隔符")
                sep_var = tk.StringVar(value=form.get("sep", "-"))
                refs["sep_var"] = sep_var
                _track_basic_var(sep_var, lambda *_: schedule_live("template"))
                ttk.Entry(c3, textvariable=sep_var, width=6).pack(side="left")
                fit_label(c3, "横线填 -，没有就留空", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
                    side="left", fill="x", expand=True, padx=(6, 0)
                )

                c4 = row(basic_inputs_slot, "数字几位")
                digits_var = tk.StringVar(value=str(form.get("digits", 4)))
                digits2_var = tk.StringVar(value=str(form.get("digits2", 3)))
                refs["digits_var"] = digits_var
                refs["digits2_var"] = digits2_var
                _track_basic_var(digits_var, lambda *_: schedule_live("template"))
                _track_basic_var(digits2_var, lambda *_: schedule_live("template"))
                ttk.Entry(c4, textvariable=digits_var, width=5).pack(side="left")
                tk.Label(c4, text="位，再接：", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(side="left")
                ttk.Entry(c4, textvariable=digits2_var, width=5).pack(side="left")
                fit_label(c4, "位（没有留空）", bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
                    side="left", fill="x", expand=True, padx=(4, 0)
                )
        elif base == MODE_PLACEHOLDER:
            ph_cell = row(basic_inputs_slot, "格式写法")
            ph_var = tk.StringVar(value=form.get("placeholder", ""))
            refs["ph_var"] = ph_var
            _track_basic_var(ph_var, lambda *_: schedule_live("placeholder"))
            ph_entry = ttk.Entry(ph_cell, textvariable=ph_var, font=fonts["mono_font"])
            ph_entry.pack(fill="x")
            refs["ph_entry"] = ph_entry
            fit_label(
                ph_cell,
                "照样写格式，如 PROJ-####（# 代表一位数字，@ 代表一位字母，其他字符按原样匹配）。",
                bg=BG_PAGE,
                fg=INK2,
                font=fonts["small"],
            ).pack(fill="x", anchor="w", pady=(3, 0))
        else:
            ex_cell = row(basic_inputs_slot, "例子")
            ex_widget = tk.Text(
                ex_cell, width=20, height=3, font=fonts["mono_font"], undo=True, **_EDIT_TEXT_STYLE
            )
            ex_widget.insert("1.0", form.get("examples", ""))
            ex_widget.pack(fill="x")
            mark_ex = _bind_text_sync(
                None,
                ex_widget,
                lambda: schedule_live("examples"),
                initial=form.get("examples", ""),
            )
            refs["ex_widget"] = ex_widget
            refs["flush_ex"] = mark_ex.flush
            fit_label(
                ex_cell,
                "每行贴一个真实例子（1～3 个即可），只在本机用。",
                bg=BG_PAGE,
                fg=INK2,
                font=fonts["small"],
            ).pack(fill="x", anchor="w", pady=(3, 0))

    def _rebuild_adv_toggle_slot() -> None:
        _clear_slot(adv_toggle_slot)
        adv_open_now = bool(form.get("adv_open", False))
        adv_now = resolve_edit_mode(form) == MODE_ADVANCED
        has_saved_adv = bool(form.get("_saved_advanced")) and not adv_now
        show_collapsed_badge = (not adv_open_now) and adv_now
        compact_toggle = show_collapsed_badge or has_saved_adv
        toggle_label = (
            ("▼" if adv_open_now else "▶") + " 高级设置"
            if compact_toggle
            else ("▼" if adv_open_now else "▶") + " 高级设置（会写匹配写法的同事才需要）"
        )
        ttk.Button(
            adv_toggle_slot,
            text=toggle_label,
            command=toggle_adv,
        ).pack(side="left")

        if show_collapsed_badge:
            tk.Label(
                adv_toggle_slot,
                text="ⓘ 当前仍按高级匹配写法生效",
                bg=WARN_BG,
                fg=WARN,
                font=fonts["small"],
                padx=6,
                pady=2,
            ).pack(side="left", padx=(8, 0))
        elif has_saved_adv:
            ttk.Button(
                adv_toggle_slot,
                text="恢复高级写法",
                style="Link.TButton",
                command=restore_saved_advanced,
            ).pack(side="left", padx=(8, 0))
        refs["toggle_sig"] = (adv_open_now, adv_now, has_saved_adv)

    def _rebuild_adv_drawer_slot() -> None:
        _clear_traces("adv_traces")
        refs["adv_var"] = None
        refs["adv_entry"] = None
        _clear_slot(adv_drawer_slot)
        if not bool(form.get("adv_open", False)):
            if adv_drawer_slot.winfo_manager():
                adv_drawer_slot.pack_forget()
            return
        fit_label(
            adv_drawer_slot,
            "直接改匹配写法，右边的高亮会跟着变。不会写就别动，用上面的基础方式就行。",
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
        ).pack(fill="x", anchor="w")
        cur_ev = cache["last_ev"]
        adv_init = form.get("advanced") if form.get("advanced") is not None else (cur_ev.guess.inner_pattern or "")
        adv_var = tk.StringVar(value=adv_init)
        refs["adv_var"] = adv_var
        tid = adv_var.trace_add("write", lambda *_: schedule_live("advanced"))
        refs["adv_traces"].append((adv_var, tid))
        adv_entry = ttk.Entry(adv_drawer_slot, textvariable=adv_var, font=fonts["mono_font"])
        adv_entry.pack(fill="x", pady=3)
        refs["adv_entry"] = adv_entry
        if not adv_drawer_slot.winfo_manager():
            adv_drawer_slot.pack(fill="x", after=adv_toggle_slot)

    def _rebuild_mode_slots() -> None:
        cur_mode = resolve_edit_mode(form)
        adv_now = cur_mode == MODE_ADVANCED
        base = _base_mode_for_form(form)
        prev_busy = syncing["busy"]
        syncing["busy"] = True
        try:
            _rebuild_basic_inputs_slot()
            _rebuild_adv_banner_slot(adv_now)
            if adv_now:
                if basic_inputs_slot.winfo_manager():
                    basic_inputs_slot.pack_forget()
            elif not basic_inputs_slot.winfo_manager():
                basic_inputs_slot.pack(fill="x", before=desc_row)
            _rebuild_adv_toggle_slot()
            _rebuild_adv_drawer_slot()
            for rb in mode_radios:
                rb.configure(state=("disabled" if adv_now else "normal"))
            radio_var.set(base)
        finally:
            syncing["busy"] = prev_busy
        recompute()

    def toggle_adv() -> None:
        _flush_text_widgets()
        _cancel_editor_eval(view)
        form["adv_open"] = not bool(form.get("adv_open", False))
        prev_busy = syncing["busy"]
        syncing["busy"] = True
        try:
            _rebuild_adv_toggle_slot()
            _rebuild_adv_drawer_slot()
        finally:
            syncing["busy"] = prev_busy
        recompute()

    def switch_basic_mode(chosen: str, *, save_adv: bool = False) -> None:
        _flush_text_widgets()
        _cancel_editor_eval(view)
        pending_sources.clear()
        prev_adv = form.get("advanced")
        if save_adv and prev_adv is not None and str(prev_adv).strip():
            form["_saved_advanced"] = str(prev_adv)
        form["input_mode"] = chosen
        form["_base_mode"] = chosen
        form["_mode_explicit"] = True
        form["template"] = chosen == MODE_TEMPLATE
        form["advanced"] = None
        form["guessing"] = False
        _rebuild_mode_slots()

    def restore_saved_advanced() -> None:
        saved = form.pop("_saved_advanced", None)
        if saved is None:
            return
        _flush_text_widgets()
        _cancel_editor_eval(view)
        pending_sources.clear()
        form["advanced"] = saved
        form["input_mode"] = MODE_ADVANCED
        form["_mode_explicit"] = True
        form["adv_open"] = True
        form["guessing"] = False
        _rebuild_mode_slots()

    def on_tpl_kind(_event=None) -> None:
        tpl_kind_var = refs.get("tpl_kind_var")
        if tpl_kind_var is None:
            return
        chosen = tpl_kind_var.get()
        if form.get("template_kind") != chosen:
            _flush_text_widgets()
            _cancel_editor_eval(view)
            pending_sources.clear()
            form["template_kind"] = chosen
            form["advanced"] = None
            form["guessing"] = False
            _rebuild_mode_slots()

    def _sync_input_field(source: str) -> None:
        ex_widget = refs.get("ex_widget")
        ph_var = refs.get("ph_var")
        letters_var = refs.get("letters_var")
        sep_var = refs.get("sep_var")
        digits_var = refs.get("digits_var")
        digits2_var = refs.get("digits2_var")
        adv_var = refs.get("adv_var")
        if source == "name":
            if is_preset:
                form["name"] = existing_rule.name
                return
            form["name"] = name_var.get()
            if not form.get("_user_edited_repl"):
                prev = syncing["busy"]
                syncing["busy"] = True
                try:
                    repl_var.set(redaction_label(form.get("name", "").strip() or "规则名"))
                finally:
                    syncing["busy"] = prev
        elif source == "repl":
            form["_user_edited_repl"] = True
            form["replacement"] = repl_var.get()
        elif source == "examples" and ex_widget is not None:
            if ex_widget.winfo_exists():
                form["examples"] = ex_widget.get("1.0", "end-1c")
            form["advanced"] = None
            form["guessing"] = False
        elif source == "placeholder" and ph_var is not None:
            form["placeholder"] = ph_var.get()
            form["advanced"] = None
            form["guessing"] = False
        elif source == "template":
            if letters_var is not None:
                form["letters"] = _int(letters_var.get(), 3)
            if sep_var is not None:
                form["sep"] = sep_var.get()
            if digits_var is not None:
                form["digits"] = _int(digits_var.get(), 4)
            if digits2_var is not None:
                form["digits2"] = _int(digits2_var.get(), 0)
            form["advanced"] = None
            form["guessing"] = False
        elif source == "advanced" and adv_var is not None:
            form["advanced"] = adv_var.get()
            form["input_mode"] = MODE_ADVANCED
            form["_mode_explicit"] = True
            form["guessing"] = False
            form.pop("_saved_advanced", None)
        elif source == "test":
            if test_widget.winfo_exists():
                form["test"] = test_widget.get("1.0", "end-1c")
        elif source == "cs":
            form["case_sensitive"] = bool(cs_var.get())
        elif source == "ov":
            form["overwrite"] = bool(ov_var.get())
        elif source == "pmode":
            form["preview_mode"] = pmode_var.get()

    def recompute(*_args, source: str = "") -> None:
        if syncing["busy"] or not test_widget.winfo_exists():
            return
        syncing["busy"] = True
        try:
            sources = set(pending_sources)
            pending_sources.clear()
            if source:
                sources.add(source)

            ex_widget = refs.get("ex_widget")
            ph_var = refs.get("ph_var")
            letters_var = refs.get("letters_var")
            sep_var = refs.get("sep_var")
            digits_var = refs.get("digits_var")
            digits2_var = refs.get("digits2_var")
            adv_var = refs.get("adv_var")

            form["name"] = existing_rule.name if is_preset else name_var.get()
            form["case_sensitive"] = bool(cs_var.get())
            form["overwrite"] = bool(ov_var.get())
            form["test"] = test_widget.get("1.0", "end-1c")
            form["preview_mode"] = pmode_var.get()

            if "repl" in sources:
                form["_user_edited_repl"] = True
                form["replacement"] = repl_var.get()
            elif "name" in sources and not form.get("_user_edited_repl"):
                repl_var.set(redaction_label(form.get("name", "").strip() or "规则名"))
            if "examples" in sources and ex_widget is not None and ex_widget.winfo_exists():
                form["examples"] = ex_widget.get("1.0", "end-1c")
                form["advanced"] = None
                form["guessing"] = False
            if "placeholder" in sources and ph_var is not None:
                form["placeholder"] = ph_var.get()
                form["advanced"] = None
                form["guessing"] = False
            if "template" in sources:
                if letters_var is not None:
                    form["letters"] = _int(letters_var.get(), 3)
                if sep_var is not None:
                    form["sep"] = sep_var.get()
                if digits_var is not None:
                    form["digits"] = _int(digits_var.get(), 4)
                if digits2_var is not None:
                    form["digits2"] = _int(digits2_var.get(), 0)
                form["advanced"] = None
                form["guessing"] = False
            if "advanced" in sources and adv_var is not None:
                form["advanced"] = adv_var.get()
                form["input_mode"] = MODE_ADVANCED
                form["_mode_explicit"] = True
                form["guessing"] = False
                form.pop("_saved_advanced", None)

            cur_mode = resolve_edit_mode(form)
            form["input_mode"] = cur_mode
            adv_now = cur_mode == MODE_ADVANCED

            if adv_now:
                if basic_inputs_slot.winfo_manager():
                    basic_inputs_slot.pack_forget()
                if not adv_banner_slot.winfo_children() or not adv_banner_slot.winfo_manager():
                    _rebuild_adv_banner_slot(True)
                for rb in mode_radios:
                    rb.configure(state="disabled")
            else:
                if adv_banner_slot.winfo_manager() or adv_banner_slot.winfo_children():
                    _rebuild_adv_banner_slot(False)
                if not basic_inputs_slot.winfo_manager():
                    basic_inputs_slot.pack(fill="x", before=desc_row)
                for rb in mode_radios:
                    rb.configure(state="normal")

            adv_open_now = bool(form.get("adv_open", False))
            has_saved_adv = bool(form.get("_saved_advanced")) and not adv_now
            if refs["toggle_sig"] != (adv_open_now, adv_now, has_saved_adv):
                _rebuild_adv_toggle_slot()

            sig = _current_match_sig(cur_mode)
            name_key = (form.get("name", ""), bool(form.get("overwrite")))
            if sig != cache["match_sig"]:
                cur_ev = evaluate_edit_form(app, mode=cur_mode)
                cache["match_sig"] = sig
                cache["last_ev"] = cur_ev
                cache["base_ev"] = cur_ev if cur_ev.status != "dup" else None
                cache["last_name_key"] = name_key
                cache["after_key"] = None
            elif name_key == cache["last_name_key"]:
                cur_ev = cache["last_ev"]
            elif cache["base_ev"] is not None:
                cur_ev = _apply_name_to_eval(
                    cache["base_ev"],
                    name=form.get("name", ""),
                    existing_names=app.ruleset.names(),
                    editing_name=editing_name,
                    overwrite=bool(form.get("overwrite")),
                )
                cache["last_ev"] = cur_ev
                cache["last_name_key"] = name_key
                cache["after_key"] = None
            else:
                cur_ev = evaluate_edit_form(app, mode=cur_mode)
                cache["last_ev"] = cur_ev
                if cur_ev.status != "dup":
                    cache["base_ev"] = cur_ev
                cache["last_name_key"] = name_key
                cache["after_key"] = None

            if adv_var is not None and "advanced" not in sources and form.get("advanced") is None:
                expected_adv = cur_ev.guess.inner_pattern or ""
                if adv_var.get() != expected_adv:
                    adv_var.set(expected_adv)

            if cur_mode == MODE_ADVANCED:
                desc_text = cur_ev.guess.description or "按高级匹配写法识别"
                desc_fg = INK if not cur_ev.invalid else BAD
            elif cur_ev.guess.ok:
                desc_text = cur_ev.guess.description
                desc_fg = INK
            else:
                desc_text = "—（还没猜）"
                desc_fg = MUTED
            _set_fit_label(desc_lbl, text=desc_text, fg=desc_fg)

            t_fg, t_bg = _TONE_STYLE[cur_ev.tone]
            status_bar.configure(bg=t_bg)
            _set_fit_label(status_msg, text=f"{cur_ev.icon} {cur_ev.message}", bg=t_bg, fg=t_fg)

            effective_repl = (form.get("replacement") or repl_var.get() or "").strip() or redaction_label(
                form.get("name") or "规则名"
            )
            raw_test = form.get("test", "")
            paint_key = (sig, id(cur_ev.hits), len(cur_ev.hits))
            if cache["painted_sig"] != paint_key:
                paint_hits(test_widget, cur_ev.hits)
                cache["painted_sig"] = paint_key

            if pmode_var.get() == "after":
                after_key = (raw_test, effective_repl, id(cur_ev.hits), len(cur_ev.hits))
                if cache["after_key"] != after_key:
                    _render_after_preview(after_widget, raw_test, cur_ev.hits, effective_repl)
                    cache["after_key"] = after_key
                if test_widget.winfo_manager():
                    test_widget.pack_forget()
                if not after_widget.winfo_manager():
                    after_widget.pack(fill="both", expand=True)
            else:
                if after_widget.winfo_manager():
                    after_widget.pack_forget()
                if not test_widget.winfo_manager():
                    test_widget.pack(fill="both", expand=True)

            if form.get("name") == LETTER_DIGIT_NAME:
                if not ld_warn.winfo_manager():
                    ld_warn.pack(fill="x", anchor="w", pady=(0, 4))
            elif ld_warn.winfo_manager():
                ld_warn.pack_forget()

            if raw_test and (cur_ev.guess.ok or cur_mode == MODE_ADVANCED) and not cur_ev.invalid:
                if pmode_var.get() == "after":
                    _set_fit_label(
                        hit_lbl,
                        text=f"命中 {len(cur_ev.hits)} 处（当前为替换后预览，切回「原文高亮」可继续编辑）",
                    )
                elif "命中" not in cur_ev.message:
                    _set_fit_label(hit_lbl, text=f"命中 {len(cur_ev.hits)} 处")
                else:
                    _set_fit_label(hit_lbl, text="")
            else:
                _set_fit_label(hit_lbl, text="")

            if cur_ev.duplicate:
                ov_chk.configure(text=f"覆盖旧的「{form.get('name', '').strip()}」")
                if not dup_row.winfo_manager():
                    dup_row.pack(fill="x", pady=3)
            elif dup_row.winfo_manager():
                dup_row.pack_forget()

            why_text = (
                "点「确定」后这条规则才会改好，并自动保存。没点之前，现有规则和原文件都不会变。"
                if cur_ev.can_save
                else f"还不能确定：{cur_ev.message}"
            )
            _set_fit_label(why_lbl, text=why_text)
            save_btn.configure(state=("normal" if cur_ev.can_save else "disabled"))
        finally:
            syncing["busy"] = False

    def schedule_live(source: str) -> None:
        if syncing["busy"]:
            return
        _sync_input_field(source)
        pending_sources.add(source)
        _schedule_editor_eval(view, recompute)

    def run_sync(source: str) -> None:
        if syncing["busy"]:
            return
        _cancel_editor_eval(view)
        _sync_input_field(source)
        recompute(source=source)

    name_var.trace_add("write", lambda *_: schedule_live("name"))
    cs_var.trace_add("write", lambda *_: run_sync("cs"))
    ov_var.trace_add("write", lambda *_: run_sync("ov"))
    repl_var.trace_add("write", lambda *_: schedule_live("repl"))
    pmode_var.trace_add("write", lambda *_: run_sync("pmode"))
    mark_test = _bind_text_sync(view, test_widget, lambda: schedule_live("test"), initial=form.get("test", ""))
    refs["flush_test"] = mark_test.flush
    if hasattr(view, "register_flush"):
        view.register_flush(lambda: refs["flush_ex"]() if callable(refs.get("flush_ex")) else None)

    _rebuild_mode_slots()
    body.pack(fill="both", expand=True)

    focus_target = None
    if name_focus is not None:
        focus_target = name_focus
    elif resolve_edit_mode(form) == MODE_ADVANCED and refs.get("adv_entry") is not None:
        focus_target = refs["adv_entry"]
    elif refs.get("ex_widget") is not None:
        focus_target = refs["ex_widget"]
    elif refs.get("ph_entry") is not None:
        focus_target = refs["ph_entry"]
    elif refs.get("tpl_box") is not None:
        focus_target = refs["tpl_box"]
    else:
        focus_target = repl_entry
    try:
        focus_target.focus_set()
    except tk.TclError:
        pass


def build_words_page(view) -> None:
    """Wordlist editor with readiness banner, locked case-sensitivity for 方案号清单, and live updates."""
    app = view.app
    form = app.word_form
    idx = form.get("index")
    existing_rule = (
        app.ruleset.rules[idx]
        if isinstance(idx, int) and 0 <= idx < len(app.ruleset.rules)
        else None
    )
    existing_cap = rule_capability(existing_rule) if existing_rule is not None else None
    is_new = existing_rule is None
    is_preset = existing_cap is not None and not existing_cap.can_edit_name
    if is_preset:
        form["name"] = existing_rule.name

    words = list(form.get("words") or [])
    cur_name = existing_rule.name if is_preset else (form.get("name") or "").strip()
    is_plan = cur_name == PROTOCOL_LIST_NAME or form.get("kind") == "plan"
    fonts = app.fonts

    probe_rule = Rule(
        name=cur_name,
        kind=KIND_WORDLIST,
        enabled=True,
        terms=words,
        case_sensitive=bool(form.get("case_sensitive")),
        replacement=form.get("replacement") or "",
    )
    cap = rule_capability(probe_rule)
    readiness = rule_readiness(probe_rule)
    modified = idx is not None and app.ruleset.is_rule_modified(idx, desktop=True)

    title = "新增词表" if idx is None else f"修改词表：{form.get('name') or ''}"
    view._head(title)

    # Pack footer BEFORE body so bottom-right buttons never clip at 960x640
    info, actions = action_footer(view.frame)
    why_lbl = fit_label(info, "", bg=BG_SURFACE, fg=INK2, font=fonts["small"])
    why_lbl.pack(side="left", fill="x", expand=True)
    save_btn = ttk.Button(
        actions,
        text="确定",
        style="Primary.TButton",
        command=lambda: (
            view.flush_pending_edits() if hasattr(view, "flush_pending_edits") else None,
            view.flush_eval() if hasattr(view, "flush_eval") else None,
            app.save_words(),
        ),
    )
    save_btn.pack(side="right", fill="y")
    ttk.Button(actions, text="取消", command=app.cancel_rule_edit).pack(side="right", padx=(0, 8))
    if modified:
        ttk.Button(
            actions,
            text="恢复默认",
            command=lambda i=idx: app.reset_single_rule(i),
        ).pack(side="right", padx=(0, 12))

    outer = tk.Frame(view.frame, bg=BG_PAGE)
    outer.pack(fill="both", expand=True, padx=12, pady=8)

    _draft_restored_banner(outer, app, form, padx=0, pady=(0, 8))

    # Readiness banner at top of body when empty or sample-only
    if readiness.state == READY_EMPTY:
        banner = tk.Frame(outer, bg=BADGE_WARN_BG, highlightthickness=1, highlightbackground=LINE2)
        banner.pack(fill="x", pady=(0, 8))
        b_in = tk.Frame(banner, bg=BADGE_WARN_BG)
        b_in.pack(fill="x", padx=10, pady=6)
        fit_label(
            b_in,
            "⚠ 词表还是空的，扫描时不会命中任何内容",
            bg=BADGE_WARN_BG,
            fg=BADGE_WARN_FG,
            font=fonts["small"],
        ).pack(side="left", fill="x", expand=True)
    elif readiness.state == READY_SAMPLE:
        banner = tk.Frame(outer, bg=BADGE_WARN_BG, highlightthickness=1, highlightbackground=LINE2)
        banner.pack(fill="x", pady=(0, 8))
        b_in = tk.Frame(banner, bg=BADGE_WARN_BG)
        b_in.pack(fill="x", padx=10, pady=6)
        ttk.Button(
            b_in,
            text="清除示例词",
            command=app.clear_sample_words,
        ).pack(side="right", padx=(8, 0))
        fit_label(
            b_in,
            "⚠ 当前只有示例词，扫描真实文档前请换成你的真实名称",
            bg=BADGE_WARN_BG,
            fg=BADGE_WARN_FG,
            font=fonts["small"],
        ).pack(side="left", fill="x", expand=True)

    body = tk.Frame(outer, bg=BG_PAGE)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1, uniform="cols")
    body.columnconfigure(1, weight=1, uniform="cols")
    body.rowconfigure(0, weight=1)

    left = tk.Frame(body, bg=BG_PAGE)
    left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    right = tk.Frame(body, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
    right.grid(row=0, column=1, sticky="nsew")

    def labeled(text: str) -> tk.Frame:
        r = tk.Frame(left, bg=BG_PAGE)
        r.pack(fill="x", pady=3)
        tk.Label(
            r,
            text=text,
            bg=BG_PAGE,
            fg=INK2,
            font=fonts["small"],
            width=10,
            anchor="e",
        ).pack(side="left", anchor="n", pady=3)
        cell = tk.Frame(r, bg=BG_PAGE)
        cell.pack(side="left", fill="x", expand=True, padx=8)
        return cell

    name_var = _keep_var(
        view,
        tk.StringVar(value=existing_rule.name if is_preset else form.get("name", "")),
    )

    def _on_word_rename_commit(new_name: str) -> None:
        title_lbl = getattr(view, "_title_lbl", None)
        if title_lbl is not None and title_lbl.winfo_exists():
            title_lbl.configure(text=f"修改词表：{new_name}")
        run_sync("name")

    name_focus = _build_name_field(
        labeled("词表名"),
        form=form,
        name_var=name_var,
        fonts=fonts,
        is_new=is_new,
        is_preset=is_preset,
        lock_reason=existing_cap.name_lock_reason if existing_cap else "",
        on_rename_commit=_on_word_rename_commit,
    )

    cs_locked = not cap.can_edit_case_sensitive or cur_name == PROTOCOL_LIST_NAME
    if cs_locked:
        form["case_sensitive"] = False
    cs_var = _keep_var(view, tk.BooleanVar(value=False if cs_locked else bool(form.get("case_sensitive", False))))
    cs_cell = labeled("区分大小写")
    cs_chk = ttk.Checkbutton(
        cs_cell,
        text="区分大小写  默认不区分：宁可多遮，不能漏遮",
        variable=cs_var,
        state=("disabled" if cs_locked else "normal"),
    )
    cs_chk.pack(anchor="w")
    cs_lock_lbl = fit_label(
        cs_cell,
        f"🔒 {cap.case_lock_reason}" if cs_locked and cap.case_lock_reason else "",
        bg=BG_PAGE,
        fg=LOCKED_FG,
        font=fonts["small"],
    )
    if cs_locked and cap.case_lock_reason:
        cs_lock_lbl.pack(fill="x", anchor="w", pady=(2, 0))

    if "_user_edited_repl" not in form:
        form["_user_edited_repl"] = bool((form.get("replacement") or "").strip())
    repl_init = (
        form.get("replacement") or ""
        if form["_user_edited_repl"]
        else (form.get("replacement") or redaction_label((form.get("name") or "").strip() or "规则名"))
    )
    repl_var = _keep_var(view, tk.StringVar(value=repl_init))
    repl_cell = labeled("替换成")
    ttk.Entry(repl_cell, textvariable=repl_var, font=fonts["mono_font"]).pack(fill="x")
    fit_label(repl_cell, MSG_REPL_HINT, bg=BG_PAGE, fg=INK2, font=fonts["small"]).pack(
        fill="x", anchor="w", pady=(2, 0)
    )

    add_cell = labeled("加词")
    add_box = tk.Text(add_cell, width=20, height=3, font=fonts["ui"], undo=True, **_EDIT_TEXT_STYLE)
    initial_incoming = form.get("incoming", "")
    add_box.insert("1.0", initial_incoming)
    add_box.pack(fill="x")
    mark_add_synced = _bind_text_sync(
        view,
        add_box,
        lambda: form.__setitem__("incoming", add_box.get("1.0", "end-1c")),
        initial=initial_incoming,
    )
    fit_label(
        add_cell,
        "每行写一个方案号，比如 AAA0000。可以一次粘贴一整列。"
        if is_plan
        else "每行写一个词（全称、简称、英文名都放进去），可一次粘贴多行。",
        bg=BG_PAGE,
        fg=INK2,
        font=fonts["small"],
    ).pack(fill="x", anchor="w", pady=(2, 0))
    btns = tk.Frame(add_cell, bg=BG_PAGE)
    btns.pack(fill="x", pady=3)

    def _on_add_words() -> None:
        raw = add_box.get("1.0", "end-1c")
        mark_add_synced(raw)
        app.add_word_lines(raw)

    ttk.Button(
        btns,
        text="添加",
        style="Primary.TButton",
        command=_on_add_words,
    ).pack(side="left")
    ttk.Button(btns, text="从文本文件导入…", command=app.import_word_file).pack(side="left", padx=8)

    msg = form.get("message")
    if msg:
        tone, text = msg
        color = {"ok": OK, "warn": WARN, "n": INK2, "err": BAD}[tone]
        icon = {"ok": "✓ ", "warn": "⚠ ", "n": "ⓘ ", "err": "✕ "}[tone]
        fit_label(
            left,
            icon + text,
            bg=BG_PAGE,
            fg=color,
            font=fonts["small"],
        ).pack(fill="x", anchor="w", pady=(2, 2))

    # Left bottom: Test box with orig / after preview toggle (live in-place!)
    thead = tk.Frame(left, bg=BG_PAGE)
    thead.pack(fill="x", pady=(6, 2))
    tk.Label(thead, text="试一段真实文字", bg=BG_PAGE, fg=INK, font=fonts["bold"]).pack(side="left")
    pmode_var = _keep_var(
        view,
        tk.StringVar(
            value=form.get("preview_mode") if form.get("preview_mode") in ("orig", "after") else "orig"
        ),
    )
    ptoggle = tk.Frame(thead, bg=BG_PAGE)
    ptoggle.pack(side="right")
    ttk.Radiobutton(
        ptoggle,
        text="原文高亮",
        value="orig",
        variable=pmode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left", padx=(0, 8))
    ttk.Radiobutton(
        ptoggle,
        text="替换后效果",
        value="after",
        variable=pmode_var,
        style="Mode.TRadiobutton",
    ).pack(side="left")

    preview_slot = tk.Frame(left, bg=BG_PAGE)
    preview_slot.pack(fill="both", expand=True, pady=(0, 2))

    test_widget = tk.Text(preview_slot, width=20, height=3, font=fonts["ui"], undo=True, **_EDIT_TEXT_STYLE)
    test_widget.insert("1.0", form.get("test", ""))
    test_widget.tag_configure("hit", background=HL, foreground=INK, underline=True)

    after_widget = tk.Text(
        preview_slot,
        width=20,
        height=3,
        font=fonts["ui"],
        **_AFTER_TEXT_STYLE,
    )
    after_widget.tag_configure("repl", background=OK_BG, foreground=OK)

    hit_status = fit_label(left, "", bg=BG_PAGE, fg=INK2, font=fonts["small"])
    hit_status.pack(fill="x", anchor="w")

    # Right pane: Wordlist table + search box (UX-11)
    sel = set(form.get("sel") or [])
    rh = tk.Frame(right, bg=BG_INSET)
    rh.pack(fill="x")
    del_btn = ttk.Button(
        rh,
        text=f"删除所选（{len(sel)}）" if sel else "删除所选",
        command=app.delete_selected_words,
        state=("normal" if sel else "disabled"),
    )
    del_btn.pack(side="right", padx=8, pady=4)
    count_lbl = tk.Label(rh, text=f"词表 共 {len(words)} 个词", bg=BG_INSET, fg=INK2, font=fonts["small"])
    count_lbl.pack(side="left", padx=10, pady=5)
    if words:
        search_bar = tk.Frame(right, bg=BG_INSET)
        search_bar.pack(fill="x", padx=8, pady=(0, 6))
        tk.Label(search_bar, text="搜词…", bg=BG_INSET, fg=INK2, font=fonts["small"]).pack(
            side="left", padx=(2, 6)
        )
        word_query_var = _keep_var(view, tk.StringVar(value=form.get("_word_query", "")))
        word_search_entry = ttk.Entry(search_bar, textvariable=word_query_var)
        word_search_entry.pack(side="left", fill="x", expand=True)
        view._words_search_var = word_query_var
        view._words_search_entry = word_search_entry
        tk.Frame(right, bg=LINE, height=1).pack(fill="x")

        tree_wrap = tk.Frame(right, bg=BG_SURFACE)
        tree_wrap.pack(fill="both", expand=True)
        empty_search = tk.Frame(right, bg=BG_SURFACE)
        empty_search_in = tk.Frame(empty_search, bg=BG_SURFACE)
        empty_search_in.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(
            empty_search_in,
            text="没有包含该文字的词",
            bg=BG_SURFACE,
            fg=INK,
            font=fonts["bold"],
        ).pack(pady=(0, 8))
        ttk.Button(
            empty_search_in,
            text="清空搜索",
            command=lambda: word_query_var.set(""),
        ).pack()

        tree = ttk.Treeview(tree_wrap, columns=("ck", "w"), show="headings", selectmode="extended")
        view._words_tree = tree
        if hasattr(view, "_tree_context"):
            view._tree_context["words"] = id(form)
        tree.heading("ck", text="选")
        tree.heading("w", text="词")
        tree.column("ck", width=36, stretch=False, anchor="center")
        tree.column("w", width=200, stretch=True)
        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        def populate_words_tree(*_args) -> None:
            if not tree.winfo_exists():
                return
            raw_q = word_query_var.get()
            form["_word_query"] = raw_q
            q = raw_q.strip().casefold()
            current_sel = set(form.get("sel") or [])
            matched = [(i, word) for i, word in enumerate(words) if not q or q in word.casefold()]
            tree.delete(*tree.get_children())
            if not matched:
                if tree_wrap.winfo_manager():
                    tree_wrap.pack_forget()
                if not empty_search.winfo_manager():
                    empty_search.pack(fill="both", expand=True)
            else:
                if empty_search.winfo_manager():
                    empty_search.pack_forget()
                if not tree_wrap.winfo_manager():
                    tree_wrap.pack(fill="both", expand=True)
                for i, word in matched:
                    tree.insert("", "end", iid=str(i), values=("☑" if i in current_sel else "☐", word))
            if q:
                count_lbl.configure(text=f"词表 匹配 {len(matched)} / {len(words)} 个词")
            else:
                count_lbl.configure(text=f"词表 共 {len(words)} 个词")

        word_query_var.trace_add("write", populate_words_tree)
        populate_words_tree()
        if hasattr(view, "_restore_scroll"):
            view._restore_scroll("words", tree, context_id=id(form))

        def toggle_sel(event):
            row_id = tree.identify_row(event.y)
            if not row_id:
                return
            i = int(row_id)
            current = set(form.get("sel") or [])
            if i in current:
                current.remove(i)
            else:
                current.add(i)
            form["sel"] = sorted(current)
            tree.set(row_id, "ck", "☑" if i in current else "☐")
            n_sel = len(current)
            del_btn.configure(
                text=f"删除所选（{n_sel}）" if n_sel else "删除所选",
                state=("normal" if n_sel else "disabled"),
            )

        tree.bind("<Button-1>", toggle_sel)
    else:
        view._words_tree = None
        view._words_search_var = None
        view._words_search_entry = None
        wrap = tk.Frame(right, bg=BG_SURFACE)
        wrap.pack(fill="both", expand=True)
        inner_empty = tk.Frame(wrap, bg=BG_SURFACE)
        inner_empty.pack(expand=True, fill="x", padx=16)
        tk.Label(inner_empty, text="＋", bg=BG_SURFACE, fg=MUTED, font=fonts["title"]).pack()
        empty_title = MSG_PLAN_EMPTY if is_plan else "词表还是空的"
        empty_next = (
            "清单为空时不会命中。在左边每行写一个方案号点「添加」，或点「从文本文件导入…」。"
            if is_plan
            else "在左边的框里每行写一个词，点「添加」。也可以点「从文本文件导入…」，文件里每行一个词。"
        )
        tk.Label(inner_empty, text=empty_title, bg=BG_SURFACE, fg=INK, font=fonts["title"]).pack(pady=4)
        fit_label(
            inner_empty,
            empty_next,
            bg=BG_SURFACE,
            fg=INK2,
            font=fonts["small"],
            justify="center",
        ).pack(fill="x")

    cache = {
        "match_key": None,
        "hits": [],
        "after_key": None,
    }
    syncing = {"busy": False}
    pending_sources: set[str] = set()

    def _sync_word_field(source: str) -> None:
        if source == "name":
            if is_preset:
                form["name"] = existing_rule.name
                return
            typed_name = name_var.get()
            form["name"] = typed_name
            if not form.get("_user_edited_repl"):
                prev = syncing["busy"]
                syncing["busy"] = True
                try:
                    repl_var.set(redaction_label(typed_name.strip() or "规则名"))
                finally:
                    syncing["busy"] = prev
        elif source == "repl":
            form["_user_edited_repl"] = True
            form["replacement"] = repl_var.get()
        elif source == "test":
            if test_widget.winfo_exists():
                form["test"] = test_widget.get("1.0", "end-1c")
        elif source == "cs":
            form["case_sensitive"] = bool(cs_var.get())
        elif source == "pmode":
            form["preview_mode"] = pmode_var.get()

    def update_live(*_args, source: str = "") -> None:
        if syncing["busy"] or not test_widget.winfo_exists():
            return
        syncing["busy"] = True
        try:
            sources = set(pending_sources)
            pending_sources.clear()
            if source:
                sources.add(source)

            typed_name = existing_rule.name if is_preset else name_var.get()
            form["name"] = typed_name
            trimmed = typed_name.strip()
            if "repl" in sources:
                form["_user_edited_repl"] = True
                form["replacement"] = repl_var.get()
            elif "name" in sources and not form.get("_user_edited_repl"):
                repl_var.set(redaction_label(trimmed or "规则名"))
            form["test"] = test_widget.get("1.0", "end-1c")
            form["preview_mode"] = pmode_var.get()

            live_cap = rule_capability(
                Rule(name=trimmed, kind=KIND_WORDLIST, terms=words, case_sensitive=bool(cs_var.get()))
            )
            locked_now = not live_cap.can_edit_case_sensitive or trimmed == PROTOCOL_LIST_NAME
            if locked_now:
                if cs_var.get():
                    cs_var.set(False)
                form["case_sensitive"] = False
                cs_chk.configure(state="disabled")
                if live_cap.case_lock_reason:
                    _set_fit_label(cs_lock_lbl, text=f"🔒 {live_cap.case_lock_reason}")
                    if not cs_lock_lbl.winfo_manager():
                        cs_lock_lbl.pack(fill="x", anchor="w", pady=(2, 0))
            else:
                form["case_sensitive"] = bool(cs_var.get())
                cs_chk.configure(state="normal")
                if cs_lock_lbl.winfo_manager():
                    cs_lock_lbl.pack_forget()

            raw_test = form["test"]
            match_key = (raw_test, bool(form["case_sensitive"]))
            if cache["match_key"] != match_key:
                raw_hits = find_word_hits(words, raw_test, case_sensitive=bool(form["case_sensitive"]))
                cache["hits"] = [TestHit(start=s, end=e, text=t) for s, e, t in raw_hits]
                cache["match_key"] = match_key
                paint_hits(test_widget, cache["hits"])
                cache["after_key"] = None
            hits = cache["hits"]

            effective_repl = (form.get("replacement") or repl_var.get() or "").strip() or redaction_label(
                trimmed or "规则名"
            )
            if pmode_var.get() == "after":
                after_key = (raw_test, effective_repl, id(hits), len(hits))
                if cache["after_key"] != after_key:
                    _render_after_preview(after_widget, raw_test, hits, effective_repl)
                    cache["after_key"] = after_key
                if test_widget.winfo_manager():
                    test_widget.pack_forget()
                if not after_widget.winfo_manager():
                    after_widget.pack(fill="both", expand=True)
            else:
                if after_widget.winfo_manager():
                    after_widget.pack_forget()
                if not test_widget.winfo_manager():
                    test_widget.pack(fill="both", expand=True)

            if raw_test:
                if hits:
                    suffix = "（当前为替换后预览，切回「原文高亮」可继续编辑）" if pmode_var.get() == "after" else ""
                    _set_fit_label(hit_status, text=f"✓ 命中 {len(hits)} 处。{suffix}", fg=OK)
                else:
                    _set_fit_label(
                        hit_status,
                        text="⚠ 这段文字里没有命中。请检查词表里有没有这个词，或换一段文字再试。",
                        fg=WARN,
                    )
            else:
                _set_fit_label(hit_status, text="", fg=INK2)

            plan_now = trimmed == PROTOCOL_LIST_NAME or form.get("kind") == "plan"
            editing_name = existing_rule.name if existing_rule is not None else None
            dup = bool(trimmed) and any(
                existing_name == trimmed and existing_name != editing_name
                for existing_name in app.ruleset.names()
            )
            if dup:
                why = f"已经有一条叫「{trimmed}」的规则了。请换个名字。"
            elif not trimmed:
                why = "还不能确定：请先写词表名。"
            elif not words:
                why = f"还不能确定：{MSG_PLAN_EMPTY}。" if plan_now else "还不能确定：词表还是空的，先加几个词。"
            else:
                why = "点「确定」后这条规则才会改好，并自动保存。没点之前，现有规则不变。"
            _set_fit_label(why_lbl, text=why)
            save_btn.configure(state=("disabled" if (not trimmed or not words or dup) else "normal"))
        finally:
            syncing["busy"] = False

    def schedule_live(source: str) -> None:
        if syncing["busy"]:
            return
        _sync_word_field(source)
        pending_sources.add(source)
        _schedule_editor_eval(view, update_live)

    def run_sync(source: str) -> None:
        if syncing["busy"]:
            return
        _cancel_editor_eval(view)
        _sync_word_field(source)
        update_live(source=source)

    name_var.trace_add("write", lambda *_: schedule_live("name"))
    cs_var.trace_add("write", lambda *_: run_sync("cs"))
    repl_var.trace_add("write", lambda *_: schedule_live("repl"))
    pmode_var.trace_add("write", lambda *_: run_sync("pmode"))
    _bind_text_sync(view, test_widget, lambda: schedule_live("test"), initial=form.get("test", ""))
    update_live()
    try:
        (name_focus or add_box).focus_set()
    except tk.TclError:
        pass
