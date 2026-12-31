"""End-to-end UX, capability safety, focus stability, jargon, and geometry locks for Rules UX."""

from __future__ import annotations

import os
import re
import sys

import pytest

from doc_redactor.gui.rules_view import place_more_menu, rects_overlap
from doc_redactor.idcard import checksum_char
from doc_redactor.pattern_guess import (
    MODE_ADVANCED,
    MODE_EXAMPLES,
    MODE_PLACEHOLDER,
    MODE_TEMPLATE,
    evaluate_rule_form,
    strip_pattern_wrapper,
)
from doc_redactor.ruleset import (
    ID18_NAME,
    KIND_DETECTOR,
    KIND_PATTERN,
    KIND_WORDLIST,
    NON_DELETABLE_RULE_NAMES,
    PHOTO_NAME,
    PROTOCOL_LIST_NAME,
    QR_NAME,
    SAMPLE_WORDLIST_DEFAULTS,
    Rule,
    birth_date_rule,
    common_library,
    library_item_to_rule,
)

JARGON_RE = re.compile(r"正则|\bregex\b|\bpattern\b", re.IGNORECASE)

AUDIT_STATES = (
    "rules-list",
    "rule-builtin-id",
    "rule-builtin-dob",
    "rule-detector-qr",
    "rule-guess",
    "rule-placeholder",
    "rule-tpl",
    "words-sample",
    "plan-empty",
    "rules-lib",
    "main-rules-readiness",
    "res-pdf",
)

JARGON_STATES = AUDIT_STATES + (
    "main-empty",
    "main-files",
    "main-rules",
    "main-running",
    "main-cancelled",
    "rule-new",
    "rule-guessing",
    "rule-unsure",
    "rule-nohit",
    "rule-toomany",
    "rule-invalid",
    "rule-dup",
    "rule-adv",
    "rule-letters",
    "words-list",
    "words-added",
    "plan-list",
    "rules-import",
    "rules-import-fail",
    "rules-deleted",
    "res-written",
)


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _settle(app) -> None:
    app.root.update_idletasks()
    app.root.update()


def _in_canvas(widget) -> bool:
    parent = widget.master
    while parent is not None:
        if parent.winfo_class() == "Canvas":
            return True
        parent = parent.master
    return False


def _ensure_rule(app, name: str) -> int:
    idx = app.ruleset.find_index(name)
    if idx is not None:
        return idx
    if name == "出生日期":
        app.ruleset.rules.append(birth_date_rule())
        return len(app.ruleset.rules) - 1
    for item in common_library():
        if item.name == name:
            app.ruleset.rules.append(library_item_to_rule(item, enabled=True))
            return len(app.ruleset.rules) - 1
    raise AssertionError(f"rule not found: {name}")


@pytest.fixture(scope="module")
def gui():
    pytest.importorskip("tkinter")
    if sys.platform == "win32" and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        pytest.skip("window geometry tests run under xvfb (set DOC_REDACTOR_GUI_TESTS=1 to force)")
    from doc_redactor.gui.app import App, create_root

    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    root.maxsize(1600, 1000)
    root.geometry("1440x900+0+0")
    app = App(root, dnd, shoot=True)
    _settle(app)
    root.deiconify()
    _settle(app)
    yield app
    try:
        root.destroy()
    except Exception:
        pass


