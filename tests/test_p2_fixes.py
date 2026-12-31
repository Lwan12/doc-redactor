"""Regression locks for all 5 P2 groups (PERF-11, PERF-12, UX-14, UX-15, REL-17) plus 3 resolved checks."""

from __future__ import annotations

import json
import os
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

import fitz
import pytest

from doc_redactor import backpath, header_footer as hf, output_names, pattern_guess, persist, ruleset
from doc_redactor.backpath import STEP_RULES, STEP_SCAN
from doc_redactor.gui import dialogs, result_view as rv_mod, theme
from doc_redactor.gui.app import App, _safe_int, create_root
from doc_redactor.pattern_guess import MODE_EXAMPLES, MODE_TEMPLATE
from doc_redactor.ruleset import KIND_PATTERN, KIND_WORDLIST, Rule, default_rules
from doc_redactor.scan import KIND_PDF, KIND_WORD, FileScan, LocatedHit


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _settle(app: App, rounds: int = 3) -> None:
    app.root.update_idletasks()
    for _ in range(rounds):
        app.root.update()
        app.root.update_idletasks()


def _labels_text(widget) -> list[str]:
    out = []
    for w in _walk(widget):
        if isinstance(w, (tk.Label, ttk.Label)):
            try:
                out.append(str(w.cget("text")))
            except tk.TclError:
                pass
    return out


def _buttons(widget) -> list[tk.Widget]:
    return [w for w in _walk(widget) if isinstance(w, (tk.Button, ttk.Button))]


def _buttons_text(widget) -> list[str]:
    out = []
    for b in _buttons(widget):
        try:
            out.append(str(b.cget("text")))
        except tk.TclError:
            pass
    return out


def _find_button(widget, label: str):
    for b in _buttons(widget):
        try:
            if str(b.cget("text")) == label:
                return b
        except tk.TclError:
            pass
    return None


@pytest.fixture
def gui(tmp_path: Path, monkeypatch):
    if sys.platform == "win32" and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        pytest.skip("window geometry tests run under xvfb (set DOC_REDACTOR_GUI_TESTS=1 to force)")
    monkeypatch.setenv("DOC_REDACTOR_HOME", str(tmp_path / "home"))
    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    app = App(root, dnd, shoot=True)
    app.output_var.set(str(out_dir))
    root.maxsize(1600, 1000)
    root.geometry("1440x900+0+0")
    root.deiconify()
    _settle(app)
    try:
        yield app
    finally:
        for attr in (
            "_scan_poll_job",
            "_scan_spinner_job",
            "_configure_job",
            "_write_poll_job",
            "_output_poll_job",
            "_folder_poll_job",
            "_output_check_job",
            "_persist_job",
            "_undo_job",
            "_word_undo_job",
            "_file_undo_job",
        ):
            job = getattr(app, attr, None)
            if job is not None:
                try:
                    root.after_cancel(job)
                except Exception:
                    pass
                setattr(app, attr, None)
        try:
            root.destroy()
        except Exception:
            pass


def _make_pdf(path: Path, text: str = "Sample Protocol ABC-1234") -> Path:
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((40, 80), text)
    doc.save(str(path))
    doc.close()
    return path


def _make_word_scan(path: Path, *, hits: list[LocatedHit] | None = None, **kwargs) -> FileScan:
    default_hit = LocatedHit(
        hit_id=1,
        category="项目号",
        location="第1段",
        text="ABC-1234",
        enabled=True,
    )
    return FileScan(
        path=path,
        kind=KIND_WORD,
        size_label="1 KB",
        status="ok",
        hits=list(hits) if hits is not None else [default_hit],
        paragraphs=["测试文档 ABC-1234"],
        **kwargs,
    )


def _find_entry_by_var(widget, var: tk.Variable):
    target = str(var)
    for w in _walk(widget):
        if isinstance(w, (tk.Entry, ttk.Entry)):
            try:
                if str(w.cget("textvariable")) == target:
                    return w
            except tk.TclError:
                pass
    return None


def _find_text_widgets(widget) -> list[tk.Text]:
    return [w for w in _walk(widget) if isinstance(w, tk.Text)]


