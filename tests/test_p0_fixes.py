"""Regression locks for all 16 P0 UI engineering fixes (fictional fixtures only)."""

from __future__ import annotations

import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import fitz
import pytest

from doc_redactor import header_footer as hf
from doc_redactor.backpath import (
    MSG_STEP_TIP_RESCAN_LOSE,
    MSG_STEP_TIP_RESCAN_WRITTEN,
    STEP_NAMES,
    STEP_SCAN,
    step_tip,
)
from doc_redactor.export_style import is_certificate_export
from doc_redactor.gui.app import App, _desktop_client_area, create_root
from doc_redactor.gui.rules_view import rects_overlap
from doc_redactor.gui.steps import StepBar
from doc_redactor.pattern_guess import (
    MSG_TIMEOUT,
    REGEX_PREVIEW_TIMEOUT,
    evaluate_rule_form,
    find_rule_test_hits,
)
from doc_redactor.ruleset import Rule, RuleSet, common_library, default_rules
from doc_redactor.scan import (
    KIND_PDF,
    KIND_WORD,
    FileScan,
    LocatedHit,
    SheetCellView,
    SheetView,
    WriteResult,
)


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _settle(app: App, rounds: int = 3) -> None:
    app.root.update_idletasks()
    for _ in range(rounds):
        app.root.update()
        app.root.update_idletasks()


def _pump_until(app: App, predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.01)
    _settle(app, 2)
    assert predicate(), f"condition not met within {timeout}s"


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
        for attr in ("_scan_poll_job", "_write_poll_job", "_output_check_job", "_undo_job", "_word_undo_job"):
            job = getattr(app, attr, None)
            if job is not None:
                try:
                    root.after_cancel(job)
                except Exception:
                    pass
        if app.cancel_event is not None:
            app.cancel_event.set()
        if app._write_cancel is not None:
            app._write_cancel.set()
        try:
            root.destroy()
        except Exception:
            pass


def _make_pdf(path: Path, pages: int = 4) -> Path:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=400, height=300)
        page.insert_text((40, 80), f"Page {i + 1} ABC-2026-00{i + 1}", fontsize=14, fontname="helv")
    doc.save(path)
    doc.close()
    return path


def _make_docx(path: Path, text: str = "ABC-2026-001") -> Path:
    from docx import Document

    doc = Document()
    doc.add_paragraph(text)
    doc.save(path)
    return path


def _make_wordlist_rule(name: str = "测试词表", words: int = 100) -> Rule:
    return Rule(
        name=name,
        kind="wordlist",
        terms=tuple(f"合成词_{i:03d}" for i in range(words)),
        replacement="[REDACTED]",
        enabled=True,
    )


# ---------------------------------------------------------------------------
# REL-01: ReDoS preview timeout
# ---------------------------------------------------------------------------


def test_rel01_redos_timeout_and_preview_hits():
    payload = "a" * 35 + "!"
    t0 = time.monotonic()
    res = evaluate_rule_form(
        name="慢规则",
        examples_text="",
        placeholder="[X]",
        test_text=payload,
        existing_names=[],
        advanced="(a|aa)+$",
        input_mode="advanced",
        case_sensitive=False,
    )
    elapsed_form = time.monotonic() - t0
    assert elapsed_form < 0.25, f"evaluate_rule_form took {elapsed_form:.3f}s"
    assert res.status == "invalid"
    assert res.invalid is True
    assert res.can_save is False
    assert res.message == MSG_TIMEOUT
    for banned in ("正则", "regex", "pattern"):
        assert banned not in res.message.lower()

    slow_rule = Rule(name="慢规则", kind="pattern", pattern="(a|aa)+$", replacement="[X]", enabled=True)
    t1 = time.monotonic()
    hits = find_rule_test_hits(slow_rule, payload, timeout=REGEX_PREVIEW_TIMEOUT)
    elapsed_hits = time.monotonic() - t1
    assert elapsed_hits < 0.25, f"find_rule_test_hits took {elapsed_hits:.3f}s"
    assert hits == []