@pytest.mark.parametrize("name", [ID18_NAME, "出生日期", "邮箱", "手机号（中国大陆）"])
def test_builtin_locked_save_preserves_matching_logic_and_flags(gui, name):
    app = gui
    app.apply_shoot_state("rules-list")
    idx = _ensure_rule(app, name)
    orig = app.ruleset.rules[idx]
    orig_pattern = orig.pattern
    orig_flags = orig.extra_flags
    orig_cs = orig.case_sensitive
    orig_kind = orig.kind
    orig_enabled = orig.enabled

    app.edit_rule(idx)
    _settle(app)
    assert app.rules_page == "builtin"

    new_repl = f"[CUSTOM-{name}]"
    app.builtin_form["replacement"] = new_repl
    app.save_builtin_rule()
    _settle(app)

    saved = app.ruleset.rules[idx]
    assert saved.kind == orig_kind
    assert saved.pattern == orig_pattern
    assert saved.extra_flags == orig_flags
    assert saved.case_sensitive == orig_cs
    assert saved.enabled == orig_enabled
    assert saved.replacement == new_repl

    # Attempting to overwrite a locked built-in rule via save_rule must be ignored.
    app.rule_form["index"] = idx
    app.rule_form["name"] = name
    app.rule_form["input_mode"] = MODE_ADVANCED
    app.rule_form["advanced"] = "SHOULD-NOT-OVERWRITE"
    app.save_rule()
    after_guard = app.ruleset.rules[idx]
    assert after_guard.pattern == orig_pattern
    assert after_guard.extra_flags == orig_flags


@pytest.mark.parametrize("name", [QR_NAME, PHOTO_NAME])
def test_detector_routes_to_readonly_page_and_never_saves_as_text(gui, name):
    app = gui
    app.apply_shoot_state("rules-list")
    idx = _ensure_rule(app, name)
    orig_enabled = app.ruleset.rules[idx].enabled

    app.edit_rule(idx)
    _settle(app)
    assert app.rules_page == "detector"

    app.toggle_detector_in_form(not orig_enabled)
    _settle(app)
    assert app.ruleset.rules[idx].enabled is (not orig_enabled)
    assert app.ruleset.rules[idx].kind == KIND_DETECTOR

    # Guard against accidentally calling save_rule on a detector.
    app.rule_form["index"] = idx
    app.rule_form["name"] = name
    app.rule_form["input_mode"] = MODE_ADVANCED
    app.rule_form["advanced"] = "ABC"
    app.save_rule()
    assert app.ruleset.rules[idx].kind == KIND_DETECTOR


def test_birth_date_cannot_be_deleted_and_hides_delete_action(gui):
    assert "出生日期" in NON_DELETABLE_RULE_NAMES
    app = gui
    app.apply_shoot_state("rules-list")
    _settle(app)
    dob_idx = _ensure_rule(app, "出生日期")
    app.show_rules_page("list")
    _settle(app)

    before_count = len(app.ruleset.rules)
    app.delete_rule(dob_idx)
    _settle(app)
    assert len(app.ruleset.rules) == before_count
    assert app.ruleset.find_index("出生日期") is not None

    tree = app.rules_view._rules_tree
    assert tree is not None
    values = tree.item(str(dob_idx), "values")
    assert "删除" not in str(values[-1])
    assert "改替换词" in str(values[-1])


def test_protocol_list_case_sensitive_is_locked_with_reason(gui):
    import tkinter as tk
    from tkinter import ttk

    app = gui
    app.apply_shoot_state("rules-list")
    plan_idx = _ensure_rule(app, PROTOCOL_LIST_NAME)
    app.edit_rule(plan_idx)
    _settle(app)
    assert app.rules_page == "words"

    chk = next(
        w
        for w in _walk(app.rules_view.frame)
        if isinstance(w, ttk.Checkbutton) and "区分大小写" in str(w.cget("text"))
    )
    assert chk.instate(["disabled"]) or str(chk.cget("state")) == "disabled"
    copy = " ".join(
        str(w.cget("text"))
        for w in _walk(app.rules_view.frame)
        if isinstance(w, (tk.Label, tk.Message))
    )
    assert "不区分大小写" in copy

    # save_words must enforce case_sensitive=False even if form state was mutated.
    app.word_form["words"] = ["ABC0001"]
    app.word_form["case_sensitive"] = True
    app.save_words()
    saved = app.ruleset.rules[plan_idx]
    assert saved.case_sensitive is False