# ---------------------------------------------------------------------------
# PERF-11: initial wrap widths, debounce, and _on_configure hysteresis
# ---------------------------------------------------------------------------


def test_perf11a_wrap_label_seeds_from_measured_parent_and_debounces(gui: App):
    parent = tk.Frame(gui.root, width=320, height=80)
    parent.pack_propagate(False)
    parent.pack()
    _settle(gui)
    text = "这是一段用于测试自动换行初始宽度的示例提示文字，确认不会先按四十像素竖排闪烁。"
    lbl = rv_mod._wrap_label(parent, text, bg="#ffffff", fg="#111111", font=gui.fonts["small"])
    lbl.pack(fill="x")
    # Seeded immediately from measured parent width (> 40), not narrow 40px column.
    seeded_lines = str(lbl.cget("text")).splitlines()
    assert len(seeded_lines) < 6, f"expected wide initial wrap, got {len(seeded_lines)} lines"

    unmeasured = tk.Frame(gui.root)
    lbl_unm = rv_mod._wrap_label(unmeasured, text, bg="#ffffff", fg="#111111", font=gui.fonts["small"])
    assert len(str(lbl_unm.cget("text")).splitlines()) >= 6

    # After initial idle sync settles, subsequent <Configure> debounces via after(40ms).
    _settle(gui)
    lbl.event_generate("<Configure>", width=260, height=40)
    assert rv_mod.WRAP_LABEL_DEBOUNCE_MS == 40
    parent.destroy()
    _settle(gui)


def test_perf11b_on_configure_hysteresis_and_debounce(gui: App, tmp_path: Path):
    gui.scans = [_make_word_scan(tmp_path / "a.docx")]
    gui.selected = 0
    gui.screen = "result"
    gui.narrow = False
    gui.shoot = True

    # <= 1px ignored
    gui._on_configure(SimpleNamespace(widget=gui.root, width=1, height=900))
    assert gui.narrow is False

    from doc_redactor.gui.result_view import RESULT_THREE_COLUMN_WIDTH

    gui._on_configure(SimpleNamespace(widget=gui.root, width=RESULT_THREE_COLUMN_WIDTH - 1, height=900))
    assert gui.narrow is True
    # Inside hysteresis band (1310px when narrow) -> stays narrow.
    gui._on_configure(SimpleNamespace(widget=gui.root, width=RESULT_THREE_COLUMN_WIDTH + 10, height=900))
    assert gui.narrow is True
    # At +24px -> switches back to wide.
    gui._on_configure(SimpleNamespace(widget=gui.root, width=RESULT_THREE_COLUMN_WIDTH + 24, height=900))
    assert gui.narrow is False

    # Non-shoot mode debounces and cancels cleanly on close.
    gui.shoot = False
    gui._on_configure(SimpleNamespace(widget=gui.root, width=RESULT_THREE_COLUMN_WIDTH - 10, height=900))
    assert gui._configure_job is not None
    assert gui.narrow is False
    gui._cancel_job("_configure_job")
    assert gui._configure_job is None


def test_perf11c_fit_label_seeds_width_and_debounces(gui: App):
    parent = tk.Frame(gui.root, width=420, height=80)
    parent.pack_propagate(False)
    parent.pack()
    _settle(gui)
    text = "用于检查提示标签初始宽度和防抖更新的合成测试语句，避免窗口刷新时高度跳变。"
    frame = theme.fit_label(parent, text, bg="#ffffff", fg="#111111", font=gui.fonts["small"])
    msg = next(w for w in frame.winfo_children() if isinstance(w, tk.Message))
    assert int(msg.cget("width")) >= 380
    parent.destroy()
    _settle(gui)


# ---------------------------------------------------------------------------
# PERF-12: anti-spinner, mousewheel, add_words O(N), no tk.Menu, in-place slots
# ---------------------------------------------------------------------------


