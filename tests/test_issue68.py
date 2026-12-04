"""#68 custom export filename prefix. Fictional samples only."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from doc_redactor.cli import main
from doc_redactor.engine import RegexRule, build_engine
from doc_redactor.image_redactor import skipped_pdf_image
from doc_redactor.output_names import (
    EXAMPLE_PREFIX,
    MAX_FILENAME_CHARS,
    MSG_PREFIX_CLEANED,
    compose_output_name,
    destination_for,
    report_for,
    sanitize_output_prefix,
)
from doc_redactor.persist import load_session, save_session
from doc_redactor.scan import scan_path, write_scans
from helpers import RULES


PREFIX = "[已处理-非敏感]"


def _docx(path: Path, text: str) -> None:
    document = Document()
    document.add_paragraph(text)
    document.save(path)


def _engine():
    return build_engine([RegexRule(name="PROJECT_ID", pattern=r"ABC-\d{4}-\d{3}", flags=0)], [])


def test_sanitize_empty_blank_and_illegal_characters():
    assert sanitize_output_prefix(None) == ("", False)
    assert sanitize_output_prefix("") == ("", False)
    assert sanitize_output_prefix("   ") == ("", False)
    assert sanitize_output_prefix("  " + PREFIX + "  ") == (PREFIX, False)
    cleaned, removed = sanitize_output_prefix(PREFIX + '<>:"/\\|?*#%')
    assert removed is True
    assert cleaned == PREFIX
    cleaned, removed = sanitize_output_prefix(":::%##")
    assert removed is True
    assert cleaned == ""
    cleaned, removed = sanitize_output_prefix("keep\x00me")
    assert removed is True
    assert cleaned == "keepme"
    # Trailing dots are stripped; only spaces do not count as illegal.
    assert sanitize_output_prefix("ready...") == ("ready", False)


def test_names_without_and_with_prefix(tmp_path: Path):
    source = Path("document.pdf")
    out = tmp_path
    assert destination_for(source, out).name == "document.redacted.pdf"
    assert report_for(source, out).name == "document.report.json"
    assert destination_for(source, out, partial=True).name == "document.partial-redacted.pdf"
    assert report_for(source, out, partial=True).name == "document.partial-redacted.report.json"

    assert destination_for(source, out, prefix=PREFIX).name == f"{PREFIX} document.redacted.pdf"
    assert report_for(source, out, prefix=PREFIX).name == f"{PREFIX} document.report.json"
    assert (
        destination_for(source, out, partial=True, prefix=PREFIX).name
        == f"{PREFIX} document.partial-redacted.pdf"
    )
    assert (
        report_for(source, out, partial=True, prefix=PREFIX).name
        == f"{PREFIX} document.partial-redacted.report.json"
    )
    dest = destination_for(source, out, partial=True, prefix=PREFIX)
    assert dest.with_suffix(".warnings.json").name == f"{PREFIX} document.partial-redacted.warnings.json"


def test_prefix_not_repeated_when_stem_already_starts_with_it(tmp_path: Path):
    source = Path(f"{PREFIX} document.pdf")
    out = tmp_path
    assert destination_for(source, out, prefix=PREFIX).name == f"{PREFIX} document.redacted.pdf"
    source2 = Path(f"{PREFIX}document.pdf")
    assert destination_for(source2, out, prefix=PREFIX).name == f"{PREFIX}document.redacted.pdf"


def test_long_filename_truncates_only_the_prefix():
    stem = "document"
    tail = ".redacted.pdf"
    prefix = "前" * 300
    name = compose_output_name(stem, tail, prefix)
    assert name.endswith(f"{stem}{tail}")
    assert len(name) <= 255
    assert name.startswith("前")
    reserved = f"{stem}{tail}"
    assert name == f"{'前' * (255 - 1 - len(reserved))} {reserved}"


def test_long_prefix_shared_budget_keeps_sidecars_within_255(tmp_path: Path):
    """B1: main / report / warnings / .writing / .tmp all stay ≤ 255 under one prefix budget."""
    source = Path("document.pdf")
    prefix = "x" * 300
    dest = destination_for(source, tmp_path, partial=True, prefix=prefix)
    report = report_for(source, tmp_path, partial=True, prefix=prefix)
    warnings = dest.with_suffix(".warnings.json")
    writing = tmp_path / f".{dest.name}.writing"
    tmp_name = dest.with_suffix(dest.suffix + ".tmp")
    for path in (dest, report, warnings, writing, tmp_name):
        assert len(path.name) <= MAX_FILENAME_CHARS, (path.name, len(path.name))
    # Same clipped prefix segment on main, report, and warnings.
    assert dest.name.endswith(" document.partial-redacted.pdf")
    assert report.name.endswith(" document.partial-redacted.report.json")
    assert warnings.name.endswith(" document.partial-redacted.warnings.json")
    clipped = dest.name[: -len(" document.partial-redacted.pdf")]
    assert report.name.startswith(clipped + " ")
    assert warnings.name.startswith(clipped + " ")


def test_prefix_cannot_escape_output_directory(tmp_path: Path):
    source = Path("document.pdf")
    dest = destination_for(source, tmp_path, prefix="../escape")
    assert dest.parent == tmp_path
    assert dest.name == "..escape document.redacted.pdf"
    assert dest.is_relative_to(tmp_path)
    dotted = destination_for(source, tmp_path, prefix="..")
    assert dotted.parent == tmp_path
    assert dotted.name == "document.redacted.pdf"


def test_write_scans_report_name_matches_prefix_formula(tmp_path: Path):
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    out = tmp_path / "out"
    out.mkdir()
    scan = scan_path(source, _engine())
    results = write_scans([scan], out, prefix=PREFIX)
    assert results[0].dest is not None
    assert results[0].dest.name == f"{PREFIX} document.redacted.docx"
    assert results[0].report is not None
    assert results[0].report.name == f"{PREFIX} document.report.json"
    assert results[0].report.is_file()
    assert not (out / f"{PREFIX} document.redacted.report.json").exists()
    assert "ABC-2026-001" not in results[0].report.read_text(encoding="utf-8")


def test_write_scans_blank_prefix_keeps_legacy_names(tmp_path: Path):
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    out = tmp_path / "out"
    out.mkdir()
    scan = scan_path(source, _engine())
    results = write_scans([scan], out, prefix="   ")
    assert results[0].dest.name == "document.redacted.docx"
    assert results[0].report.name == "document.report.json"


def test_gui_skips_existing_prefixed_file_cli_overwrites(tmp_path: Path, capsys):
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    out = tmp_path / "out"
    out.mkdir()
    first = write_scans([scan_path(source, _engine())], out, prefix=PREFIX, overwrite=False)
    assert first[0].dest is not None
    marker = first[0].dest.stat().st_mtime_ns
    skipped = write_scans([scan_path(source, _engine())], out, prefix=PREFIX, overwrite=False)
    assert skipped[0].skipped is True
    assert skipped[0].note == "这个文件之前已写出，已跳过"
    assert skipped[0].dest == first[0].dest
    assert first[0].dest.stat().st_mtime_ns == marker

    code = main([str(source), "-r", str(RULES), "-o", str(out), "--prefix", PREFIX])
    assert code == 0
    assert first[0].dest.stat().st_mtime_ns != marker
    capsys.readouterr()


def test_cli_prefix_and_empty_and_ignores_settings(tmp_path: Path, capsys, monkeypatch):
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("DOC_REDACTOR_HOME", str(home))
    # A GUI-style setting must not leak into the CLI.
    (home / "settings.json").write_text(
        json.dumps({"version": 1, "output_dir": str(tmp_path / "ignored"), "output_prefix": PREFIX, "rules": []}),
        encoding="utf-8",
    )

    empty = tmp_path / "empty"
    code = main([str(source), "-r", str(RULES), "-o", str(empty), "--prefix", "   "])
    assert code == 0
    assert (empty / "document.redacted.docx").is_file()
    assert (empty / "document.report.json").is_file()

    none = tmp_path / "none"
    code = main([str(source), "-r", str(RULES), "-o", str(none)])
    assert code == 0
    assert (none / "document.redacted.docx").is_file()
    assert not list(none.glob(f"{PREFIX} *"))

    tagged = tmp_path / "tagged"
    code = main([str(source), "-r", str(RULES), "-o", str(tagged), "--prefix", PREFIX])
    assert code == 0
    assert (tagged / f"{PREFIX} document.redacted.docx").is_file()
    assert (tagged / f"{PREFIX} document.report.json").is_file()
    capsys.readouterr()


def test_cli_help_mentions_prefix():
    from doc_redactor.cli import build_parser

    parser = build_parser()
    help_text = parser.format_help()
    assert "--prefix" in help_text
    assert "前缀" in help_text


def test_cli_sanitizes_illegal_prefix_and_still_writes(tmp_path: Path, capsys):
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    out = tmp_path / "out"
    code = main([str(source), "-r", str(RULES), "-o", str(out), "--prefix", f"{PREFIX}<>#%"])
    assert code == 0
    assert (out / f"{PREFIX} document.redacted.docx").is_file()
    captured = capsys.readouterr()
    assert "已去掉不能用于文件名的字符" in captured.err


def test_settings_prefix_roundtrip_and_clear_stays_empty(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOC_REDACTOR_HOME", str(tmp_path / "home"))
    path = tmp_path / "settings.json"
    session = load_session(path=path, default_output=str(tmp_path / "out"))
    assert session.output_prefix == ""
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored.get("output_prefix", "") == ""

    assert save_session(session.rules, session.library_checked, session.output_dir, path=path, output_prefix=PREFIX)
    again = load_session(path=path)
    assert again.output_prefix == PREFIX

    assert save_session(again.rules, again.library_checked, again.output_dir, path=path, output_prefix="   ")
    cleared = load_session(path=path)
    assert cleared.output_prefix == ""
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["output_prefix"] == ""

    # A missing key on an older file is also no prefix, not a factory example.
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("output_prefix")
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    missing = load_session(path=path)
    assert missing.output_prefix == ""
    assert missing.output_prefix != EXAMPLE_PREFIX


def test_partial_long_prefix_write_scans_keeps_main_and_warnings(tmp_path: Path):
    """B1 behavior: partial + long prefix still writes warnings; main file stays on disk."""
    source = tmp_path / "document.docx"
    _docx(source, "Project ABC-2026-001")
    out = tmp_path / "out"
    out.mkdir()
    scan = scan_path(source, _engine())
    assert scan.status != "fail" and scan.hits
    scan.skipped_images = [skipped_pdf_image(1, 1, "pdfinline:0:1")]
    results = write_scans([scan], out, prefix="x" * 300)
    item = results[0]
    assert item.skipped is False, item.error
    assert item.dest is not None and item.dest.is_file()
    assert item.report is not None and item.report.is_file()
    warnings = item.dest.with_suffix(".warnings.json")
    assert warnings.is_file()
    assert len(item.dest.name) <= MAX_FILENAME_CHARS
    assert len(item.report.name) <= MAX_FILENAME_CHARS
    assert len(warnings.name) <= MAX_FILENAME_CHARS
    assert "输出文件夹不能写入" not in (item.error or "")
    # Directory still holds the successful export; nothing was wiped after a sidecar failure.
    names = {p.name for p in out.iterdir()}
    assert item.dest.name in names
    assert warnings.name in names


def test_illegal_prefix_notice_survives_persist_now(tmp_path: Path, monkeypatch):
    """次项 1: normal GUI path (apply then persist_now) still shows the cleaned-char tip."""
    import os
    import sys

    import pytest

    pytest.importorskip("tkinter")
    if sys.platform == "win32" and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        pytest.skip("needs a display")

    from doc_redactor.gui.app import App, create_root

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("DOC_REDACTOR_HOME", str(home))
    out = tmp_path / "out"
    out.mkdir()
    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    app = App(root, dnd, shoot=False)
    try:
        app.output_var.set(str(out))
        app.output_prefix_var.set(PREFIX + "<>#%")
        app.apply_prefix_input()
        assert app.output_prefix_var.get() == PREFIX
        assert app.prefix_notice == MSG_PREFIX_CLEANED
        app.persist_now()
        assert app.prefix_notice == MSG_PREFIX_CLEANED
        saved = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        assert saved.get("output_prefix") == PREFIX
    finally:
        try:
            root.destroy()
        except Exception:
            pass