def test_single_rule_reset_preserves_other_rules_and_supports_undo(gui):
    app = gui
    app.apply_shoot_state("rules-list")
    custom = Rule(name="自定义合同号", kind=KIND_PATTERN, examples=["HT-0001"], pattern=r"HT-\d{4}", enabled=True)
    app.ruleset.add(custom)
    sponsor_idx = _ensure_rule(app, "申办方")
    app.ruleset.rules[sponsor_idx].terms = ["星辰海医药"]
    id_idx = _ensure_rule(app, ID18_NAME)
    app.ruleset.rules[id_idx].replacement = "[ID-MODIFIED]"
    orig_id_pattern = app.ruleset.rules[id_idx].pattern

    assert app.ruleset.is_rule_modified(id_idx, desktop=True)
    app.show_rules_page("list")
    _settle(app)
    tree = app.rules_view._rules_tree
    assert "已改" in str(tree.item(str(id_idx), "values")[1])

    app.reset_single_rule(id_idx)
    _settle(app)
    assert app.ruleset.rules[id_idx].replacement == "[ID NUMBER]"
    assert app.ruleset.rules[id_idx].pattern == orig_id_pattern
    assert app.ruleset.find_index("自定义合同号") is not None
    assert app.ruleset.rules[sponsor_idx].terms == ["星辰海医药"]
    assert app.ruleset.undo_label() is not None

    app.undo_rules()
    _settle(app)
    assert app.ruleset.rules[id_idx].replacement == "[ID-MODIFIED]"


def test_custom_rule_editor_mode_switch_isolates_inputs(gui):
    # Direct evaluation isolation: inactive fields must never shadow active mode.
    ev_ex = evaluate_rule_form(
        name="合同号",
        examples_text="HT-0001\nHT-0002",
        placeholder="SHOULD-BE-IGNORED-####",
        test_text="HT-0003 SHOULD-BE-IGNORED-1234",
        existing_names=[],
        overwrite=False,
        case_sensitive=False,
        template="字母+数字",
        advanced="BAD(((",
        input_mode=MODE_EXAMPLES,
    )
    assert ev_ex.can_save
    assert [h.text for h in ev_ex.hits] == ["HT-0003"]

    ev_ph = evaluate_rule_form(
        name="合同号",
        examples_text="IGNORED-0001",
        placeholder="PROJ-####",
        test_text="PROJ-1234 IGNORED-0001",
        existing_names=[],
        overwrite=False,
        case_sensitive=False,
        input_mode=MODE_PLACEHOLDER,
    )
    assert ev_ph.can_save
    assert [h.text for h in ev_ph.hits] == ["PROJ-1234"]

    ev_tpl = evaluate_rule_form(
        name="合同号",
        examples_text="IGNORED-0001",
        placeholder="BAD-###",
        test_text="ABC-1234-567",
        existing_names=[],
        overwrite=False,
        case_sensitive=False,
        template=None,
        template_letters=3,
        template_sep="-",
        template_digits=4,
        template_digits2=3,
        input_mode=MODE_TEMPLATE,
    )
    assert ev_tpl.can_save
    assert [h.text for h in ev_tpl.hits] == ["ABC-1234-567"]

    # Round-trip editing an existing custom advanced rule never double-wraps outer wrapper.
    wrapped = "(?<![A-Za-z0-9])(?:ZX-\\d{4})(?![A-Za-z0-9])"
    assert strip_pattern_wrapper(wrapped) == r"ZX-\d{4}"
    app = gui
    app.apply_shoot_state("rules-list")
    app.ruleset.add(Rule(name="内部号", kind=KIND_PATTERN, pattern=wrapped, enabled=True))
    idx = app.ruleset.find_index("内部号")
    assert idx is not None
    app.edit_rule(idx)
    _settle(app)
    assert app.rule_form["input_mode"] == MODE_ADVANCED
    assert app.rule_form["advanced"] == r"ZX-\d{4}"
    app.save_rule()
    assert app.ruleset.rules[idx].pattern == wrapped

    # Saving under MODE_EXAMPLES clears stale placeholder so there is zero hidden shadowing.
    app.apply_shoot_state("rule-guess")
    app.rule_form["placeholder"] = "STALE-####"
    app.rule_form["input_mode"] = MODE_EXAMPLES
    app.save_rule()
    new_idx = app.ruleset.find_index("访视项目号")
    assert new_idx is not None
    assert app.ruleset.rules[new_idx].placeholder == ""