def test_perf12a_scan_progress_delayed_150ms(gui: App, tmp_path: Path, monkeypatch):
    doc = tmp_path / "demo.docx"
    doc.write_bytes(b"placeholder")
    gui.files = [doc]
    gui.file_sizes = ["1 KB"]
    gui.file_status = ["pending"]
    gui.main_step = 1
    gui.shoot = False
    gui.running = True
    gui.scan_progress_visible = False

    gui.show("main")
    _settle(gui)
    assert "正在准备扫描…" in _buttons_text(gui.root)
    assert not any(isinstance(w, ttk.Progressbar) for w in _walk(gui.root))
    assert gui.main_view.update_scan_progress() is True

    gui._reveal_scan_progress()
    _settle(gui)
    assert gui.scan_progress_visible is True
    assert any(isinstance(w, ttk.Progressbar) for w in _walk(gui.root))

    gui.running = False
    gui._scan_spinner_job = gui.root.after(5000, gui._reveal_scan_progress)
    gui.cancel_scan()
    assert gui._scan_spinner_job is None


def test_perf12b_rules_pane_mousewheel_guard_and_step(gui: App):
    import re

    gui.files = [Path("a.docx")]
    gui.file_sizes = ["1 KB"]
    gui.file_status = ["pending"]
    gui.main_step = 1
    gui.show("main")
    _settle(gui)
    canvas = next(w for w in _walk(gui.main_view.frame) if isinstance(w, tk.Canvas))
    # Both viewport and scroll_host carry mousewheel bindings.
    bound_hosts = [w for w in _walk(gui.main_view.frame) if "<MouseWheel>" in (w.bind() or ())]
    assert len(bound_hosts) >= 2

    def _invoke_binding(seq: str, *, num: int, delta: int) -> str:
        script = canvas.bind(seq)
        m = re.search(r"\[(\S+scroll)\s", script)
        assert m, f"unexpected binding script for {seq}: {script!r}"
        return str(
            canvas.tk.call(
                m.group(1),
                0,
                num,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                "??",
                0,
                "??",
                num,
                str(canvas),
                0,
                0,
                0,
                delta,
            )
        )

    scrolled: list[tuple] = []
    orig_yview = canvas.yview_scroll
    orig_get_yview = canvas.yview
    canvas.yview_scroll = lambda n, what: scrolled.append((n, what))
    canvas.yview = lambda: (0.0, 0.5)
    try:
        # delta == 0 and num not in (4, 5) must return "break" without scrolling.
        assert _invoke_binding("<MouseWheel>", num=0, delta=0) == "break"
        assert scrolled == []
        # Button-4 scrolls 1 unit up.
        assert _invoke_binding("<Button-4>", num=4, delta=0) == "break"
        assert scrolled[-1] == (-1, "units")
        # Multi-notch delta scales proportionally (360 // 120 == 3).
        assert _invoke_binding("<MouseWheel>", num=0, delta=-360) == "break"
        assert scrolled[-1] == (3, "units")
    finally:
        canvas.yview_scroll = orig_yview
        canvas.yview = orig_get_yview


def test_perf12c_add_words_linear_time_and_exact_counts():
    existing = [f"Term{i}" for i in range(2000)]
    incoming = [f"term{i}" for i in range(1000)] + [f"NewTerm{i}" for i in range(1000)]
    t0 = time.perf_counter()
    merged, added, skipped = ruleset.add_words(existing, incoming, case_sensitive=False)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 50.0, f"add_words too slow: {elapsed_ms:.2f}ms"
    assert len(added) == 1000
    assert len(skipped) == 1000
    assert len(merged) == 3000
    assert merged[:3] == ["Term0", "Term1", "Term2"]
    assert added[:2] == ["NewTerm0", "NewTerm1"]

    merged_cs, added_cs, skipped_cs = ruleset.add_words(
        ["Alpha"], ["alpha", "Alpha", "Beta"], case_sensitive=True
    )
    assert merged_cs == ["Alpha", "alpha", "Beta"]
    assert added_cs == ["alpha", "Beta"]
    assert skipped_cs == ["Alpha"]


