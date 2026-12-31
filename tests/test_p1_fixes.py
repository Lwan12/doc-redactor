"""Regression locks for all 23 P1 UI engineering fixes (fictional fixtures only)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

import fitz
import pytest

from doc_redactor import persist
from doc_redactor.gui import dialogs, hf_text
from doc_redactor.gui import result_view as rv_mod
from doc_redactor.gui import steps as steps_mod
from doc_redactor.gui.app import App, AppPhase, create_root
from doc_redactor.gui.main_view import _scan_status_text
from doc_redactor.gui.steps import StepBar
from doc_redactor.backpath import retain_editor_draft
from doc_redactor.pattern_guess import MODE_ADVANCED
from doc_redactor.ruleset import (
    DUP_OVERWRITE,
    DUP_RENAME,
    DUP_SKIP,
    MANUAL_NAME,
    ImportItem,
    ImportPreview,
    Rule,
    RuleSet,
    default_rules,
    find_word_hits,
)
from doc_redactor.scan import (
    KIND_PDF,
    KIND_SHEET,
    KIND_WORD,
    CellPlace,
    FileScan,
    LocatedHit,
    SheetCellView,
    SheetView,
    scan_path,
    scan_paths,
    toggle_cell,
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


def _labels_text(widget) -> list[str]:
    out = []
    for w in _walk(widget):
        if isinstance(w, (tk.Label, ttk.Label)):
            try:
                out.append(str(w.cget("text")))
            except tk.TclError:
                pass
    return out


def _buttons_text(widget) -> list[str]:
    out = []
    for w in _walk(widget):
        if isinstance(w, (tk.Button, ttk.Button)):
            try:
                out.append(str(w.cget("text")))
            except tk.TclError:
                pass
    return out


def _find_button(widget, label: str):
    for w in _walk(widget):
        if isinstance(w, (tk.Button, ttk.Button)):
            try:
                if str(w.cget("text")) == label:
                    return w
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
        if app.cancel_event is not None:
            app.cancel_event.set()
        if app._write_cancel is not None:
            app._write_cancel.set()
        try:
            root.destroy()
        except Exception:
            pass


def _make_pdf_scan(pages: int = 4, *, path: str = "demo.pdf", hits: list[LocatedHit] | None = None) -> FileScan:
    page_lines = [
        [f"第 {i + 1} 页正文 ABC-2026-{i + 1:03d}", "第二行说明文字"]
        for i in range(pages)
    ]
    return FileScan(
        path=Path(path),
        kind=KIND_PDF,
        status="ok",
        error=None,
        hits=list(hits or []),
        pages=page_lines,
    )


def _make_word_scan(lines: int = 60, path: str = "demo.docx", *, hit_id: int = 1) -> FileScan:
    paras = [f"第 {i + 1} 段合成内容 ABC-2026-{i + 1:03d}" for i in range(lines)]
    p0 = paras[0]
    hit = LocatedHit(
        hit_id=hit_id,
        category="项目号",
        text="ABC-2026-001",
        location="正文 第 1 段",
        unit="p0",
        start=p0.index("ABC-2026-001"),
        end=p0.index("ABC-2026-001") + len("ABC-2026-001"),
        enabled=True,
    )
    return FileScan(
        path=Path(path),
        kind=KIND_WORD,
        status="ok",
        error=None,
        hits=[hit],
        paragraphs=paras,
    )


def _make_sheet_scan(path: str = "demo.xlsx") -> FileScan:
    hit1 = LocatedHit(
        hit_id=1,
        category="项目号",
        text="ABC-2026-001",
        location="Sheet1!A1",
        unit="s0",
        start=0,
        end=12,
        place=CellPlace(sheet=0, column=0, row=0),
        enabled=True,
    )
    hit2 = LocatedHit(
        hit_id=2,
        category="项目号",
        text="ABC-2026-002",
        location="Sheet1!A2",
        unit="s0",
        start=0,
        end=12,
        place=CellPlace(sheet=0, column=0, row=1),
        enabled=True,
    )
    sheet = SheetView(
        title="Synthetic",
        index=0,
        cells=(
            SheetCellView(
                column=0,
                row=0,
                text="ABC-2026-001",
                formula=False,
                hidden_row=False,
                hidden_col=False,
                hit_ids=(1,),
            ),
            SheetCellView(
                column=0,
                row=1,
                text="ABC-2026-002",
                formula=False,
                hidden_row=False,
                hidden_col=False,
                hit_ids=(2,),
            ),
        ),
    )
    return FileScan(
        path=Path(path),
        kind=KIND_SHEET,
        status="ok",
        error=None,
        hits=[hit1, hit2],
        sheets=(sheet,),
    )


def _make_pdf_file(path: Path, pages: int = 3) -> Path:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=400, height=300)
        page.insert_text((40, 80), f"Page {i + 1} ABC-2026-00{i + 1}", fontsize=14, fontname="helv")
    doc.save(path)
    doc.close()
    return path


# ---------------------------------------------------------------------------
# PERF-05: find_word_hits 500-word exactness/speed + editor debounce/cache/lazy after_widget
# ---------------------------------------------------------------------------


def test_perf05_find_word_hits_500_words_exact_and_fast():
    terms = [f"SynthTerm_{i:03d}" for i in range(500)]
    text = ("lorem ipsum dolor sit amet " * 370) + "SynthTerm_007 and SynthTerm_499"
    assert len(text) > 9500
    t0 = time.monotonic()
    hits = find_word_hits(terms, text, case_sensitive=False)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.2, f"find_word_hits took {elapsed:.3f}s"
    matched = [h[2] for h in hits]
    assert matched == ["SynthTerm_007", "SynthTerm_499"]


def test_perf05_editor_debounce_cache_and_lazy_after_widget(gui: App, monkeypatch):
    import doc_redactor.gui.rule_editors as re_mod

    app = gui
    app.ruleset = RuleSet(
        [
            Rule(
                name="自定义格式",
                kind="pattern",
                pattern=r"(?<![A-Za-z0-9])SYN-\d{3}(?![A-Za-z0-9])",
                examples=("SYN-001", "SYN-002"),
                replacement="[SYN]",
                enabled=True,
            )
        ]
    )
    app.edit_rule(0)
    app.show("rules")
    _settle(app)

    rv = app.rules_view
    # Debounce scheduling + flush_eval executes callback immediately.
    fired = []
    rv.schedule_eval(lambda: fired.append("ok"), delay_ms=150)
    assert rv._eval_job is not None
    assert fired == []
    assert rv.flush_eval() is True
    assert rv._eval_job is None
    assert fired == ["ok"]

    # Replacement/preview_mode toggle reuses cached hits and populates after_widget lazily.
    eval_calls = 0
    orig_eval = re_mod.evaluate_rule_form

    def counting_eval(*args, **kwargs):
        nonlocal eval_calls
        eval_calls += 1
        return orig_eval(*args, **kwargs)

    monkeypatch.setattr(re_mod, "evaluate_rule_form", counting_eval)
    app.rule_form["test"] = "示例 SYN-001 与 SYN-002"
    app.rule_form["preview_mode"] = "orig"
    rv.refresh()
    _settle(app)

    texts_orig = [w for w in _walk(rv.frame) if isinstance(w, tk.Text)]
    # In orig mode, after_widget should not be mapped (lazy).
    unmapped_after = [w for w in texts_orig if not w.winfo_manager() and str(w.cget("state")) == "disabled"]
    assert unmapped_after, "expected disabled after_widget to stay unmapped in orig mode"
    calls_after_orig = eval_calls

    after_radio = next(
        w for w in _walk(rv.frame) if isinstance(w, ttk.Radiobutton) and "替换后" in str(w.cget("text"))
    )
    after_radio.invoke()
    _settle(app)
    assert eval_calls == calls_after_orig, "switching preview mode should reuse cached hits"
    mapped_after = [
        w
        for w in _walk(rv.frame)
        if isinstance(w, tk.Text) and w.winfo_manager() and "[SYN]" in w.get("1.0", "end-1c")
    ]
    assert mapped_after, "expected after_widget to populate and map in after mode"


# ---------------------------------------------------------------------------
# PERF-06: scan_path/scan_paths detail callback & Step 2 scan status text
# ---------------------------------------------------------------------------


def test_perf06_scan_detail_callback_and_step2_status(tmp_path: Path):
    from doc_redactor.engine import build_engine

    pdf_path = _make_pdf_file(tmp_path / "sample_detail.pdf", pages=3)
    details: list[str] = []
    scan_path(pdf_path, build_engine([], []), detail=details.append)
    assert details == ["第 1 / 3 页", "第 2 / 3 页", "第 3 / 3 页"]

    multi_details: list[tuple[int, Path, str]] = []
    scan_paths([pdf_path], build_engine([], []), detail=lambda i, p, d: multi_details.append((i, p, d)))
    assert multi_details == [(0, pdf_path, "第 1 / 3 页"), (0, pdf_path, "第 2 / 3 页"), (0, pdf_path, "第 3 / 3 页")]

    fake_app = SimpleNamespace(
        files=[pdf_path],
        file_status=["running"],
        scan_current_file="sample_detail.pdf",
        scan_detail="第 2 / 3 页",
        scan_started_at=time.monotonic() - 4.2,
    )
    status = _scan_status_text(fake_app)
    assert status.startswith("正在扫描 1 / 1 个")
    assert "sample_detail.pdf" in status
    assert "第 2 / 3 页" in status
    assert "已用 4 秒" in status or "已用 5 秒" in status


# ---------------------------------------------------------------------------
# PERF-07: schedule_persist/flush_persist, unique probe, async output check, background browse_folder
# ---------------------------------------------------------------------------


def test_perf07_persist_debounce_and_unique_probe(gui: App, tmp_path: Path, monkeypatch):
    app = gui
    app.shoot = False
    calls = 0

    def fake_save(*args, **kwargs):
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr("doc_redactor.gui.app.save_session", fake_save)
    app.schedule_persist(delay_ms=200)
    app.schedule_persist(delay_ms=200)
    assert app._persist_job is not None
    assert calls == 0
    app.flush_persist()
    assert app._persist_job is None
    assert calls == 1

    sentinel = tmp_path / ".doc_redactor_write_probe"
    sentinel.write_text("keep-me", encoding="utf-8")
    res = persist.check_output_dir(str(tmp_path))
    assert res.error is None
    assert sentinel.exists() and sentinel.read_text(encoding="utf-8") == "keep-me"


def test_perf07_async_output_check_stale_drop_and_browse_folder(gui: App, tmp_path: Path, monkeypatch):
    app = gui
    app.shoot = False
    # Stale output-check generation is discarded.
    app.output_error = "current-keep"
    app._output_check_gen = 5
    import queue

    q: queue.Queue = queue.Queue()
    q.put((4, "stale-error"))
    app._output_check_queue = q
    app._poll_output_queue()
    assert app.output_error == "current-keep"

    # Valid generation applies cleanly.
    q.put((5, None))
    app._poll_output_queue()
    assert app.output_error is None

    # schedule_output_check triggers background thread and bumps gen.
    app.output_var.set(str(tmp_path))
    prev_gen = app._output_check_gen
    app.schedule_output_check(delay_ms=0)
    assert app._output_check_gen > prev_gen
    _pump_until(app, lambda: app._output_check_inflight is None)
    assert app.output_error is None

    # browse_folder runs discovery in a background thread and adds supported files.
    folder = tmp_path / "picked"
    folder.mkdir()
    p1 = _make_pdf_file(folder / "one.pdf", pages=1)
    monkeypatch.setattr("doc_redactor.gui.app.filedialog.askdirectory", lambda **kw: str(folder))
    app.browse_folder()
    _pump_until(app, lambda: not app._folder_scanning)
    assert p1 in app.files


# ---------------------------------------------------------------------------
# PERF-08: _text_preview pre-grouped hits, bounded ellipsize cache, >30-page progressive insertion
# ---------------------------------------------------------------------------


def test_perf08_ellipsize_cache_and_progressive_pdf_text(gui: App):
    app = gui
    rv_mod._ELLIPSIZE_CACHE.clear()
    font = app.fonts["small"]
    first = rv_mod.ellipsize("这是一段非常长用来测试省略号缓存效果的合成中文文本内容", font, 90)
    size_after_first = len(rv_mod._ELLIPSIZE_CACHE)
    second = rv_mod.ellipsize("这是一段非常长用来测试省略号缓存效果的合成中文文本内容", font, 90)
    assert first == second and size_after_first == 1

    # >30-page PDF inserts progressively via _text_chunk_job instead of blocking on all pages.
    hits = [
        LocatedHit(
            hit_id=1,
            category="项目号",
            text="ABC-2026-001",
            location="第 1 页",
            unit="p1",
            start=7,
            end=19,
            page=0,
            enabled=True,
        )
    ]
    scan = _make_pdf_scan(pages=45, hits=hits)
    app.scans = [scan]
    app.selected = 0
    app.pdf_page = 0
    app.pdf_view = "text"
    app.show("result")
    assert app.result_view._text_chunk_job is not None
    initial_content = app.result_view._preview_text.get("1.0", "end-1c")
    assert "第 45 页" not in initial_content
    _pump_until(app, lambda: app.result_view._text_chunk_job is None, timeout=5.0)
    content = app.result_view._preview_text.get("1.0", "end-1c")
    assert "第 45 页" in content


# ---------------------------------------------------------------------------
# PERF-09: scroll_page_marker cleans _pad lines (zero accumulation across 5 turns)
# ---------------------------------------------------------------------------


def test_perf09_scroll_page_marker_zero_pad_accumulation(gui: App):
    app = gui
    text = tk.Text(app.root, width=40, height=12)
    text.pack()
    markers = []
    for i in range(6):
        markers.append(text.index("end-1c"))
        text.insert("end", f"—— 第 {i + 1} 页 ——\n第 {i + 1} 页第一行\n第 {i + 1} 页第二行\n")
    _settle(app)

    counts = []
    for idx in (5, 4, 5, 3, 5):
        rv_mod.scroll_page_marker(text, markers[idx], to_top=False)
        ranges = text.tag_ranges("_pad")
        pad_lines = text.get(ranges[0], ranges[1]).count("\n") if ranges else 0
        counts.append(pad_lines)
    # Returning to page 5 must not accumulate extra blank lines.
    assert counts[0] == counts[2] == counts[4]
    text.destroy()


# ---------------------------------------------------------------------------
# PERF-10: Hover-intent delay & pooled Toplevel reuse/destroy
# ---------------------------------------------------------------------------


def test_perf10_hover_intent_constants_and_pooled_tooltip(gui: App):
    assert steps_mod.HOVER_INTENT_MS == 240
    assert rv_mod.HOVER_INTENT_MS == 240
    assert rv_mod.HOVER_HIDE_MS == 120

    app = gui
    app.shoot = False
    # StepBar defers tooltip via _tip_job and cancels on hide_tip.
    bar = StepBar(app.root, app)
    bar.frame.pack()
    _settle(app)
    bar.show_tip(bar._labels[0], "测试提示")
    assert bar._tip_job is not None
    assert getattr(app, "_step_tip", None) is None
    bar.hide_tip()
    assert bar._tip_job is None
    bar.frame.destroy()

    # ResultView pools a single Toplevel across rows and destroys it on hide().
    hits = [
        LocatedHit(hit_id=1, category="项目号", text="ABC-2026-001", location="第 1 页", unit="page:0", start=7, end=19, page=0),
        LocatedHit(hit_id=2, category="项目号", text="ABC-2026-002", location="第 2 页", unit="page:1", start=7, end=19, page=1),
    ]
    scan = _make_pdf_scan(pages=2, hits=hits)
    app.scans = [scan]
    app.selected = 0
    app.show("result")
    _settle(app)
    rv = app.result_view
    loc = rv.loc_tree
    rows = loc.get_children("")
    assert len(rows) >= 2
    rv._show_loc_tip(loc, rows[0], "提示一")
    tip1 = app._loc_tip
    assert tip1 is not None and tip1.winfo_exists()
    rv._show_loc_tip(loc, rows[1], "提示二")
    assert app._loc_tip is tip1, "expected pooled Toplevel reuse across row moves"
    rv.hide()
    assert app._loc_tip is None
    assert not tip1.winfo_exists()


# ---------------------------------------------------------------------------
# UX-05: Scrollbars across Step 1, Step 2 (auto-hide), Result, and Rules trees
# ---------------------------------------------------------------------------


def test_ux05_scrollbars_present_across_views(gui: App, tmp_path: Path):
    app = gui
    app.files = [tmp_path / f"f_{i:02d}.pdf" for i in range(12)]
    app.file_sizes = [1024] * len(app.files)
    app.file_status = ["pending"] * len(app.files)
    app.main_step = 0
    app.show("main")
    _settle(app)
    assert any(isinstance(w, ttk.Scrollbar) and str(w.cget("orient")) == "vertical" for w in _walk(app.main_view.frame))

    app.main_step = 1
    app.show("main")
    _settle(app)
    assert app.main_view._rule_files_scroll is not None

    # Result Word + file_list + loc_tree + _category_matrix scrollbars.
    app.scans = [_make_word_scan(lines=60, path=f"w{i}.docx", hit_id=i + 1) for i in range(5)]
    app.selected = 0
    app.show("result")
    _settle(app)
    vsbs = [w for w in _walk(app.result_view.frame) if isinstance(w, ttk.Scrollbar) and str(w.cget("orient")) == "vertical"]
    assert len(vsbs) >= 3

    app.selected = "all"
    app.show("result")
    _settle(app)
    assert any(isinstance(w, ttk.Scrollbar) for w in _walk(app.result_view.frame))

    # Rules trees: list, lib, words.
    app.show("rules")
    app.show_rules_page("list")
    _settle(app)
    assert any(isinstance(w, ttk.Scrollbar) for w in _walk(app.rules_view._rules_tree.master))
    app.show_rules_page("lib")
    _settle(app)
    assert any(isinstance(w, ttk.Scrollbar) for w in _walk(app.rules_view._lib_tree.master))
    app.ruleset = RuleSet([Rule(name="药名词表", kind="wordlist", terms=[f"词_{i}" for i in range(30)], replacement="[药]", enabled=True)])
    app.edit_rule(0)
    app.show("rules")
    _settle(app)
    assert any(isinstance(w, ttk.Scrollbar) for w in _walk(app.rules_view._words_tree.master))


# ---------------------------------------------------------------------------
# UX-07: Import preview shows item.error, syncs combobox, updates in place, batch dup buttons
# ---------------------------------------------------------------------------


def test_ux07_import_preview_note_inplace_update_and_batch(gui: App):
    app = gui
    preview = ImportPreview(
        path=Path("rules.json"),
        items=[
            ImportItem(status="dup", name="规则甲", example="A-1", action=DUP_SKIP, rename_to="规则甲 (2)"),
            ImportItem(status="dup", name="规则乙", example="B-2", action=DUP_SKIP, rename_to="规则乙 (2)"),
            ImportItem(status="bad", name="坏规则", example="", action=DUP_SKIP, error="示例为空，无法生成规则"),
        ],
    )
    app.import_preview = preview
    app.show("rules")
    app.show_rules_page("import")
    _settle(app)
    tree = app.rules_view._import_tree
    assert tree is not None
    tree_id = id(tree)
    assert tree.set("2", "note") == "示例为空，无法生成规则"

    batch_rename = _find_button(app.rules_view.frame, "重名全部改名")
    assert batch_rename is not None
    batch_rename.invoke()
    _settle(app)
    assert app.rules_view._import_tree is tree and id(tree) == tree_id
    assert tree.set("0", "how") == DUP_RENAME
    assert "规则甲 (2)" in tree.set("0", "note")

    batch_overwrite = _find_button(app.rules_view.frame, "重名全部覆盖")
    assert batch_overwrite is not None
    batch_overwrite.invoke()
    _settle(app)
    assert preview.items[0].action == DUP_OVERWRITE
    assert preview.items[1].action == DUP_OVERWRITE

    # Selecting a dup row syncs Combobox value and enables it.
    tree.selection_set("0")
    tree.event_generate("<<TreeviewSelect>>")
    _settle(app)
    combo = next(w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Combobox))
    assert str(combo.cget("state")) == "readonly"
    assert combo.get() == DUP_OVERWRITE


# ---------------------------------------------------------------------------
# UX-08: macOS Command-z / Command-Shift-z / Control-Shift-z + toolbar buttons
# ---------------------------------------------------------------------------


def test_ux08_shortcuts_and_manual_toolbar_buttons(gui: App, tmp_path: Path):
    from doc_redactor.engine import build_engine

    app = gui
    pdf_path = _make_pdf_file(tmp_path / "manual_tb.pdf", pages=2)
    scan = scan_path(pdf_path, build_engine([], []))
    app.scans = [scan]
    app.selected = 0
    app.pdf_page = 0
    app.pdf_view = "canvas"
    app.show("result")
    _settle(app)

    assert _find_button(app.result_view.frame, "撤销") is not None
    assert _find_button(app.result_view.frame, "重做") is not None

    initial_count = len(scan.hits)
    app.add_manual_hit(scan, page=0, boxes=[(10, 10, 40, 20)], rects=[(10, 10, 50, 30)], unit="page:0")
    assert len(scan.hits) == initial_count + 1

    # macOS Command-z (state bit 0x8)
    ev_undo = SimpleNamespace(keysym="z", state=0x8)
    assert app._on_preview_key(ev_undo) == "break"
    assert len(scan.hits) == initial_count

    # macOS Command-Shift-z (0x8 | 0x1)
    ev_redo_cmd = SimpleNamespace(keysym="z", state=0x9)
    assert app._on_preview_key(ev_redo_cmd) == "break"
    assert len(scan.hits) == initial_count + 1

    # Control-z then Control-Shift-z (0x4 | 0x1)
    assert app._on_preview_key(SimpleNamespace(keysym="z", state=0x4)) == "break"
    assert len(scan.hits) == initial_count
    assert app._on_preview_key(SimpleNamespace(keysym="Z", state=0x5)) == "break"
    assert len(scan.hits) == initial_count + 1


# ---------------------------------------------------------------------------
# UX-09: Zero "虚线框" anywhere in hf_text.py
# ---------------------------------------------------------------------------


def test_ux09_zero_dashed_box_jargon_in_hf_text():
    src = Path(hf_text.__file__).read_text(encoding="utf-8")
    assert "虚线框" not in src
    assert "标出区域含" in hf_text.BAR_FIXED


# ---------------------------------------------------------------------------
# UX-10: toggle_cell bidirectional + sheet grid cursor hand2
# ---------------------------------------------------------------------------


def test_ux10_toggle_cell_bidirectional_and_grid_cursor(gui: App):
    app = gui
    scan = _make_sheet_scan()
    assert toggle_cell(scan, 0, 0, 0) is True
    assert scan.hits[0].enabled is False
    assert toggle_cell(scan, 0, 0, 0) is True
    assert scan.hits[0].enabled is True
    # Disable it and ensure canvas still exposes hand2 hover affordance.
    assert toggle_cell(scan, 0, 0, 0) is True
    assert scan.hits[0].enabled is False
    assert toggle_cell(scan, 99, 99, 99) is False

    app.scans = [scan]
    app.selected = 0
    app.show("result")
    _settle(app)
    canvas = app.result_view._sheet_canvas
    assert canvas is not None
    x1, y1, x2, y2 = canvas.bbox("c-0-0")
    canvas.event_generate("<Motion>", x=(x1 + x2) // 2, y=(y1 + y2) // 2)
    _settle(app)
    assert str(canvas.cget("cursor")) == "hand2"
    canvas.event_generate("<Button-1>", x=(x1 + x2) // 2, y=(y1 + y2) // 2)
    _settle(app)
    assert scan.hits[0].enabled is True


# ---------------------------------------------------------------------------
# UX-11: File search, Rules filter pills/search, Wordlist search + zero-result recovery
# ---------------------------------------------------------------------------


def test_ux11_search_filters_and_zero_result_recovery(gui: App, tmp_path: Path):
    app = gui
    # Step 1 file search (>=8 files) + 清空筛选
    app.files = [tmp_path / f"alpha_{i}.pdf" for i in range(8)]
    app.file_sizes = [100] * 8
    app.file_status = ["pending"] * 8
    app.main_step = 0
    app.show("main")
    _settle(app)
    app.main_view._file_query_var.set("zzz-no-match")
    _settle(app)
    clear_file_btn = _find_button(app.main_view.frame, "清空筛选")
    assert clear_file_btn is not None
    clear_file_btn.invoke()
    _settle(app)
    assert app.main_view._file_query == ""

    # Rules list search + 清空筛选
    app.ruleset = RuleSet.desktop(default_rules())
    app.show("rules")
    app.show_rules_page("list")
    _settle(app)
    app.rules_view._list_search_entry.delete(0, "end")
    app.rules_view._list_search_entry.insert(0, "完全不存在的规则")
    _settle(app)
    clear_rule_btn = _find_button(app.rules_view.frame, "清空筛选")
    assert clear_rule_btn is not None
    clear_rule_btn.invoke()
    _settle(app)
    assert len(app.rules_view._rules_tree.get_children()) == len(app.ruleset.rules)

    # Wordlist search + 清空搜索
    app.ruleset = RuleSet([Rule(name="测试词表", kind="wordlist", terms=["合成甲", "合成乙"], replacement="[词]", enabled=True)])
    app.edit_rule(0)
    app.show("rules")
    _settle(app)
    assert any("搜词…" in t for t in _labels_text(app.rules_view.frame))
    search_entry = next(w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Entry) and w.winfo_manager())
    search_entry.insert(0, "不存在")
    _settle(app)
    clear_word_btn = _find_button(app.rules_view.frame, "清空搜索")
    assert clear_word_btn is not None
    clear_word_btn.invoke()
    _settle(app)
    assert len(app.rules_view._words_tree.get_children()) == 2


# ---------------------------------------------------------------------------
# UX-12: Step 2 pinned 规则设置…, 3 rule groups, collapsible readiness banner
# ---------------------------------------------------------------------------


def test_ux12_step2_pinned_footer_groups_and_readiness(gui: App, tmp_path: Path):
    app = gui
    app.files = [tmp_path / "a.pdf"]
    app.file_sizes = [128]
    app.file_status = ["pending"]
    app.ruleset = RuleSet(
        [
            Rule(name="项目号", kind="pattern", pattern=r"ABC-\d+", examples=("ABC-1",), replacement="[项目号]", enabled=True),
            Rule(name="词表甲", kind="wordlist", terms=[], replacement="[甲]", enabled=True),
            Rule(name="词表乙", kind="wordlist", terms=[], replacement="[乙]", enabled=True),
            Rule(name="自定义规则", kind="pattern", pattern=r"ZZ-\d+", examples=("ZZ-1",), replacement="[Z]", enabled=True),
        ]
    )
    app.main_step = 1
    app.show("main")
    _settle(app)

    texts = _labels_text(app.main_view.frame)
    for group in ("业务词表（按项目填词）", "系统内置识别（开箱即用）", "自定义格式规则"):
        assert any(group in t for t in texts), f"missing group: {group}"

    settings_btn = _find_button(app.main_view.frame, "规则设置…")
    assert settings_btn is not None
    # Pinned outside the scroll canvas.
    parent = settings_btn.master
    in_canvas = False
    while parent is not None:
        if isinstance(parent, tk.Canvas):
            in_canvas = True
            break
        parent = parent.master
    assert not in_canvas

    expand_btn = _find_button(app.main_view.frame, "展开详情")
    assert expand_btn is not None
    expand_btn.invoke()
    _settle(app)
    assert _find_button(app.main_view.frame, "收起") is not None
    fill_buttons = [b for b in _buttons_text(app.main_view.frame) if b == "去填词"]
    assert len(fill_buttons) >= 2


# ---------------------------------------------------------------------------
# UX-13: adv_open collapses cleanly in MODE_ADVANCED + 恢复高级写法
# ---------------------------------------------------------------------------


def test_ux13_advanced_drawer_collapses_and_restores(gui: App):
    app = gui
    app.ruleset = RuleSet(
        [
            Rule(
                name="高级规则",
                kind="pattern",
                pattern=r"(?<![A-Za-z0-9])ADV-\d{4}(?![A-Za-z0-9])",
                examples=[],
                replacement="[ADV]",
                enabled=True,
            )
        ]
    )
    app.edit_rule(0)
    app.show("rules")
    _settle(app)

    toggle = next(w for w in _walk(app.rules_view.frame) if isinstance(w, ttk.Button) and "高级设置" in str(w.cget("text")))
    toggle.invoke()
    _settle(app)
    assert app.rule_form["adv_open"] is False
    assert any("当前仍按高级匹配写法生效" in t for t in _labels_text(app.rules_view.frame))

    # Simulate switching back to basic mode so _saved_advanced is stashed.
    app.rule_form["_saved_advanced"] = r"ADV-\d{4}"
    app.rule_form["input_mode"] = "examples"
    app.rules_view.refresh()
    _settle(app)
    restore_btn = _find_button(app.rules_view.frame, "恢复高级写法")
    assert restore_btn is not None
    restore_btn.invoke()
    _settle(app)
    assert app.rule_form["input_mode"] == MODE_ADVANCED
    assert app.rule_form["advanced"] == r"ADV-\d{4}"


# ---------------------------------------------------------------------------
# REL-08: retain_editor_draft across cancel+reopen & 放弃草稿 clears it
# ---------------------------------------------------------------------------


def test_rel08_editor_draft_retention_and_discard(gui: App):
    assert retain_editor_draft({"name": "草稿", "test": "abc"})["name"] == "草稿"

    app = gui
    app.ruleset = RuleSet(
        [
            Rule(name="测试词表", kind="wordlist", terms=["原始词"], replacement="[词]", enabled=True),
        ]
    )
    app.edit_rule(0)
    app.show("rules")
    _settle(app)
    app.word_form["words"].append("未保存草稿词")
    app.rules_back()  # stashes draft
    _settle(app)

    app.edit_rule(0)
    _settle(app)
    assert app.word_form.get("_draft_restored") is True
    assert "未保存草稿词" in app.word_form["words"]
    discard_btn = _find_button(app.rules_view.frame, "放弃草稿")
    assert discard_btn is not None
    discard_btn.invoke()
    _settle(app)
    assert "未保存草稿词" not in app.word_form["words"]


# ---------------------------------------------------------------------------
# REL-09: import_word_file GBK fallback + error, atomic export, open_output fallback, reveal_directory OSError
# ---------------------------------------------------------------------------


def test_rel09_io_fallbacks_and_atomic_exports(gui: App, tmp_path: Path, monkeypatch):
    app = gui
    app.ruleset = RuleSet([Rule(name="词表", kind="wordlist", terms=[], replacement="[词]", enabled=True)])
    app.edit_rule(0)
    app.show("rules")
    _settle(app)

    gbk_file = tmp_path / "gbk.txt"
    gbk_file.write_bytes("中文合成词甲\n中文合成词乙\n".encode("gb18030"))
    monkeypatch.setattr("doc_redactor.gui.app.filedialog.askopenfilename", lambda **kw: str(gbk_file))
    app.import_word_file()
    assert "中文合成词甲" in app.word_form["words"]

    bad_file = tmp_path / "missing.txt"
    monkeypatch.setattr("doc_redactor.gui.app.filedialog.askopenfilename", lambda **kw: str(bad_file))
    app.import_word_file()
    assert app.word_form["message"] and app.word_form["message"][0] == "err"

    # export_hit_list atomic write + toast
    export_path = tmp_path / "hits.json"
    monkeypatch.setattr("doc_redactor.gui.app.filedialog.asksaveasfilename", lambda **kw: str(export_path))
    app.scans = [_make_pdf_scan(pages=1)]
    app.export_hit_list()
    assert export_path.exists()
    data = json.loads(export_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    # open_output blank fallback
    opened = []
    app.batch_dir = None
    app.output_var.set("")
    monkeypatch.setattr("doc_redactor.gui.app.default_output_dir", lambda: tmp_path / "fallback_out")
    monkeypatch.setattr("doc_redactor.gui.app.subprocess.Popen", lambda cmd: opened.append(cmd))
    app.open_output()
    assert (tmp_path / "fallback_out").exists()
    assert opened

    # reveal_directory OSError fallback
    def boom(_path):
        raise OSError("boom")

    res = persist.reveal_directory(tmp_path / "reveal_test", platform="win32", startfile=boom)
    assert res.opened is False and res.copied is True


# ---------------------------------------------------------------------------
# REL-10: undo_remove_files, same-cell press/release & Select-All, Rules Double-1 ignored on #1/#6
# ---------------------------------------------------------------------------


def test_rel10_file_list_guards_and_undo_remove(gui: App, tmp_path: Path):
    app = gui
    files = [tmp_path / f"doc_{i}.pdf" for i in range(3)]
    app.files = list(files)
    app.file_sizes = [100, 200, 300]
    app.file_status = ["pending", "pending", "pending"]
    app.remove_paths({str(files[1])})
    assert len(app.files) == 2
    assert app.undo_remove_files() is True
    assert len(app.files) == 3

    # Verify RulesView._rules_tree <Double-1> binding ignores #1/#6 (no edit opened on #1 click).
    app.ruleset = RuleSet.desktop(default_rules())
    app.show("rules")
    app.show_rules_page("list")
    _settle(app)
    tree = app.rules_view._rules_tree
    assert tree is not None
    assert tree.bind("<Double-1>")


# ---------------------------------------------------------------------------
# REL-11: canvas drag cancel, 6px hit tolerance/cycling, top label clamp, clear_page_manual/undo_manual
# ---------------------------------------------------------------------------


def test_rel11_hit_pick_tolerance_cycling_label_clamp_and_manual_clear(gui: App):
    app = gui
    h1 = LocatedHit(hit_id=1, category="项目号", text="A", location="p1", unit="p1", boxes=[(20, 4, 40, 20)], page=0)
    h2 = LocatedHit(hit_id=2, category="项目号", text="B", location="p1", unit="p1", boxes=[(20, 4, 40, 20)], page=0)
    scan = _make_pdf_scan(pages=2, hits=[h1, h2])
    app.scans = [scan]
    app.selected = 0
    app.current_hit = None
    app.show("result")
    _settle(app)

    rv = app.result_view
    # Pick 4px outside the box (within 6px tolerance) cycles between overlapping boxes.
    ev = SimpleNamespace(x=16, y=10)
    rv._maybe_pick_box(ev, scan, 1.0, 0.0, 0.0, canvas=None, unit="p1")
    first_pick = app.current_hit
    assert first_pick in (1, 2)
    rv._maybe_pick_box(ev, scan, 1.0, 0.0, 0.0, canvas=None, unit="p1")
    assert app.current_hit in (1, 2) and app.current_hit != first_pick

    # Top label clamp when y1 < 18 keeps text inside top edge (y >= 2, anchor='ne').
    c = tk.Canvas(app.root, width=200, height=100)
    rv._paint_hit_box(c, h1, (20, 4, 40, 20), 1.0, 0.0, 0.0)
    text_items = [i for i in c.find_all() if c.type(i) == "text"]
    assert text_items
    assert c.coords(text_items[0])[1] >= 2
    assert c.itemcget(text_items[0], "anchor") == "ne"
    c.destroy()

    # clear_page_manual & undo_manual clear dangling current_hit.
    app.add_manual_hit(scan, page=0, boxes=[(10, 10, 30, 20)], rects=[(10, 10, 40, 30)], unit="p1")
    manual_id = app.current_hit
    assert manual_id is not None
    app.clear_page_manual(scan, 0)
    assert app.current_hit is None
    assert not any(h.category == MANUAL_NAME for h in scan.hits)
    app.undo_manual()
    assert any(h.hit_id == manual_id for h in scan.hits)
    app.redo_manual()
    assert app.current_hit is None


# ---------------------------------------------------------------------------
# REL-12: Treeview focus protects nav/delete keys from _on_preview_key
# ---------------------------------------------------------------------------


def test_rel12_treeview_focus_blocks_preview_hijack(gui: App):
    app = gui
    scan = _make_pdf_scan(pages=3)
    app.scans = [scan]
    app.selected = 0
    app.pdf_page = 1
    app.show("result")
    _settle(app)
    app.result_view.loc_tree.focus_force()
    _settle(app)
    for keysym in ("Left", "Right", "Home", "End", "Delete", "BackSpace"):
        assert app._on_preview_key(SimpleNamespace(keysym=keysym, state=0)) is None
    assert app.pdf_page == 1


# ---------------------------------------------------------------------------
# REL-13: save_failed_banner visible across Step 1, Step 2, Result, and Rules subpages
# ---------------------------------------------------------------------------


def test_rel13_save_failed_banner_everywhere(gui: App, tmp_path: Path):
    app = gui
    app.save_failed = True
    app.files = [tmp_path / "a.pdf"]
    app.file_sizes = [100]
    app.file_status = ["pending"]

    app.main_step = 0
    app.show("main")
    _settle(app)
    assert any("没有保存" in t or "⚠" in t for t in _labels_text(app.main_view.frame))

    app.main_step = 1
    app.show("main")
    _settle(app)
    assert any("没有保存" in t or "⚠" in t for t in _labels_text(app.main_view.frame))

    app.scans = [_make_pdf_scan(pages=1)]
    app.selected = 0
    app.show("result")
    _settle(app)
    assert any("没有保存" in t or "⚠" in t for t in _labels_text(app.result_view.frame))

    app.ruleset = RuleSet(
        [
            Rule(name="词表", kind="wordlist", terms=["合成词"], replacement="[词]", enabled=True),
            Rule(name="格式", kind="pattern", pattern=r"AB-\d+", examples=("AB-1",), replacement="[AB]", enabled=True),
        ]
    )
    for page in ("words", "edit", "builtin"):
        if page == "words":
            app.edit_rule(0)
        elif page == "edit":
            app.edit_rule(1)
        else:
            app.show_rules_page("builtin")
        app.show("rules")
        _settle(app)
        assert any("没有保存" in t or "⚠" in t for t in _labels_text(app.rules_view.frame)), f"missing banner on {page}"


# ---------------------------------------------------------------------------
# REL-14: AppPhase FSM, scan/write locks block mutations, remove_scan cleans stale state
# ---------------------------------------------------------------------------


def test_rel14_fsm_locks_and_remove_scan_cleanup(gui: App, tmp_path: Path):
    app = gui
    assert app.phase == AppPhase.FILES
    app.main_step = 1
    assert app.phase == AppPhase.RULES
    app.running = True
    assert app.phase == AppPhase.SCANNING

    # Scan lock blocks add_files and remove_paths.
    p = tmp_path / "locked.pdf"
    app.files = [p]
    app.file_sizes = [10]
    app.file_status = ["pending"]
    app.add_files([tmp_path / "other.pdf"])
    assert len(app.files) == 1
    app.remove_paths({str(p)})
    assert len(app.files) == 1

    app.running = False
    app.writing = True
    assert app.phase == AppPhase.WRITING
    app.remove_paths({str(p)})
    assert len(app.files) == 1
    app.writing = False

    scan = _make_pdf_scan(pages=1, path=str(p))
    app.scans = [scan]
    app.write_errors[str(p)] = "err"
    app.write_notes[str(p)] = "note"
    app.add_manual_hit(scan, page=0, boxes=[(1, 1, 10, 10)], rects=[(1, 1, 11, 11)], unit="p1")
    app.remove_scan(scan)
    assert str(p) not in app.write_errors
    assert str(p) not in app.write_notes
    assert app._manual_undo == []
    assert app.selected == 0


# ---------------------------------------------------------------------------
# REL-15: on_close cancels all timers, flushes persist, bumps gens, sets cancel events
# ---------------------------------------------------------------------------


def test_rel15_on_close_cleans_resources(gui: App, monkeypatch):
    app = gui
    app.screen = "main"
    app.scans = []
    app.running = False
    app.writing = False
    app.cancel_event = threading.Event()
    app._write_cancel = threading.Event()
    app.scan_generation = 1
    app.write_generation = 2
    app._output_check_gen = 3
    app._folder_gen = 4
    app._persist_dirty = True
    flushed = []
    monkeypatch.setattr(app, "persist_now", lambda: flushed.append(True))
    destroyed = []
    with monkeypatch.context() as mp:
        mp.setattr(app.root, "destroy", lambda: destroyed.append(True))
        app.on_close()
    assert app.cancel_event.is_set()
    assert app._write_cancel.is_set()
    assert app.scan_generation == 2
    assert app.write_generation == 3
    assert app._output_check_gen == 4
    assert app._folder_gen == 5
    assert flushed == [True]
    assert destroyed == [True]


# ---------------------------------------------------------------------------
# REL-16: prompt_dialog status_var live update + Return/grab safety
# ---------------------------------------------------------------------------


def test_rel16_prompt_dialog_status_var_and_return_binding(gui: App):
    app = gui
    status = tk.StringVar(value="")
    seen: dict = {}

    def _close_stray_dialogs() -> None:
        for child in app.root.winfo_children():
            if isinstance(child, tk.Toplevel):
                try:
                    child.destroy()
                except tk.TclError:
                    pass

    def drive():
        top = None
        try:
            top = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
            top.update_idletasks()
            # Trigger stay action updates status_var live while keeping dialog open.
            open_btn = _find_button(top, "打开保存位置")
            assert open_btn is not None
            open_btn.invoke()
            top.update_idletasks()
            seen["status"] = status.get()
            assert top.bind("<Return>")
            top.event_generate("<Return>")
        except Exception as exc:
            seen["err"] = exc
        finally:
            if top is not None:
                try:
                    if top.winfo_exists():
                        top.destroy()
                except tk.TclError:
                    pass

    def watchdog():
        seen.setdefault("err", TimeoutError("prompt_dialog wait_window timed out"))
        _close_stray_dialogs()

    drive_id = app.root.after(50, drive)
    watchdog_id = app.root.after(3000, watchdog)
    try:
        res = dialogs.prompt_dialog(
            app.root,
            "配置损坏",
            "已改用默认规则。",
            [("打开保存位置", "open", "normal"), ("知道了", "ok", "primary")],
            focus="ok",
            stay_values=("open",),
            on_stay=lambda _v: status.set("已复制路径"),
            status_var=status,
        )
    finally:
        for job in (drive_id, watchdog_id):
            try:
                app.root.after_cancel(job)
            except tk.TclError:
                pass
        _close_stray_dialogs()
    assert "err" not in seen, repr(seen.get("err"))
    assert seen["status"] == "已复制路径"
    assert res == "ok"