@pytest.mark.parametrize("state", ["rule-guess", "rule-builtin-id", "words-sample"])
def test_typing_preserves_entry_and_text_widgets_and_focus(gui, state):
    import tkinter as tk
    from tkinter import ttk

    app = gui
    app.apply_shoot_state(state)
    _settle(app)

    entries = [w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Entry)]
    texts = [w for w in _walk(app.rules_view.frame) if isinstance(w, tk.Text)]
    assert entries and texts
    entry = entries[0]
    text = texts[0]

    entry.focus_set()
    _settle(app)
    var_name = str(entry.cget("textvariable"))
    old_val = app.root.getvar(var_name)
    app.root.setvar(var_name, old_val + "X")
    _settle(app)
    assert entry.winfo_exists()
    assert text.winfo_exists()
    assert app.root.focus_get() is entry

    text.focus_set()
    _settle(app)
    text.insert("end", "Z")
    text.event_generate("<KeyRelease>")
    _settle(app)
    assert entry.winfo_exists()
    assert text.winfo_exists()
    assert app.root.focus_get() is text


def test_step2_readiness_banner_jumps_and_returns_on_save_and_cancel(gui):
    from tkinter import ttk

    app = gui
    app.apply_shoot_state("main-rules-readiness")
    _settle(app)

    # Readiness warnings never block scanning.
    start_btn = next(
        w for w in _walk(app.main_view.rule_page) if isinstance(w, ttk.Button) and w.cget("text") == "开始扫描"
    )
    assert start_btn.instate(["!disabled"])

    banner_btn = next(
        w for w in _walk(app.main_view.rule_page) if isinstance(w, ttk.Button) and w.cget("text") == "去填词"
    )
    banner_btn.invoke()
    _settle(app)
    assert app.screen == "rules"
    assert app.rules_page == "words"
    assert app.rules_return_to_main is True

    app.cancel_rule_edit()
    _settle(app)
    assert app.screen == "main"
    assert app.main_step == 1
    assert app.rules_return_to_main is False

    # Jump again, add a real term, save -> returns to Step 2 with updated state.
    banner_btn = next(
        w for w in _walk(app.main_view.rule_page) if isinstance(w, ttk.Button) and w.cget("text") == "去填词"
    )
    banner_btn.invoke()
    _settle(app)
    app.add_word_lines("ABC0001")
    _settle(app)
    app.save_words()
    _settle(app)
    assert app.screen == "main"
    assert app.main_step == 1
    assert app.rules_return_to_main is False


def test_clear_sample_words_supports_undo(gui):
    app = gui
    app.apply_shoot_state("words-sample")
    _settle(app)
    assert app.word_form["words"] == list(SAMPLE_WORDLIST_DEFAULTS["申办方"])
    app.clear_sample_words()
    _settle(app)
    assert app.word_form["words"] == []
    assert app.word_form["snap"] == list(SAMPLE_WORDLIST_DEFAULTS["申办方"])
    app.undo_words()
    _settle(app)
    assert app.word_form["words"] == list(SAMPLE_WORDLIST_DEFAULTS["申办方"])


def test_builtin_preview_matches_id18_checksum_and_dob(gui):
    import tkinter as tk
    from tkinter import ttk

    app = gui
    app.apply_shoot_state("rule-builtin-id")
    _settle(app)
    body17 = "11010119900101001"
    valid_id = body17 + checksum_char(body17)
    bad_id = body17 + ("0" if checksum_char(body17) != "0" else "1")

    text_w = next(w for w in _walk(app.rules_view.frame) if isinstance(w, tk.Text) and w.winfo_ismapped())
    ranges = text_w.tag_ranges("hit")
    hits = [text_w.get(ranges[i], ranges[i + 1]) for i in range(0, len(ranges), 2)]
    assert hits == [valid_id]
    assert bad_id not in hits

    after_radio = next(
        w
        for w in _walk(app.rules_view.frame)
        if isinstance(w, ttk.Radiobutton) and str(w.cget("text")) == "替换后效果"
    )
    after_radio.invoke()
    _settle(app)
    after_w = next(w for w in _walk(app.rules_view.frame) if isinstance(w, tk.Text) and w.winfo_ismapped())
    after_body = after_w.get("1.0", "end-1c")
    assert valid_id not in after_body
    assert bad_id in after_body
    assert "[ID NUMBER]" in after_body

    app.apply_shoot_state("rule-builtin-dob")
    _settle(app)
    text_w = next(w for w in _walk(app.rules_view.frame) if isinstance(w, tk.Text) and w.winfo_ismapped())
    ranges = text_w.tag_ranges("hit")
    dob_hits = [text_w.get(ranges[i], ranges[i + 1]) for i in range(0, len(ranges), 2)]
    assert dob_hits == ["1990.05.12"]