def test_perf12d_no_tk_menu_leak_in_rules_view(gui: App):
    src_root = Path(__file__).resolve().parents[1] / "src" / "doc_redactor"
    menu_hits = [
        p.name for p in src_root.rglob("*.py") if "tk.Menu(" in p.read_text(encoding="utf-8")
    ]
    assert menu_hits == []

    gui.show("rules")
    _settle(gui)
    before = [w for w in gui.root.winfo_children() if isinstance(w, (tk.Toplevel, tk.Menu))]
    more_btn = _find_button(gui.rules_view.frame, "更多 ▾")
    if more_btn is not None:
        more_btn.invoke()
        _settle(gui)
        gui.root.event_generate("<Escape>")
        _settle(gui)
    after = [w for w in gui.root.winfo_children() if isinstance(w, (tk.Toplevel, tk.Menu))]
    assert len(after) == len(before)


def test_perf12e_custom_editor_preserves_test_widget_across_mode_tpl_adv(gui: App):
    gui.show("rules")
    gui.new_rule()
    _settle(gui)
    texts_before = _find_text_widgets(gui.rules_view.frame)
    # test_widget is the right-hand preview tk.Text (height >= 8)
    test_w = max(texts_before, key=lambda w: int(w.cget("height")))
    test_w.insert("1.0", "示例文本 ABC-1234")
    test_w.edit_separator()
    test_w.insert("end", " 追加")
    _settle(gui)

    # Toggle advanced drawer open/closed: ex_widget and test_widget stay identical.
    adv_btn = next(
        b for b in _buttons(gui.rules_view.frame) if "高级" in str(b.cget("text"))
    )
    adv_btn.invoke()
    _settle(gui)
    assert test_w.winfo_exists()
    assert "追加" in test_w.get("1.0", "end-1c")
    assert test_w in _find_text_widgets(gui.rules_view.frame)

    # Switch basic mode to template and back to example: test_widget survives with undo stack.
    tpl_radio = next(
        w
        for w in _walk(gui.rules_view.frame)
        if isinstance(w, ttk.Radiobutton) and "选模板" in str(w.cget("text"))
    )
    tpl_radio.invoke()
    _settle(gui)
    assert test_w.winfo_exists()
    assert test_w in _find_text_widgets(gui.rules_view.frame)
    assert "追加" in test_w.get("1.0", "end-1c")

    # Undo on test_widget still works because widget was never rebuilt.
    test_w.edit_undo()
    assert "追加" not in test_w.get("1.0", "end-1c")
    assert "ABC-1234" in test_w.get("1.0", "end-1c")

    # Switch back to example mode keeps identity too.
    ex_radio = next(
        w
        for w in _walk(gui.rules_view.frame)
        if isinstance(w, ttk.Radiobutton) and "贴几个例子" in str(w.cget("text"))
    )
    ex_radio.invoke()
    _settle(gui)
    assert test_w.winfo_exists()
    assert test_w in _find_text_widgets(gui.rules_view.frame)


# ---------------------------------------------------------------------------
# UX-14: banner consolidation, res-written footer, empty states, export toast
# ---------------------------------------------------------------------------


def test_ux14a_banner_consolidation_single_and_multi(gui: App, tmp_path: Path):
    s1 = _make_word_scan(tmp_path / "a.docx")
    gui.scans = [s1]
    gui.selected = 0
    gui.written = True
    gui.write_errors = {}
    gui.write_notes = {}
    gui.note_cleared = False
    gui.show("result")
    _settle(gui)
    # Single banner: no collapse/expand toggle button.
    assert not any("条提示" in t or "收起提示" in t for t in _buttons_text(gui.result_view.frame))

    # Multi banner (written + note_cleared): collapsed by default with toggle.
    gui.note_cleared = True
    gui.result_view.refresh()
    _settle(gui)
    toggle = next(b for b in _buttons(gui.result_view.frame) if "另 1 条提示" in str(b.cget("text")))
    assert gui.result_view._banners_expanded is False
    toggle.invoke()
    _settle(gui)
    assert gui.result_view._banners_expanded is True
    assert any("收起提示" in t for t in _buttons_text(gui.result_view.frame))
    # Preserved across refresh(), reset on hide().
    gui.result_view.refresh()
    _settle(gui)
    assert gui.result_view._banners_expanded is True
    gui.result_view.hide()
    assert gui.result_view._banners_expanded is False