# ---------------------------------------------------------------------------
# REL-02: wordlist checkbox preserves scroll & paste text before refresh
# ---------------------------------------------------------------------------


def test_rel02_wordlist_checkbox_preserves_scroll_and_paste(gui: App):
    app = gui
    app.ruleset = RuleSet([_make_wordlist_rule(words=100)])
    app.edit_rule(0)
    app.show("rules")
    _settle(app)

    rv = app.rules_view
    tree = rv._words_tree
    assert tree is not None
    tree_id = id(tree)
    tree.yview_moveto(0.55)
    _settle(app)
    before_y = tree.yview()[0]
    assert before_y > 0.2

    visible_iid = next(iid for iid in tree.get_children() if tree.bbox(iid))
    bx, by, bw, bh = tree.bbox(visible_iid)
    tree.event_generate("<Button-1>", x=bx + 12, y=by + bh // 2)
    _settle(app)

    assert rv._words_tree is tree and id(rv._words_tree) == tree_id
    assert tree.yview()[0] == pytest.approx(before_y, abs=0.02)
    assert tree.set(visible_iid, "ck") == "☑"
    del_btns = [w for w in _walk(rv.frame) if isinstance(w, ttk.Button) and "删除所选" in str(w.cget("text"))]
    assert del_btns and "1" in str(del_btns[0].cget("text"))

    # Locate add_box (first editable tk.Text in the words editor).
    # Do NOT emit <<Paste>> against the host clipboard; verify the binding is wired
    # and test non-<KeyRelease> insertion via <<Modified>> + refresh() and flush_pending_edits().
    texts = [w for w in _walk(rv.frame) if isinstance(w, tk.Text) and str(w.cget("state")) != "disabled"]
    assert texts
    add_box = texts[0]
    assert add_box.bind("<<Paste>>")
    assert add_box.bind("<<Cut>>")
    pasted = "新词甲\n新词乙"
    add_box.insert("1.0", pasted)
    add_box.event_generate("<<Modified>>")
    _settle(app)
    app.refresh()
    _settle(app)
    assert app.word_form.get("incoming") == pasted

    # Direct insert (no <<Paste>> and no <KeyRelease>) must still survive refresh via flush_pending_edits.
    texts2 = [w for w in _walk(rv.frame) if isinstance(w, tk.Text) and str(w.cget("state")) != "disabled"]
    add_box2 = texts2[0]
    add_box2.delete("1.0", "end")
    direct = "直插词一\n直插词二"
    add_box2.insert("1.0", direct)
    rv.flush_pending_edits()
    assert app.word_form.get("incoming") == direct


# ---------------------------------------------------------------------------
# REL-03 & PERF-01: async, non-blocking, idempotent certificate_export write
# ---------------------------------------------------------------------------


def test_rel03_perf01_start_write_idempotent_async_certificate_and_cancel(
    gui: App, tmp_path: Path, monkeypatch
):
    app = gui
    src1 = _make_docx(tmp_path / "a.docx")
    src2 = _make_docx(tmp_path / "b.docx")
    scan1 = FileScan(
        path=src1,
        kind=KIND_WORD,
        hits=[LocatedHit(1, "项目号", "ABC-2026-001", "第 1 段", "p:0", 0, 12)],
        paragraphs=["ABC-2026-001"],
    )
    scan2 = FileScan(
        path=src2,
        kind=KIND_WORD,
        hits=[LocatedHit(2, "项目号", "ABC-2026-001", "第 1 段", "p:0", 0, 12)],
        paragraphs=["ABC-2026-001"],
    )
    app.scans = [scan1, scan2]
    app.screen = "result"
    app.written = False
    app.refresh = lambda: None

    calls = 0
    observed_cert: list[bool] = []
    started = threading.Event()
    release = threading.Event()

    def slow_write(targets, out_dir, *, cancel=None, progress=None, **_kwargs):
        nonlocal calls
        calls += 1
        observed_cert.append(is_certificate_export())
        started.set()
        release.wait(timeout=3.0)
        results = []
        for idx, scan in enumerate(targets):
            if cancel is not None and cancel.is_set():
                break
            if progress is not None:
                progress(idx, scan.path, "writing")
            dest = Path(out_dir) / f"{scan.path.stem}.redacted.docx"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"ok")
            results.append(WriteResult(path=scan.path, dest=dest, report=None, counts={"项目号": 1}))
            if progress is not None:
                progress(idx, scan.path, "done")
        return results

    monkeypatch.setattr("doc_redactor.gui.app.write_scans", slow_write)

    t0 = time.monotonic()
    app.start_write()
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 100.0, f"start_write blocked UI thread for {elapsed_ms:.1f}ms"
    assert started.wait(timeout=2.0)
    assert app.writing is True

    # Double-call while writing=True must be a no-op.
    app.start_write()
    assert calls == 1

    release.set()
    _pump_until(app, lambda: not app.writing)
    assert calls == 1
    assert observed_cert == [True]
    assert app.written is True
    assert app.write_progress[0] == 2

    # Double-call while written=True with retry=False must be a no-op.
    app.start_write(retry=False)
    _settle(app)
    assert calls == 1

    # Cancel test on a fresh write.
    app.written = False
    cancel_started = threading.Event()
    cancel_release = threading.Event()
    stopped_count = []

    def cancellable_write(targets, out_dir, *, cancel=None, progress=None, **_kwargs):
        cancel_started.set()
        cancel_release.wait(timeout=3.0)
        out = []
        for idx, scan in enumerate(targets):
            if cancel is not None and cancel.is_set():
                break
            out.append(WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True))
        stopped_count.append(len(out))
        return out

    monkeypatch.setattr("doc_redactor.gui.app.write_scans", cancellable_write)
    app.start_write()
    assert cancel_started.wait(timeout=2.0)
    app.cancel_write()
    assert app._write_cancel is not None and app._write_cancel.is_set()
    cancel_release.set()
    _pump_until(app, lambda: not app.writing)
    assert stopped_count == [0]


