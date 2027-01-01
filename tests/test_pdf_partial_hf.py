"""Incomplete PDF header removal must not discard verified body redactions."""
import json

import pymupdf
import pytest

from doc_redactor import header_footer as hf
from doc_redactor.scan import scan_path, write_scans
from test_header_footer import HEADER, HDR_TAG, _wrap_last
from test_header_footer_scan import _engine, _texts


def _source(tmp_path, *, pages=1, lines=1, neighbour=False):
    path = tmp_path / "tagged.pdf"
    with pymupdf.open() as doc:
        for _ in range(pages):
            page = doc.new_page()
            page.insert_text((50, 30), HEADER)
            _wrap_last(doc, page, HDR_TAG)
            for j in range(lines):
                y = 40 + j * 3
                page.draw_line((50, y), (350, y), width=0.5)
                _wrap_last(doc, page, HDR_TAG)
                if neighbour:
                    page.draw_line((50, y + 0.4), (350, y + 0.4), width=0.5)
            page.insert_text((50, 400), "Fictizumab body text")
        doc.save(path)
    return path


def test_nearby_body_line_is_neither_a_leftover_nor_disposable(tmp_path):
    path = _source(tmp_path, neighbour=True)
    scan = scan_path(path, _engine(), remove_hf=True)
    result, = write_scans([scan], tmp_path / "out")
    assert result.dest and result.hf_removed, result.error
    with pymupdf.open(result.dest) as doc:
        line, = [d for d in doc[0].get_drawings() if d["rect"].y0 < 100]
        assert line["rect"].y0 == pytest.approx(40.4, abs=0.01)
    rule, neighbour = (50, 40, 350, 41), (50, 40.4, 350, 41.4)
    assert hf.check_boxes([rule, neighbour], [rule], [rule]) == (1, 1)
    assert hf.check_boxes([rule, neighbour], [], [rule]) == (0, 1)


def _leave_rules(monkeypatch):
    # Simulate a renderer retaining the vector paths. Use real re-extraction,
    # body replacement, output checks and file naming.
    apply = pymupdf.Page.apply_redactions

    def keep_lines(page, *args, **kwargs):
        if kwargs.get("graphics") == pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED:
            kwargs["graphics"] = pymupdf.PDF_REDACT_LINE_ART_NONE
        return apply(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "apply_redactions", keep_lines)


def test_partial_keeps_body_replacements_and_reports_only_locations(tmp_path, monkeypatch):
    path = _source(tmp_path, pages=2, lines=3)
    original = path.read_bytes()
    engine = _engine()
    scan = scan_path(path, engine, remove_hf=True)
    _leave_rules(monkeypatch)
    out = tmp_path / "out"
    result, = write_scans([scan], out, engine=engine, classify=True, prefix="Q-", add_watermark=True)
    assert result.dest and not result.error and not result.skipped, result.error
    assert result.dest.name == "【需复核】Q- tagged.partial-redacted.pdf"
    assert result.report == result.dest.with_suffix(".report.json")
    assert not result.hf_removed and result.hf_warning.left == 6
    text = _texts(result.dest)
    assert "Fictizumab" not in text and HEADER not in text and "body text" in text
    assert "需复核" in text.replace(" ", "")
    assert result.counts == {"药名": 2}
    raw = result.dest.with_suffix(".warnings.json").read_text(encoding="utf-8")
    warning = json.loads(raw)
    assert warning["status"] == "partial" and "页眉页脚" in warning["message"]
    assert warning["header_footer"]["by_page"] == {"1": {"line": 3}, "2": {"line": 3}}
    assert "Fictizumab" not in raw and "ABC-2026-001" not in raw and str(path) not in raw
    assert path.read_bytes() == original
    assert list(out.glob("*.pdf")) == [result.dest]


@pytest.mark.parametrize("lost", [0, 1])
def test_body_loss_and_unremoved_header_hits_still_block(tmp_path, monkeypatch, lost):
    path = _source(tmp_path)
    scan = scan_path(path, _engine(), remove_hf=True)

    def fail(document, plan):
        raise hf.HeaderFooterLeft(1, lost)

    monkeypatch.setattr(hf, "apply_pdf", fail)
    result, = write_scans([scan], tmp_path / "out")
    assert not result.dest and result.error
    assert ("正文少了 1 处" if lost else "写出后仍可见") in result.error
    assert not list((tmp_path / "out").iterdir())


def test_partial_combines_image_warning_and_preserves_existing_export(tmp_path, monkeypatch):
    path = _source(tmp_path)
    scan = scan_path(path, _engine(), remove_hf=True)
    scan.skipped_images = [{"page": 1, "index": 2, "unit": "pdfimg:4"}]
    _leave_rules(monkeypatch)
    out = tmp_path / "out"
    result, = write_scans([scan], out)
    assert result.dest and result.hf_warning
    warning = json.loads(result.dest.with_suffix(".warnings.json").read_text(encoding="utf-8"))
    assert warning["skipped_images"] == scan.skipped_images
    assert "图片需人工检查" in warning["message"] and "页眉页脚" in warning["message"]

    original = result.dest.read_bytes()
    scan.skipped_images.clear()
    blocked, = write_scans([scan], out)
    assert blocked.error and not blocked.dest and result.dest.read_bytes() == original
    another, = write_scans([scan], out, sequence=True)
    assert another.dest and another.dest.name == "tagged.partial-redacted-2.pdf"
    assert another.report == another.dest.with_suffix(".report.json")
    assert result.dest.read_bytes() == original


def test_34_pages_of_unremoved_text_do_not_cancel_one_body_replacement(tmp_path):
    from dataclasses import replace

    path = tmp_path / "repeated.pdf"
    title = "Clinical Requirements Document"  # 28 non-space characters
    with pymupdf.open() as doc:
        for i in range(34):
            page = doc.new_page()
            page.insert_text((50, 35), title)
            _wrap_last(doc, page, HDR_TAG)
            page.insert_text((50, 400), "Fictizumab body text" if i == 4 else "Ordinary body text")
        doc.save(path)
    engine = _engine()
    scan = scan_path(path, engine, remove_hf=True)
    assert scan.hf_delete_pages == 34 and scan.enabled_count() == 1
    # Simulate ineffective marks without changing the verification snapshots.
    scan.hf_plan = replace(scan.hf_plan, candidates=tuple(
        replace(c, elements=tuple(replace(e, marks=()) for e in c.elements))
        for c in scan.hf_plan.candidates
    ))
    result, = write_scans([scan], tmp_path / "out", engine=engine)
    assert result.dest and result.hf_warning.left == 952, result.error
    assert result.hf_warning.by_page == {i: {"text": 28} for i in range(1, 35)}
    assert result.counts == {"药名": 1}
    text = _texts(result.dest)
    assert "Fictizumab" not in text and text.count(title) == 34
    assert title not in result.dest.with_suffix(".warnings.json").read_text(encoding="utf-8")