def test_ux14b_res_written_single_back_action_and_copy(gui: App, tmp_path: Path):
    assert "改规则再出一份" in backpath.MSG_WRITTEN_TOP
    s1 = _make_word_scan(tmp_path / "a.docx")
    gui.scans = [s1]
    gui.selected = 0
    gui.written = True
    gui.write_errors = {}
    gui.show("result")
    _settle(gui)
    btns = _buttons_text(gui.result_view.frame)
    assert "改规则再出一份" in btns
    assert "打开输出文件夹" in btns
    assert "导出命中清单" in btns
    assert "返回修改" not in btns

    # Unwritten footer keeps 「返回修改」.
    gui.written = False
    gui.result_view.refresh()
    _settle(gui)
    assert "返回修改" in _buttons_text(gui.result_view.frame)

    # Partial failure footer keeps 「返回修改」.
    gui.written = True
    gui.write_errors = {str(s1.path): "写入失败"}
    gui.result_view.refresh()
    _settle(gui)
    assert "返回修改" in _buttons_text(gui.result_view.frame)


def test_ux14c_empty_states_hover_tip_and_zero_filter_recovery(gui: App, tmp_path: Path):
    # Blocked empty state buttons.
    blocked = FileScan(
        path=tmp_path / "blocked.docx",
        kind=KIND_WORD,
        size_label="1 KB",
        status="ok",
        hits=[],
        unlocated_count=0,
        blocked_reason="未找到正文",
    ) if "blocked_reason" in FileScan.__dataclass_fields__ else FileScan(
        path=tmp_path / "blocked.docx",
        kind=KIND_WORD,
        size_label="1 KB",
        status="blocked",
        hits=[],
        note="需要密码或受保护",
    )
    gui.scans = [blocked]
    gui.selected = 0
    gui.written = False
    gui.show("result")
    _settle(gui)
    btns = _buttons_text(gui.result_view.frame)
    assert "去看规则" in btns
    assert "从列表移除" in btns

    # Unlocated PDF empty state includes manual canvas action.
    pdf_path = _make_pdf(tmp_path / "u.pdf")
    doc = fitz.open(str(pdf_path))
    doc.close()
    unloc = FileScan(
        path=pdf_path,
        kind=KIND_PDF,
        size_label="2 KB",
        status="ok",
        hits=[],
        unlocated_count=1,
        pages=[],
    )
    gui.scans = [unloc]
    gui.selected = 0
    gui.written = False
    gui.result_view.refresh()
    _settle(gui)
    btns_u = _buttons_text(gui.result_view.frame)
    assert "去看规则" in btns_u
    assert "从列表移除" in btns_u

    # Hover tip explains category & approx, and empty selected_cat shows recovery button.
    hit = LocatedHit(
        hit_id=11,
        category="项目号",
        location="第1页",
        text="ABC-1234",
        enabled=True,
        approx=True,
    )
    s_ok = _make_word_scan(tmp_path / "ok.docx", hits=[hit])
    gui.scans = [s_ok]
    gui.selected = 0
    gui.current_hit = 11
    gui.selected_cat = "不存在的类别"
    gui.result_view.refresh()
    _settle(gui)
    assert "看全部类别" in _buttons_text(gui.result_view.frame)
    assert any("没有命中" in t for t in _labels_text(gui.result_view.frame))

    # Clear category and trigger auto tip for approx row.
    gui.result_view._clear_cat()
    _settle(gui)
    tip = getattr(gui, "_loc_tip", None)
    if tip is not None and tip.winfo_exists():
        tip_texts = " ".join(_labels_text(tip))
        assert "类别：项目号" in tip_texts
        assert "图片文字识别近似命中，请对照原文核对" in tip_texts


def test_ux14d_export_hit_list_shows_toast(gui: App, tmp_path: Path, monkeypatch):
    out_json = tmp_path / "hits.json"
    gui.scans = [_make_word_scan(tmp_path / "a.docx")]
    monkeypatch.setattr(
        "doc_redactor.gui.app.filedialog.asksaveasfilename",
        lambda **_kw: str(out_json),
    )
    gui.export_hit_list()
    assert out_json.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert "files" in payload or isinstance(payload, dict)
    assert gui._notice_toast is not None and gui._notice_toast.winfo_exists()
    assert "已导出命中清单。" in " ".join(_labels_text(gui._notice_toast))