# ---------------------------------------------------------------------------
# REL-04: thread-safe start_scan (re-entry, local cancel, error recovery, no worker after)
# ---------------------------------------------------------------------------


def test_rel04_start_scan_reentry_local_cancel_error_recovery_and_no_worker_after(
    gui: App, tmp_path: Path, monkeypatch
):
    app = gui
    src = _make_docx(tmp_path / "scan.docx")
    app.files = [src]
    app.file_sizes = ["1 KB"]
    app.file_status = ["pending"]
    app.output_var.set(str(tmp_path / "out"))

    main_tid = threading.get_ident()
    after_tids: list[int] = []
    real_after = app.root.after

    def spy_after(*args, **kwargs):
        after_tids.append(threading.get_ident())
        return real_after(*args, **kwargs)

    monkeypatch.setattr(app.root, "after", spy_after)

    calls = 0
    seen_cancels = []
    started = threading.Event()
    release = threading.Event()

    def fake_scan_fail(paths, engine, *, cancel=None, progress=None, remove_hf=True):
        nonlocal calls
        calls += 1
        seen_cancels.append(cancel)
        started.set()
        release.wait(timeout=2.0)
        raise RuntimeError("boom-internal-error")

    monkeypatch.setattr("doc_redactor.gui.app.scan_paths", fake_scan_fail)

    app.start_scan()
    assert started.wait(timeout=2.0)
    assert app.running is True

    # Re-entry while running must be ignored.
    app.start_scan()
    assert calls == 1

    release.set()
    _pump_until(app, lambda: not app.running)
    assert app.cancelled is True
    assert app.scans == []
    assert after_tids and all(tid == main_tid for tid in after_tids)
    assert app.toast is not None
    toast_text = " ".join(str(w.cget("text")) for w in _walk(app.toast) if isinstance(w, tk.Label))
    assert "出错" in toast_text and "boom-internal-error" not in toast_text

    # Second scan receives a distinct local cancel_event object.
    started2 = threading.Event()

    def fake_scan_ok(paths, engine, *, cancel=None, progress=None, remove_hf=True):
        seen_cancels.append(cancel)
        started2.set()
        return []

    monkeypatch.setattr("doc_redactor.gui.app.scan_paths", fake_scan_ok)
    app.start_scan()
    assert started2.wait(timeout=2.0)
    _pump_until(app, lambda: not app.running)
    assert len(seen_cancels) == 2
    assert seen_cancels[0] is not None and seen_cancels[1] is not None
    assert seen_cancels[0] is not seen_cancels[1]


