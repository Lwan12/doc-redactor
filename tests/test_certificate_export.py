import re

import pymupdf
import pytest
from PIL import Image, ImageDraw

from doc_redactor import image_redactor as raster
from doc_redactor.detectors import _expand_photos
from doc_redactor.ruleset import RuleSet, default_rules


@pytest.mark.parametrize("label", [["身", "份", "证", "号"], ["身份", "证号"]])
def test_id_row_preserves_neighbours(label):
    parts = len(label)
    data = dict(text=label + ["123456789012345678", "变更日期"],
                left=[10+i*80//parts for i in range(parts)] + [135, 380],
                width=[80//parts]*parts + [190, 80], height=[20]*(parts+2), top=[60]*(parts+2))
    hit, = raster._id18_from_field_label(data, [], (480, 180))
    x, y, w, h = hit["boxes"][0]
    assert 90 <= x <= 135 and 325 <= x+w < 380
    assert 55 <= y <= 60 and 80 <= y+h <= 85


def test_faint_row_recovered_without_covering_certificate_number(monkeypatch):
    import pytesseract
    page = Image.new("RGB", (520, 310), "white")
    draw = ImageDraw.Draw(page)
    for start, end, y in [(40, 125, 260), (155, 320, 258), (250, 355, 220)]:
        for x in range(start, end, 6):
            draw.rectangle((x, y, x+2, y+13), fill="#aaaaaa")
    monkeypatch.setattr(raster, "_ocr_entities", lambda *a, **kw: ([], "出生日期", {}))
    monkeypatch.setattr(raster, "require_tesseract", lambda: None)

    def read_line(image, **kwargs):
        return dict(text=["身份", "证号", "12345678901234567"], left=[6, 46, 117],
                    width=[40, 40, 166], top=[8]*3, height=[14]*3)

    monkeypatch.setattr(pytesseract, "image_to_data", read_line)
    hits = raster.analyze_image_entities(page, RuleSet.desktop(default_rules()).to_engine(), visual=False)
    hit, = hits
    assert hit["category"] == "身份证号"
    x, y, w, h = hit["boxes"][0]
    assert x <= 155 and x+w >= 320 and 238 < y <= 258 and y+h >= 272


def test_photo_respects_frame_and_name():
    page = Image.new("RGB", (600, 600), "white")
    ImageDraw.Draw(page).rectangle((100, 60, 220, 220), outline="black", width=2)
    (x, y, w, h), = _expand_photos(page, [(130, 100, 60, 75)])
    assert x <= 100 and x+w >= 220 and 50 < y <= 60 and 220 <= y+h < 230


def test_certificate_export_white_mask_and_timestamp():
    from doc_redactor.export_style import certificate_export
    from doc_redactor.watermark import apply_pdf_watermark, apply_image_watermark

    with certificate_export(), pymupdf.open() as doc:
        image = Image.new("RGB", (720, 300), "#777777")
        painted = raster.paint_image_boxes(image, [(50, 80, 150, 20)])
        result = apply_image_watermark(painted)
        assert result.crop((50, 80, 200, 100)).getextrema() == ((255, 255),)*3
        assert result.getpixel((100, 77)) == (119,)*3
        assert result.crop((0, 0, 720, 45)).getextrema()[0][0] < 119
        for angle in (0, 90, 180, 270):
            doc.new_page().set_rotation(angle)
        apply_pdf_watermark(doc)
        headers = {page.get_text().strip() for page in doc}
        header, = headers
        assert re.fullmatch(r"This document has been screened for sensitive information by Tigermed on \d\d/\d\d/\d{4} \d\d:\d\d:\d\d", header)
        for page in doc:
            box, = page.search_for(header)
            assert (box * page.rotation_matrix).y1 < 30


def test_weak_detection_on_flat_certificate_paper(monkeypatch):
    import cv2
    import numpy as np
    from doc_redactor.detectors import detect_photo_boxes

    class PaperDetection:
        def setInputSize(self, size):
            pass

        def detect(self, pixels):
            if pixels.shape[:2] != (1000, 600):
                return None, None
            face = [100, 100, 150, 200, *([0]*10), 0.65]
            return None, np.array([face])

    monkeypatch.setattr(cv2, "FaceDetectorYN", type("Detector", (), {"create": lambda *a: PaperDetection()}))
    assert not detect_photo_boxes(Image.new("RGB", (500, 300), "#dddddd"))


def test_cli_watermark_uses_screening_notice(tmp_path):
    from doc_redactor.cli import main
    from helpers import RULES

    source = tmp_path / "input.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 80), "Project ABC-2026-001")
        doc.save(source)
    out = tmp_path / "out"
    assert main([str(source), "-r", str(RULES), "-o", str(out), "--watermark"]) == 0
    with pymupdf.open(out / "input.redacted.pdf") as doc:
        text = doc[0].get_text()
        assert "screened for sensitive information by Tigermed" in text
        assert "ABC-2026-001" not in text