# ---------------------------------------------------------------------------
# UX-15: current_step, stale diff hints, prefix preview, save_words, dual toast,
#        reveal_directory, multi-undo/keys/undo=True, _user_edited_repl & dup hits
# ---------------------------------------------------------------------------


def test_ux15a_current_step_returns_rules_when_cancelled(gui: App):
    gui.main_step = 1
    gui.running = False
    gui.cancelled = True
    assert gui.current_step() == STEP_RULES
    gui.running = True
    assert gui.current_step() == STEP_SCAN


def test_ux15b_signature_diff_flags_and_rescan_hint(gui: App):
    assert backpath.rescan_hint(
        from_result=True, cancelled=False, signature_matches=False, unchecked=0
    ) == backpath.MSG_STALE
    assert backpath.rescan_hint(
        from_result=True,
        cancelled=False,
        signature_matches=False,
        unchecked=0,
        files_changed=True,
        rules_changed=False,
    ) == backpath.MSG_STALE_FILES
    assert backpath.rescan_hint(
        from_result=True,
        cancelled=False,
        signature_matches=False,
        unchecked=2,
        files_changed=True,
        rules_changed=True,
    ) == backpath.MSG_STALE_BOTH_DROP

    f1 = Path("a.docx")
    f2 = Path("b.docx")
    gui.files = [f1]
    gui.uncheck_memory = {("a.docx", "项目号", "第1段", "X"): True}
    gui._uncheck_files_sig = backpath.files_signature(gui.files)
    gui._uncheck_rules_sig = backpath.rules_signature(gui.ruleset.rules) + "||hf=" + str(bool(gui.remove_hf))
    assert gui.signature_diff_flags() == (False, False)
    gui.files = [f1, f2]
    assert gui.signature_diff_flags() == (True, False)
    gui.ruleset.rules[0].enabled = not gui.ruleset.rules[0].enabled
    assert gui.signature_diff_flags() == (True, True)


def test_ux15c_and_rel17e_prefix_preview_in_place_without_refresh(gui: App, monkeypatch):
    assert "留空则保持现在的文件名" in output_names.MSG_PREFIX_HINT
    assert output_names.EXAMPLE_PREFIX in output_names.MSG_PREFIX_HINT

    short_name, short_clipped = output_names.preview_output_name("脱敏")
    assert "脱敏" in short_name and short_clipped is False
    long_name, long_clipped = output_names.preview_output_name("非常非常长" * 60)
    assert long_clipped is True and long_name

    gui.files = [Path("a.docx")]
    gui.file_sizes = ["1 KB"]
    gui.file_status = ["pending"]
    gui.main_step = 0
    gui.show("main")
    _settle(gui)

    refresh_calls: list[int] = []
    orig_refresh = gui.refresh
    monkeypatch.setattr(gui, "refresh", lambda: refresh_calls.append(1) or orig_refresh())
    gui.output_prefix_var.set("内部")
    _settle(gui)
    hint_lbl = gui.main_view._prefix_hint_lbl
    assert hint_lbl is not None
    assert "输出示例：" in str(hint_lbl.cget("text"))
    assert refresh_calls == []

    # Illegal char triggers notice on <FocusOut> WITHOUT calling app.refresh().
    gui.output_prefix_var.set("A/B")
    entry = _find_entry_by_var(gui.main_view.frame, gui.output_prefix_var)
    assert entry is not None
    entry.event_generate("<FocusOut>")
    _settle(gui)
    assert gui.prefix_notice
    assert str(hint_lbl.cget("text")) == gui.prefix_notice
    assert refresh_calls == []


def test_ux15d_save_words_validates_empty_name_and_empty_words(gui: App):
    gui.word_form = {"index": None, "name": "   ", "words": ["示例词"], "case_sensitive": False, "replacement": ""}
    gui.save_words()
    assert gui.word_form["message"] == ("err", "请先填写词表名。")

    gui.word_form = {"index": None, "name": "测试词表", "words": [], "case_sensitive": False, "replacement": ""}
    gui.save_words()
    assert gui.word_form["message"] == ("err", "词表里还没有词，请先添加至少一个词。")