@pytest.mark.parametrize("size", [(1440, 900), (960, 640)])
def test_geometry_locks_across_audit_states(gui, size):
    import tkinter as tk
    from tkinter import ttk

    app = gui
    root = app.root
    old_min = root.minsize()
    w_t, h_t = size
    issues = []
    try:
        root.minsize(w_t, h_t)
        root.geometry(f"{w_t}x{h_t}+0+0")
        _settle(app)
        assert (root.winfo_width(), root.winfo_height()) == size

        for state in AUDIT_STATES:
            app.apply_shoot_state(state)
            _settle(app)
            rw, rh = root.winfo_width(), root.winfo_height()
            ox, oy = root.winfo_rootx(), root.winfo_rooty()

            if app.screen == "main":
                active_root = app.main_view.rule_page if app.main_step else app.main_view.file_page
            elif app.screen == "result":
                active_root = app.result_view.frame
            else:
                active_root = app.rules_view.frame

            btns = []
            for w in _walk(active_root):
                if not w.winfo_ismapped() or _in_canvas(w):
                    continue
                if isinstance(w, ttk.Button):
                    bx, by, bw, bh = w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()
                    btns.append((w.cget("text"), (bx, by, bx + bw, by + bh)))
                    if bw < w.winfo_reqwidth() - 1 or bh < w.winfo_reqheight() - 1:
                        issues.append((state, "BTN_CLIP", w.cget("text"), (bw, w.winfo_reqwidth()), (bh, w.winfo_reqheight())))
                    if bx < ox or by < oy or bx + bw > ox + rw + 1 or by + bh > oy + rh + 1:
                        issues.append((state, "BTN_OUT", w.cget("text"), (bx - ox, by - oy, bw, bh)))
                elif isinstance(w, tk.Label) and w.cget("text"):
                    lx, ly, lw, lh = w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()
                    if lx + lw > ox + rw + 2:
                        issues.append((state, "LBL_R_OUT", str(w.cget("text"))[:35], lx + lw - (ox + rw)))
                    if ly + lh > oy + rh + 2:
                        issues.append((state, "LBL_B_OUT", str(w.cget("text"))[:35], ly + lh - (oy + rh)))
                    if w.cget("wraplength") in (0, "0") and lw < w.winfo_reqwidth() - 2:
                        issues.append((state, "LBL_CLIP", str(w.cget("text"))[:35], (lw, w.winfo_reqwidth())))

            for i in range(len(btns)):
                for j in range(i + 1, len(btns)):
                    if rects_overlap(btns[i][1], btns[j][1]):
                        issues.append((state, "BTN_OVERLAP", btns[i][0], btns[j][0]))

            if state in ("rules-list", "rules-lib"):
                tree = next(w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Treeview))
                total_col = sum(int(tree.column(c, "width")) for c in tree.cget("columns"))
                tw = tree.winfo_width()
                if total_col > tw + 4:
                    issues.append((state, "TREE_COLS", total_col, tw))

            if state == "rules-list":
                rv = app.rules_view
                base_top = rv._rules_tree.winfo_rooty()
                rv.post_more_menu()
                _settle(app)
                open_top = rv._rules_tree.winfo_rooty()
                if open_top != base_top:
                    issues.append((state, "MENU_JUMP_OPEN", base_top, open_top))
                menu = rv._more_menu
                mw, mh = menu.winfo_width(), menu.winfo_height()
                x, y = menu.winfo_rootx(), menu.winfo_rooty()
                box = (x, y, x + mw, y + mh)
                for h in rv.heading_rects():
                    if rects_overlap(box, h):
                        issues.append((state, "MENU_OVERLAP_HEADING", box, h))
                for r in rv.first_row_rects():
                    if rects_overlap(box, r):
                        issues.append((state, "MENU_OVERLAP_FIRST_ROW", box, r))
                for a in rv.action_rects():
                    if rects_overlap(box, a):
                        issues.append((state, "MENU_OVERLAP_ACTION", box, a))
                menu.unpost()
                _settle(app)
                close_top = rv._rules_tree.winfo_rooty()
                if close_top != base_top:
                    issues.append((state, "MENU_JUMP_CLOSE", base_top, close_top))
    finally:
        root.minsize(*old_min)
        root.geometry("1440x900+0+0")
        _settle(app)

    assert not issues, issues