# ---------------------------------------------------------------------------
# REL-05: atomic UndoRecord.meta on restore_defaults -> undo_rules
# ---------------------------------------------------------------------------


def test_rel05_restore_defaults_undo_meta_atomic(gui: App, monkeypatch):
    app = gui
    monkeypatch.setattr("doc_redactor.gui.app.prompt_dialog", lambda *a, **kw: "reset")

    custom_lib = [not flag for flag in app.lib_checked]
    app.lib_checked = list(custom_lib)
    app.remove_hf = False
    app.remove_hf_var.set(False)
    app.ruleset.add(Rule(name="自定义规则A", kind="literal", terms=("甲词",), replacement="[A]"))

    app.ask_restore_defaults()
    assert app.remove_hf is True
    assert app.lib_checked != custom_lib

    # Immediate undo restores BOTH remove_hf and lib_checked.
    app.undo_rules()
    assert app.remove_hf is False
    assert app.lib_checked == custom_lib

    # Now restore defaults -> delete a rule -> undo_rules: meta must NOT revert.
    app.ruleset.add(Rule(name="自定义规则B", kind="literal", terms=("乙词",), replacement="[B]"))
    app.ask_restore_defaults()
    assert app.remove_hf is True
    post_reset_lib = list(app.lib_checked)

    app.ruleset.delete(0)
    app.undo_rules()
    assert app.remove_hf is True
    assert app.lib_checked == post_reset_lib


# ---------------------------------------------------------------------------
# REL-06: jump_to_hit navigates pdf_page for both "page:" and "pdfpage:" hits
# ---------------------------------------------------------------------------


def test_rel06_jump_to_hit_navigates_pdfpage_and_page(gui: App, tmp_path: Path):
    app = gui
    pdf = _make_pdf(tmp_path / "six.pdf", pages=6)
    hit_text = LocatedHit(10, "项目号", "ABC", "第 2 页", "page:2", page=1)
    hit_visual = LocatedHit(11, "二维码", "二维码 #1", "第 4 页", "pdfpage:4", page=3, boxes=[(10, 10, 40, 40)])
    scan = FileScan(path=pdf, kind=KIND_PDF, hits=[hit_text, hit_visual], pages=[[""] for _ in range(6)])
    app.scans = [scan]
    app.pdf_page = 0

    app.jump_to_hit(10)
    assert app.pdf_page == 1
    app.jump_to_hit(11)
    assert app.pdf_page == 3


# ---------------------------------------------------------------------------
# REL-07: Files.Treeview hf_rows selection does not toggle; click/space do
# ---------------------------------------------------------------------------