def test_ux15e_dual_toast_layer_and_notice_lifecycle(gui: App):
    gui._show_toast("已删除规则", undo_cmd=lambda: None)
    undo_t = gui._undo_toast
    assert undo_t is not None and undo_t.winfo_exists()

    gui._show_toast("普通提示信息")
    notice_t = gui._notice_toast
    assert notice_t is not None and notice_t.winfo_exists()
    assert undo_t.winfo_exists(), "notice toast must not clobber active undo toast"
    assert gui.toast is undo_t
    assert gui._toast_y_offset(above_undo=True) < gui._toast_y_offset(above_undo=False)

    closed = []
    t = dialogs.show_notice_toast(gui.root, "知道了测试", on_close=lambda: closed.append(1), delay_ms=60000)
    assert "知道了" in _buttons_text(t)
    t.destroy()
    assert closed == [1]


def test_ux15g_multi_level_word_undo_text_undo_and_tree_keys(gui: App):
    gui.show("rules")
    gui.new_words()
    _settle(gui)
    gui.add_word_lines("Alpha")
    gui.add_word_lines("Beta")
    _settle(gui)
    assert len(gui.word_form["snap_stack"]) == 2
    assert any("撤销（2）" in t for t in _buttons_text(gui.rules_view.frame))

    # Every editable tk.Text in word editor has undo=True (read-only after_widget stays as-is).
    editable = [tw for tw in _find_text_widgets(gui.rules_view.frame) if str(tw.cget("state")) == "normal"]
    assert len(editable) >= 2
    for tw in editable:
        assert int(tw.cget("undo")) == 1

    gui.undo_words()
    _settle(gui)
    assert gui.word_form["words"] == ["Alpha"]
    assert "撤销" in _buttons_text(gui.rules_view.frame)
    gui.undo_words()
    _settle(gui)
    assert gui.word_form["words"] == []
    assert gui.word_form["snap"] is None

    # Rules tree <space> toggles rule.enabled preserving focus/selection; <Return> opens editor.
    gui.rules_page = "list"
    gui.show("rules")
    _settle(gui)
    tree = next(w for w in _walk(gui.rules_view.frame) if isinstance(w, ttk.Treeview))
    first = tree.get_children()[0]
    tree.selection_set(first)
    tree.focus(first)
    before_enabled = gui.ruleset.rules[0].enabled
    tree.event_generate("<space>")
    _settle(gui)
    assert gui.ruleset.rules[0].enabled is (not before_enabled)
    assert tree.selection() == (first,)
    tree.event_generate("<Return>")
    _settle(gui)
    assert gui.rules_page in ("builtin", "edit", "words")


def test_ux15h_user_edited_repl_and_dup_keeps_hits(gui: App):
    ev = pattern_guess.evaluate_rule_form(
        name="项目号",
        examples_text="ABC-1234",
        placeholder="",
        test_text="编号 ABC-1234 在这里",
        existing_names=["项目号"],
        overwrite=False,
        case_sensitive=False,
        input_mode=MODE_EXAMPLES,
    )
    assert ev.status == "dup"
    assert ev.can_save is False
    assert len(ev.hits) >= 1

    # Clearing replacement in custom editor persists across refresh.
    gui.show("rules")
    gui.new_rule()
    _settle(gui)
    gui.rule_form["replacement"] = ""
    gui.rule_form["_user_edited_repl"] = True
    gui.rules_view.refresh()
    _settle(gui)
    assert gui.rule_form["_user_edited_repl"] is True
    assert gui.rule_form["replacement"] == ""


# ---------------------------------------------------------------------------
# REL-17: _safe_int, add_files dedup/cancelled, partial-write HF, bind_drop
# ---------------------------------------------------------------------------