def test_zero_jargon_in_rendered_ui_across_states(gui):
    from tkinter import ttk

    app = gui
    hits = []
    for state in JARGON_STATES:
        app.apply_shoot_state(state)
        _settle(app)
        for widget in _walk(app.root):
            text = ""
            try:
                text = str(widget.cget("text"))
            except Exception:
                pass
            text = getattr(widget, "logical_text", text)
            if text and JARGON_RE.search(text):
                hits.append((state, widget.winfo_class(), text))
            if isinstance(widget, ttk.Treeview):
                for col in widget.cget("columns"):
                    heading = str(widget.heading(col, "text"))
                    if JARGON_RE.search(heading):
                        hits.append((state, "TreeHeading", heading))
                for iid in widget.get_children():
                    for value in widget.item(iid, "values"):
                        sv = str(value)
                        if JARGON_RE.search(sv):
                            hits.append((state, "TreeCell", sv))
    assert not hits, hits


@pytest.mark.parametrize(
    "state",
    [
        "rule-builtin-id",
        "rule-builtin-dob",
        "rule-guess",
        "rule-placeholder",
        "rule-tpl",
        "words-sample",
        "plan-empty",
    ],
)
def test_rule_editor_text_widgets_explicit_light_colors(gui, state):
    import tkinter as tk

    from doc_redactor.gui.theme import BG_INSET, BG_SURFACE, HL, INK

    app = gui
    app.apply_shoot_state(state)
    _settle(app)
    texts = [w for w in _walk(app.rules_view.frame) if isinstance(w, tk.Text)]
    assert texts
    for widget in texts:
        bg = str(widget.cget("bg")).lower()
        fg = str(widget.cget("fg")).lower()
        assert bg in {BG_SURFACE.lower(), BG_INSET.lower()}, (state, bg)
        assert fg == INK.lower(), (state, fg)
        if str(widget.cget("state")) == "normal":
            assert str(widget.cget("insertbackground")).lower() == INK.lower(), state
        if "hit" in widget.tag_names():
            assert str(widget.tag_cget("hit", "background")).lower() == HL.lower(), state
            assert str(widget.tag_cget("hit", "foreground")).lower() == INK.lower(), state


@pytest.mark.parametrize(
    ("state", "expected_label"),
    [
        ("rule-guess", "贴几个例子"),
        ("rule-placeholder", "照样写格式"),
        ("rule-tpl", "选模板"),
    ],
)
def test_mode_radios_survive_gc_without_alternate_state(gui, state, expected_label):
    import gc
    from tkinter import ttk

    app = gui
    app.apply_shoot_state(state)
    gc.collect()
    _settle(app)

    radios = [w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Radiobutton)]
    checks = [w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Checkbutton)]
    assert radios
    for widget in radios + checks:
        assert "alternate" not in widget.state(), (state, widget.cget("text"), widget.state())

    mode_radios = [w for w in radios if str(w.cget("text")) in {"贴几个例子", "照样写格式", "选模板"}]
    selected = [str(w.cget("text")) for w in mode_radios if w.instate(["selected"])]
    assert selected == [expected_label], (state, selected)