def test_rel07_hf_row_select_does_not_toggle_click_and_space_do(gui: App, tmp_path: Path):
    app = gui
    src = _make_docx(tmp_path / "hf.docx")
    scan = FileScan(
        path=src,
        kind=KIND_WORD,
        hits=[LocatedHit(1, "项目号", "ABC-2026-001", "第 1 段", "p:0", 0, 12)],
        paragraphs=["ABC-2026-001"],
        hf_route=hf.ROUTE_WORD,
        hf_keep=False,
    )
    app.scans = [scan]
    app.selected = 0
    app.remove_hf = True
    app.show("result")
    _settle(app)

    tree = app.result_view._file_tree
    assert tree is not None
    hf_iid = next(
        iid for iid in tree.get_children() if "hf" in tree.item(iid, "tags") or "hf_off" in tree.item(iid, "tags")
    )

    # Selecting / firing <<TreeviewSelect>> must never mutate hf_keep.
    tree.selection_set(hf_iid)
    tree.event_generate("<<TreeviewSelect>>")
    _settle(app)
    assert scan.hf_keep is False

    # Explicit click toggles hf_keep.
    bbox = tree.bbox(hf_iid)
    assert bbox
    tree.event_generate("<Button-1>", x=bbox[0] + 12, y=bbox[1] + bbox[3] // 2)
    _settle(app)
    assert scan.hf_keep is True

    # Explicit <space> with focus on the hf row toggles hf_keep back.
    tree2 = app.result_view._file_tree
    hf_iid2 = next(
        iid for iid in tree2.get_children() if "hf" in tree2.item(iid, "tags") or "hf_off" in tree2.item(iid, "tags")
    )
    tree2.focus_set()
    tree2.focus(hf_iid2)
    tree2.event_generate("<space>")
    _settle(app)
    assert scan.hf_keep is False


# ---------------------------------------------------------------------------
# PERF-02: in-place updates preserve widget identities and yview()
# ---------------------------------------------------------------------------


def test_perf02_in_place_updates_preserve_widgets_and_scroll(gui: App, tmp_path: Path):
    app = gui

    # 1. RulesView.update_list_row
    rules = default_rules() + [_make_wordlist_rule(f"扩展规则_{i}", words=2) for i in range(25)]
    app.ruleset = RuleSet(rules)
    app.show_rules_page("list")
    _settle(app)
    rtree = app.rules_view._rules_tree
    assert rtree is not None
    rtree.yview_moveto(0.6)
    rtree.selection_set("20")
    _settle(app)
    ry_before = rtree.yview()[0]
    assert ry_before > 0.2
    app.toggle_rule(20, False)
    _settle(app)
    assert app.rules_view._rules_tree is rtree
    assert rtree.yview()[0] == pytest.approx(ry_before, abs=0.02)
    assert rtree.selection() == ("20",)

    # 2. MainView.update_rule_toggles
    app.files = [_make_docx(tmp_path / "m.docx")]
    app.file_sizes = ["1 KB"]
    app.file_status = ["pending"]
    app.main_step = 1
    app.running = False
    app.show("main")
    _settle(app)
    rcanvas = app.main_view._rules_canvas
    rbody = app.main_view._rule_list_body
    assert rcanvas is not None and rbody is not None
    rcanvas.yview_moveto(0.5)
    _settle(app)
    my_before = rcanvas.yview()[0]
    app.toggle_rule(0, False)
    _settle(app)
    assert app.main_view._rules_canvas is rcanvas
    assert app.main_view._rule_list_body is rbody
    assert rcanvas.yview()[0] == pytest.approx(my_before, abs=0.02)

    # 3. MainView.update_scan_progress
    app.files = [_make_docx(tmp_path / f"f{i}.docx") for i in range(3)]
    app.file_sizes = ["1 KB"] * 3
    app.file_status = ["running", "pending", "pending"]
    app.running = True
    app.show("main")
    _settle(app)
    ftree = app.main_view._rule_files_tree
    pbar = app.main_view._scan_progress_bar
    assert ftree is not None and pbar is not None
    app.file_status = ["scanned", "running", "pending"]
    assert app.main_view.update_scan_progress() is True
    _settle(app)
    assert app.main_view._rule_files_tree is ftree
    assert app.main_view._scan_progress_bar is pbar
    assert float(pbar.cget("value")) == 1.0
    app.running = False

    # 4. ResultView.update_hit_in_place
    paras = [f"第 {i + 1} 行内容 ABC-2026-001 示例正文。" for i in range(60)]
    hits = [
        LocatedHit(i + 1, "项目号", "ABC-2026-001", f"第 {i + 1} 段", f"p:{i}", start=7, end=19, page=0)
        for i in range(60)
    ]
    app.scans = [FileScan(path=app.files[0], kind=KIND_WORD, hits=hits, paragraphs=paras)]
    app.selected = 0
    app.show("result")
    _settle(app)
    ptext = app.result_view._preview_text
    assert ptext is not None
    ptext.yview_moveto(0.5)
    _settle(app)
    py_before = ptext.yview()[0]
    assert py_before > 0.2
    # Toggle hit 2 -> 1 unchecked changes banner state (0 -> 1); first toggle 20 -> 19 keeps banner hidden
    # Test directly with banner already shown (1 -> 2 unchecked) so in-place path executes.
    app.toggle_hit(hits[0].hit_id)
    app.result_view.refresh()
    _settle(app)
    ptext2 = app.result_view._preview_text
    assert ptext2 is not None
    ptext2.yview_moveto(0.5)
    _settle(app)
    py2 = ptext2.yview()[0]
    app.toggle_hit(hits[20].hit_id)
    assert app.result_view.update_hit_in_place(hits[20].hit_id) is True
    _settle(app)
    assert app.result_view._preview_text is ptext2
    assert ptext2.yview()[0] == pytest.approx(py2, abs=0.02)


# ---------------------------------------------------------------------------
# PERF-03: PDF page cache, scaled photo cache, and overlay-only redraw
# ---------------------------------------------------------------------------


def test_perf03_pdf_cache_photo_cache_and_overlay_redraw(gui: App, tmp_path: Path, monkeypatch):
    app = gui
    pdf = _make_pdf(tmp_path / "cache.pdf", pages=3)
    hit = LocatedHit(1, "二维码", "二维码 #1", "第 1 页", "pdfpage:1", page=0, boxes=[(20, 20, 60, 40)])
    scan = FileScan(path=pdf, kind=KIND_PDF, hits=[hit], pages=[[""], [""], [""]])
    app.scans = [scan]
    app.selected = 0
    app.pdf_page = 0
    app.zoom_mode = "fit"
    app.pdf_preview_mode = "image"

    real_open = fitz.open
    open_calls = 0

    def spy_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(fitz, "open", spy_open)

    app.show("result")
    _settle(app)
    rv = app.result_view
    assert len(rv._pdf_page_cache) >= 1
    opens_after_first = open_calls

    # Repeated zoom switches and hit overlay redraw must NOT re-open the PDF.
    app.zoom_mode = "200%"
    rv.refresh()
    _settle(app)
    canvas = rv._canvas_widget
    assert canvas is not None
    bg_items_before = canvas.find_withtag("bg")
    assert bg_items_before
    assert len(rv._scaled_photo_cache) >= 2
    assert open_calls == opens_after_first

    app.toggle_hit(hit.hit_id)
    assert rv.update_current_hit_in_place(hit.hit_id) is True
    _settle(app)
    assert canvas.find_withtag("bg") == bg_items_before
    assert open_calls == opens_after_first

    app.zoom_mode = "fit"
    rv.refresh()
    _settle(app)
    assert open_calls == opens_after_first


# ---------------------------------------------------------------------------
# PERF-04: borderless _MoreMenuPopup zero table jump & no overlap
# ---------------------------------------------------------------------------


def test_perf04_more_menu_zero_table_jump_and_no_overlap(gui: App):
    app = gui
    app.show_rules_page("list")
    _settle(app)
    rv = app.rules_view
    base = rv._rules_tree.winfo_rooty()
    t0 = time.monotonic()
    rv.post_more_menu()
    _settle(app)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert rv._rules_tree.winfo_rooty() == base
    menu = rv._more_menu
    assert menu is not None and menu.winfo_width() > 20 and menu.winfo_height() > 8
    # Must be an in-window Frame rather than an overrideredirect Toplevel,
    # preventing leaked visible NSWindow ghosts on macOS Tk 9.1.
    assert isinstance(menu, tk.Frame) and not isinstance(menu, tk.Toplevel)
    box = (
        menu.winfo_rootx(),
        menu.winfo_rooty(),
        menu.winfo_rootx() + menu.winfo_width(),
        menu.winfo_rooty() + menu.winfo_height(),
    )
    for rect in rv.heading_rects() + rv.first_row_rects() + rv.action_rects():
        assert not rects_overlap(box, rect)
    menu.unpost()
    _settle(app)
    assert not menu.is_open
    assert not menu.winfo_ismapped()
    assert rv._rules_tree.winfo_rooty() == base
    # Reopen and unpost again to ensure repeated cycles remain clean.
    rv.post_more_menu()
    _settle(app)
    assert menu.is_open and menu.winfo_ismapped()
    assert rv._rules_tree.winfo_rooty() == base
    menu.unpost()
    _settle(app)
    assert not menu.is_open and not menu.winfo_ismapped()


# ---------------------------------------------------------------------------
# UX-01: Excel 200x20 _sheet_grid scrollbars & exact scrollregion
# ---------------------------------------------------------------------------


def test_ux01_excel_200x20_sheet_scrollbars_and_scrollregion(gui: App, tmp_path: Path):
    app = gui
    cells = tuple(
        SheetCellView(column=c, row=r, text=f"R{r}C{c}", formula=False, hidden_row=False, hidden_col=False)
        for r in range(200)
        for c in range(20)
    )
    sheet = SheetView(title="明细", index=0, cells=cells)
    scan = FileScan(path=tmp_path / "big.xlsx", kind="xlsx", hits=[], sheets=[sheet])

    holder = tk.Frame(app.root, width=600, height=320)
    holder.pack_propagate(False)
    holder.pack()
    app.result_view._sheet_grid(holder, scan, sheet, app.fonts)
    _settle(app)
    try:
        canvas = app.result_view._sheet_canvas
        assert canvas is not None
        scrollbars = [w for w in _walk(holder) if isinstance(w, ttk.Scrollbar)]
        orients = {str(sb.cget("orient")) for sb in scrollbars}
        assert orients == {"horizontal", "vertical"}
        assert canvas.cget("xscrollcommand")
        assert canvas.cget("yscrollcommand")

        region = [float(v) for v in str(canvas.cget("scrollregion")).split()]
        assert region == [0.0, 0.0, 8 + 21 * 96 + 8, 8 + 201 * 28 + 8]

        canvas.xview_moveto(0.5)
        canvas.yview_moveto(0.5)
        _settle(app)
        assert canvas.xview()[0] > 0.1
        assert canvas.yview()[0] > 0.1
    finally:
        holder.destroy()


# ---------------------------------------------------------------------------
# UX-02: invalid output blocks Step 2 and Step 2 visibly renders output_error
# ---------------------------------------------------------------------------


def test_ux02_invalid_output_blocks_step2_and_step2_renders_error(gui: App, tmp_path: Path):
    app = gui
    src = _make_docx(tmp_path / "u2.docx")
    bad_out = tmp_path / "not_a_dir.txt"
    bad_out.write_text("file", encoding="utf-8")
    app.files = [src]
    app.file_sizes = ["1 KB"]
    app.file_status = ["pending"]
    app.output_var.set(str(bad_out))

    app.go_rules_step()
    _settle(app)
    assert app.main_step == 0
    assert app.output_error

    # Even if user arrives on Step 2 with an invalid output_dir, Step 2 shows error + back button.
    app.main_step = 1
    app.show("main")
    _settle(app)
    labels = [str(w.cget("text")) for w in _walk(app.main_view.rule_page) if isinstance(w, tk.Label)]
    buttons = [str(w.cget("text")) for w in _walk(app.main_view.rule_page) if isinstance(w, ttk.Button)]
    assert any(app.output_error in text for text in labels)
    assert "返回改输出目录" in buttons


# ---------------------------------------------------------------------------
# UX-03: StepBar naming and rescan warning tooltip
# ---------------------------------------------------------------------------


def test_ux03_step_names_and_rescan_tip(gui: App):
    assert STEP_NAMES[2] == "扫描文件"
    assert step_tip(on_result=True, written=False, target=STEP_SCAN) == MSG_STEP_TIP_RESCAN_LOSE
    assert step_tip(on_result=True, written=True, target=STEP_SCAN) == MSG_STEP_TIP_RESCAN_WRITTEN

    app = gui
    app.screen = "result"
    app.reached = 3
    app.written = False
    bar = StepBar(app.root, app)
    assert bar._tips[STEP_SCAN] == MSG_STEP_TIP_RESCAN_LOSE
    bar.frame.destroy()


# ---------------------------------------------------------------------------
# UX-04: add_files notice, add_library duplicate toast, _lib 已添加 markers
# ---------------------------------------------------------------------------


def test_ux04_add_files_add_library_and_lib_markers(gui: App, tmp_path: Path):
    app = gui
    app.cancelled = True
    unsupported = tmp_path / "slides.pptx"
    unsupported.write_bytes(b"fake")
    app.add_files([unsupported])
    assert app.file_add_notice is not None and app.file_add_notice[0] == "warn"
    assert app.cancelled is True

    valid = _make_docx(tmp_path / "ok.docx")
    app.add_files([valid])
    assert app.file_add_notice is None
    assert app.cancelled is False

    app.add_files([valid])
    assert app.file_add_notice is not None and app.file_add_notice[0] == "info"
    assert "未重复添加" in app.file_add_notice[1]

    # add_library with 0 newly added shows explicit user feedback.
    app.lib_checked = [True if i == 0 else False for i in range(len(common_library()))]
    first_item = common_library()[0]
    if first_item.name not in set(app.ruleset.names()):
        app.ruleset.add_from_library(common_library(), app.lib_checked)
    app.add_library()
    _settle(app)
    assert app.toast is not None
    toast_text = " ".join(str(w.cget("text")) for w in _walk(app.toast) if isinstance(w, tk.Label))
    assert "没有重复添加" in toast_text

    # _lib marks already-added items with "已添加".
    app.show_rules_page("lib")
    _settle(app)
    lib_tree = next(w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Treeview))
    rows = [" ".join(str(v) for v in lib_tree.item(iid, "values")) for iid in lib_tree.get_children()]
    assert any("已添加" in row for row in rows)


# ---------------------------------------------------------------------------
# UX-06: cross-platform _desktop_client_area clamping & compact minsize
# ---------------------------------------------------------------------------


def test_ux06_desktop_client_area_clamps_small_laptop(monkeypatch):
    is_win32 = sys.platform == "win32"

    class _LaptopRoot:
        def winfo_screenwidth(self):
            return 1280

        def winfo_screenheight(self):
            return 720

    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", "darwin")
    assert _desktop_client_area(_LaptopRoot()) == (1280, 640, 0, 25)
    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", "linux")
    assert _desktop_client_area(_LaptopRoot()) == (1280, 640, 0, 0)

    monkeypatch.setattr("doc_redactor.gui.app._desktop_client_area", lambda _r: (1100, 600, 0, 25))
    if is_win32 and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        return
    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    try:
        App(root, dnd, shoot=True)
        root.update_idletasks()
        assert int(root.minsize()[0]) <= 960
        assert int(root.minsize()[1]) <= 600
        assert root.geometry().startswith("1100x600+")
    finally:
        try:
            root.destroy()
        except Exception:
            pass