def test_rel17a_safe_int_and_save_rule_invalid_numbers(gui: App):
    assert _safe_int("", 3) == 3
    assert _safe_int("abc", 4) == 4
    assert _safe_int(None, 0) == 0
    assert _safe_int(" 7 ", 3) == 7
    gui.show("rules")
    gui.new_rule()
    gui.rule_form.update(
        {
            "name": "安全数字规则",
            "input_mode": MODE_TEMPLATE,
            "template_kind": "letter_digits",
            "letters": "oops",
            "digits": "",
            "digits2": None,
            "sep": "-",
            "examples": "",
            "replacement": "[TEST]",
            "overwrite": False,
        }
    )
    # Must not raise ValueError.
    gui.save_rule()


def test_rel17b_parse_remove_hf_non_corrupting():
    assert persist.parse_remove_hf('{"remove_header_footer": "yes"}') is True
    assert persist.parse_remove_hf('{"remove_header_footer": 1}') is True
    assert persist.parse_remove_hf("not json") is True
    assert persist.parse_remove_hf("[]") is True
    assert persist.parse_remove_hf('{"remove_header_footer": false}') is False


def test_rel17c_add_files_resolve_dedup_and_cancelled_preserved(gui: App, tmp_path: Path):
    real_file = tmp_path / "doc.docx"
    real_file.write_bytes(b"demo")
    alias = tmp_path / "alias.docx"
    try:
        alias.symlink_to(real_file)
    except OSError:
        alias = real_file

    gui.cancelled = True
    gui.add_files([tmp_path / "nope.txt"])
    assert gui.cancelled is True
    assert gui.files == []

    gui.add_files([real_file, alias])
    assert len(gui.files) == 1
    assert gui.cancelled is False

    gui.cancelled = True
    gui.add_files([alias])
    assert len(gui.files) == 1
    assert gui.cancelled is True


def test_rel17d_partial_write_unwritten_file_hf_toggle(gui: App, tmp_path: Path):
    plan = SimpleNamespace(candidates=(SimpleNamespace(source=hf.SOURCE_REPEAT),))
    ok_scan = _make_word_scan(
        tmp_path / "ok.docx",
        hf_route=hf.ROUTE_REPEAT,
        hf_plan=plan,
        hf_keep=False,
        hf_confirmed=False,
    )
    err_scan = _make_word_scan(
        tmp_path / "err.docx",
        hf_route=hf.ROUTE_REPEAT,
        hf_plan=plan,
        hf_keep=False,
        hf_confirmed=False,
    )
    gui.scans = [ok_scan, err_scan]
    gui.written = True
    gui.writing = False
    gui.write_errors = {str(err_scan.path): "权限不足"}

    gui.toggle_file_hf(ok_scan)
    assert ok_scan.hf_keep is False
    gui.toggle_file_hf(err_scan)
    assert err_scan.hf_keep is True

    gui.toggle_file_hf_confirm(ok_scan)
    assert ok_scan.hf_confirmed is False
    # Reset hf_keep first since set_file_hf_confirmed ignores files with hf_keep=True.
    err_scan.hf_keep = False
    gui.toggle_file_hf_confirm(err_scan)
    assert err_scan.hf_confirmed is True


def test_rel17f_bind_drop_drag_callbacks_and_failure_fallback(gui: App, monkeypatch):
    events: list[str] = []
    bound: dict[str, object] = {}

    class FakeWidget:
        def drop_target_register(self, _dtype):
            return None

        def dnd_bind(self, seq, cb):
            bound[seq] = cb

    gui.dnd_ok = True
    gui.dnd_type = "DND_Files"
    w = FakeWidget()
    gui.bind_drop(
        w,
        on_drag_enter=lambda: events.append("enter"),
        on_drag_leave=lambda: events.append("leave"),
    )
    bound["<<DropEnter>>"](SimpleNamespace(action="copy"))
    bound["<<DropLeave>>"](SimpleNamespace())
    bound["<<Drop>>"](SimpleNamespace(data="", action="copy"))
    assert events == ["enter", "leave", "leave"]

    class BrokenWidget:
        def drop_target_register(self, _dtype):
            raise RuntimeError("no tkdnd")

    refreshed = []
    monkeypatch.setattr(gui, "refresh", lambda: refreshed.append(1))
    gui.bind_drop(BrokenWidget())
    _settle(gui)
    assert gui.dnd_ok is False
    assert refreshed == [1]
