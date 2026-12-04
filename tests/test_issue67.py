"""Issue #67: more reliable auto-redaction of ID numbers, QR codes, and ID photos.

Fixtures are fictional only. Do not add real names, numbers, or scans.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
import fitz
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from doc_redactor.detectors import (
    PHOTO_NAME,
    QR_NAME,
    _photo_large_enough,
    detect_photo_boxes,
    detect_qr_boxes,
    expand_face_box,
    map_box_from_rotated,
)
from doc_redactor.docx_redactor import redact_docx
from doc_redactor.engine import RedactionEngine
from doc_redactor.geometry import clip_box
from doc_redactor.idcard import ID18_NAME, find_id_hits, is_valid_id18, valid_id18_spans
from doc_redactor.pdf_redactor import redact_pdf
from doc_redactor.ruleset import KIND_WORDLIST, Rule, RuleSet, default_rules
from doc_redactor.scan import scan_path

# Same fictional numbers as tests/test_issue65.py
ID18 = "110101199001010015"
ID18_X = "11010119900101004X"
ID18_BAD = "110101199001010010"
# Checksum-valid but month 13, so it is not a plausible personal number.
ID18_IMPLAUSIBLE = "110101199013010012"
QR_PAYLOAD = "FICT-QR-NOT-A-PERSON"

_LATIN_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/calibri.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
    "C:/Windows/Fonts/times.ttf",
)
_CJK_FONTS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyh.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/simsun.ttf",
)


def _truetype(paths, size: int):
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return None


def _latin_font(size: int):
    font = _truetype(_LATIN_FONTS, size)
    if font is not None:
        return font
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _cjk_font(size: int):
    return _truetype(_CJK_FONTS, size)


def _engine(*, detectors=None) -> RedactionEngine:
    engine = RuleSet(list(default_rules())).to_engine()
    if detectors is not None:
        engine.detectors = set(detectors)
    return engine


def _qr_image(payload: str = QR_PAYLOAD, size: int = 180) -> Image.Image:
    import numpy as np
    import zxingcpp

    barcode = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
    raw = zxingcpp.write_barcode_to_image(barcode, scale=6)
    image = Image.fromarray(np.asarray(raw)).convert("RGB")
    if size and (image.width != size or image.height != size):
        if image.width > size or image.height > size:
            image = image.resize((size, size), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (size, size), "white")
        x = max(0, (size - image.width) // 2)
        y = max(0, (size - image.height) // 2)
        canvas.paste(image, (x, y))
        return canvas
    return image


def test_embedded_and_hyphenated_ids_are_found():
    assert is_valid_id18(ID18)
    text = f"QUAL{ID18}99 and dashed 110101-19900101-0015 end"
    hits = find_id_hits(text)
    values = [hit.text.replace("-", "").replace(" ", "") for hit in hits if hit.category == ID18_NAME]
    assert ID18 in values
    assert any("110101-19900101-0015" in hit.text or hit.text.replace("-", "") == ID18 for hit in hits)
    # Engine path (regex plus sliding merge) must catch the same cases.
    engine_hits = _engine().find_hits(text)
    engine_vals = [hit.text.replace("-", "").replace(" ", "") for hit in engine_hits if hit.category == ID18_NAME]
    assert ID18 in engine_vals


def test_checksum_invalid_inside_longer_string_is_still_dropped():
    text = f"CODE{ID18_BAD}0000"
    assert not any(hit.category == ID18_NAME for hit in find_id_hits(text))
    assert not any(hit.category == ID18_NAME for hit in _engine().find_hits(text))
    # A standalone valid number next to a bad fragment is kept once.
    mixed = f"ok {ID18} and CODE{ID18_BAD}00"
    hits = [hit for hit in _engine().find_hits(mixed) if hit.category == ID18_NAME]
    assert [hit.text.strip() for hit in hits] == [ID18]


def test_map_box_from_rotated_roundtrip():
    orig_w, orig_h = 200, 80
    box = (20, 10, 40, 25)
    for angle in (0, 90, 180, 270):
        # Map as if detected on a PIL-rotated canvas, then map back.
        left, top, width, height = box
        pts = [(left, top), (left + width, top), (left, top + height), (left + width, top + height)]
        if angle == 0:
            rotated_pts = pts
            rot_w, rot_h = orig_w, orig_h
        elif angle == 90:
            rotated_pts = [(y, orig_w - x) for x, y in pts]
            rot_w, rot_h = orig_h, orig_w
        elif angle == 180:
            rotated_pts = [(orig_w - x, orig_h - y) for x, y in pts]
            rot_w, rot_h = orig_w, orig_h
        else:
            rotated_pts = [(orig_h - y, x) for x, y in pts]
            rot_w, rot_h = orig_h, orig_w
        xs, ys = zip(*rotated_pts)
        rot_box = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        rot_box = clip_box(rot_box, rot_w, rot_h)
        back = map_box_from_rotated(rot_box, angle, orig_w, orig_h)
        assert back is not None
        assert abs(back[0] - box[0]) <= 1
        assert abs(back[1] - box[1]) <= 1
        assert abs(back[2] - box[2]) <= 1
        assert abs(back[3] - box[3]) <= 1


def test_expand_face_covers_shoulders_but_not_far_margin():
    box = expand_face_box((40, 40, 100, 120), 400, 300)
    assert box is not None
    left, top, width, height = box
    assert left <= 40
    assert top <= 40
    assert left + width >= 140
    assert top + height >= 160
    # Shoulders: padding now grows further down and sideways than v1.1.0 (0.35/1.10).
    assert left + width >= 190
    assert top + height >= 250
    assert left + width < 350


def test_tiny_glint_is_not_a_photo():
    assert not _photo_large_enough((10, 10, 12, 14), 1200, 1600)
    assert _photo_large_enough((200, 200, 180, 240), 1200, 1600)


def test_qr_small_blurred_and_corner():
    qr = _qr_image(size=96)
    canvas = Image.new("RGB", (900, 1200), "white")
    # Page-corner app code, slightly soft.
    soft = qr.filter(ImageFilter.GaussianBlur(radius=0.8))
    canvas.paste(soft, (900 - 96 - 12, 1200 - 96 - 12))
    boxes = detect_qr_boxes(canvas)
    assert len(boxes) >= 1
    left, top, width, height = boxes[0]
    # The box should sit in the lower-right, not the whole page.
    assert left > 700
    assert top > 1000
    assert width < 200 and height < 200


def _mosaic_photo(size=(160, 200), block=8) -> Image.Image:
    image = Image.new("RGB", size, (30, 30, 30))
    draw = ImageDraw.Draw(image)
    colors = [(190, 150, 130), (80, 60, 50), (210, 180, 160), (40, 40, 40), (160, 120, 100)]
    i = 0
    for y in range(0, size[1], block):
        for x in range(0, size[0], block):
            draw.rectangle((x, y, x + block - 1, y + block - 1), fill=colors[i % len(colors)])
            i += 1
    return image


def test_mosaic_photo_slot_is_detected():
    canvas = Image.new("RGB", (1000, 1400), "white")
    photo = _mosaic_photo()
    canvas.paste(photo, (720, 80))
    # A thin frame around the mosaic, as on an electronic certificate.
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((718, 78, 720 + 160 + 1, 80 + 200 + 1), outline=(20, 20, 20), width=2)
    boxes = detect_photo_boxes(canvas)
    assert boxes, "mosaic ID photo slot should be found without a detectable face"
    left, top, width, height = boxes[0]
    # Must cover most of the pasted slot, not a tiny glint.
    assert left <= 720 + 10
    assert top <= 80 + 10
    assert left + width >= 720 + 150
    assert top + height >= 80 + 190


def test_rotated_scan_pdf_with_qr_and_id_is_written(tmp_path: Path):
    # A visually sideways scan (no PDF /Rotate), with a QR and a printed ID.
    page_w, page_h = 800, 1200
    canvas = Image.new("RGB", (page_w, page_h), "white")
    draw = ImageDraw.Draw(canvas)
    font = _latin_font(36)
    draw.text((80, 200), f"ID {ID18}", fill="black", font=font)
    canvas.paste(_qr_image(size=160), (80, 400))
    sideways = canvas.rotate(90, expand=True)
    src = tmp_path / "scan.pdf"
    dest = tmp_path / "scan.redacted.pdf"
    doc = fitz.open()
    page = doc.new_page(width=page_h, height=page_w)  # matches the rotated image size
    page.insert_image(page.rect, stream=_png(sideways))
    doc.save(src)
    doc.close()

    counts = redact_pdf(src, dest, _engine(detectors={QR_NAME}), add_watermark=False)
    assert dest.is_file()
    assert counts.get(QR_NAME, 0) >= 1
    assert counts.get(ID18_NAME, 0) >= 1
    assert ID18 not in dest.read_bytes().decode("latin-1", errors="ignore")


def _png(image: Image.Image) -> bytes:
    import io

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_two_ids_on_one_image_are_both_painted(tmp_path: Path):
    """A page with two fictional numbers must black both, not stop after the first."""
    from doc_redactor.image_redactor import redact_image

    canvas = Image.new("RGB", (900, 300), "white")
    draw = ImageDraw.Draw(canvas)
    font = _latin_font(28)
    draw.text((40, 40), f"A {ID18}", fill="black", font=font)
    draw.text((40, 160), f"B {ID18_X}", fill="black", font=font)
    redacted, counts = redact_image(canvas, _engine(), add_watermark=False)
    assert counts.get(ID18_NAME, 0) >= 2
    raw = redacted.tobytes()
    # The printed digits should not remain as a readable run in the pixels'
    # OCR. Check both regions are mostly black where the numbers were.
    import numpy as np
    arr = np.asarray(redacted.convert("L"))
    top = arr[30:90, 40:500]
    bottom = arr[150:210, 40:500]
    assert float((top < 40).mean()) > 0.15
    assert float((bottom < 40).mean()) > 0.15


def test_page_pixmap_id_entities_finds_id_and_skips_black():
    from doc_redactor.image_redactor import page_pixmap_id_entities, paint_image_boxes

    canvas = Image.new("RGB", (700, 200), "white")
    draw = ImageDraw.Draw(canvas)
    font = _latin_font(32)
    draw.text((30, 70), f"ID {ID18}", fill="black", font=font)
    found = page_pixmap_id_entities(canvas, _engine(), skip_black=None)
    assert any(item.get("category") == ID18_NAME for item in found)
    boxes = [box for item in found for box in item.get("boxes") or []]
    assert boxes
    painted = paint_image_boxes(canvas, boxes)
    skipped = page_pixmap_id_entities(painted, _engine(), skip_black=0.85)
    assert not any(item.get("category") == ID18_NAME for item in skipped)


def test_upright_scan_pdf_id_painted_on_page(tmp_path: Path):
    """Full-page scan: ID must be blocked even when detection comes from page pixmap."""
    import numpy as np

    page_w, page_h = 900, 1200
    canvas = Image.new("RGB", (page_w, page_h), "white")
    draw = ImageDraw.Draw(canvas)
    font = _latin_font(36)
    draw.text((60, 520), f"身份证号 {ID18}", fill="black", font=font)
    src = tmp_path / "upright.pdf"
    dest = tmp_path / "upright.redacted.pdf"
    doc = fitz.open()
    page = doc.new_page(width=page_w, height=page_h)
    page.insert_image(page.rect, stream=_png(canvas))
    doc.save(src)
    doc.close()
    counts = redact_pdf(src, dest, _engine(), add_watermark=False)
    assert dest.is_file()
    assert counts.get(ID18_NAME, 0) >= 1
    out = fitz.open(dest)
    pix = out[0].get_pixmap(dpi=144)
    out.close()
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    gray = arr.mean(axis=2) if pix.n >= 3 else arr[:, :, 0]
    # Mid-page band where the number was printed should be largely black.
    band = gray[int(0.40 * pix.height) : int(0.55 * pix.height), int(0.05 * pix.width) : int(0.75 * pix.width)]
    assert float((band < 40).mean()) > 0.02


def test_split_id_field_label_paints_the_value_region():
    """A split 身份证号 label must paint the value even when digits fail the check."""
    from doc_redactor.image_redactor import _id18_from_field_label
    from doc_redactor.idcard import is_plausible_id18

    assert not is_plausible_id18(ID18_IMPLAUSIBLE)
    # Tokens mimic a two-column form: split label + no usable digits, then a
    # right-hand column heading after a large gap.
    ocr_dict = {
        "text": ["身份", "证", "号", "变更", "日期"],
        "left": [80, 200, 250, 700, 800],
        "top": [400, 398, 398, 396, 396],
        "width": [110, 40, 40, 80, 70],
        "height": [40, 44, 44, 42, 42],
    }
    found = _id18_from_field_label(ocr_dict, [], (1000, 600))
    assert found
    box = found[0]["boxes"][0]
    left, top, width, height = box
    # Starts after the label, covers an 18-digit-wide run, stops before the
    # right-hand column.
    assert left >= 280
    assert left + width <= 700
    assert width >= 200
    assert top <= 400 <= top + height


def test_certificate_code_label_is_not_treated_as_an_id_row():
    from doc_redactor.image_redactor import _id18_from_field_label

    ocr_dict = {
        "text": ["证书", "编码", "123456789012345678"],
        "left": [80, 180, 320],
        "top": [200, 200, 200],
        "width": [80, 80, 300],
        "height": [30, 30, 30],
    }
    assert _id18_from_field_label(ocr_dict, [], (800, 400)) == []


@pytest.mark.parametrize("enabled", [True, False])
def test_labeled_id_row_is_painted_when_digit_ocr_is_weak(enabled: bool):
    """Clear field label + faint fictional number: the value row must still be blacked."""
    from doc_redactor.image_redactor import redact_image

    font = _cjk_font(36)
    if font is None:
        pytest.skip("no CJK font available to print the field label")
    canvas = Image.new("RGB", (900, 500), "white")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((40, 40, 200, 220), fill=(40, 40, 40))
    draw.text((40, 360), "身份证号", fill="black", font=font)
    # Light grey so primary OCR is unlikely to pass the checksum, but the
    # glyphs stay in a known band for the pixel check.
    draw.text((280, 360), ID18, fill=(200, 200, 200), font=font)
    # A checksum-valid but not-plausible decoy on another row must not hide
    # the labeled row (and should not be required as the only hit).
    draw.text((40, 160), ID18_IMPLAUSIBLE, fill="black", font=_latin_font(28))
    rules = RuleSet(default_rules())
    index = rules.find_index(ID18_NAME)
    assert index is not None
    rules.set_enabled(index, enabled)
    engine = rules.to_engine()
    engine.detectors.clear()
    redacted, counts = redact_image(canvas, engine, add_watermark=False)
    if not enabled:
        assert ID18_NAME not in counts
        assert redacted.tobytes() == canvas.tobytes()
        return
    assert counts.get(ID18_NAME, 0) >= 1
    import numpy as np
    arr = np.asarray(redacted.convert("L"))
    band = arr[340:430, 270:750]
    assert float((band < 40).mean()) > 0.15


def test_text_only_pdf_does_not_run_ocr(tmp_path: Path, monkeypatch):
    """A PDF with selectable text and no raster content must not need OCR."""

    def unexpected_ocr(*args, **kwargs):
        pytest.fail("text-only PDF did not need image OCR")

    monkeypatch.setattr("doc_redactor.image_redactor.page_pixmap_id_entities", unexpected_ocr)
    src = tmp_path / "text-only.pdf"
    dest = tmp_path / "text-only.redacted.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((40, 120), f"ID {ID18}", fontsize=16)
    doc.new_page(width=400, height=300).insert_text((40, 120), "Certificate")
    doc.save(src)
    doc.close()
    engine = _engine()
    assert scan_path(src, engine).category_counts().get(ID18_NAME) == 1
    counts = redact_pdf(src, dest, engine, add_watermark=False)
    assert dest.is_file()
    assert counts.get(ID18_NAME, 0) >= 1
    assert ID18 not in dest.read_bytes().decode("latin-1", errors="ignore")


def test_disabled_id_rule_does_not_add_text_hits():
    rules = RuleSet(default_rules())
    index = rules.find_index(ID18_NAME)
    assert index is not None
    rules.set_enabled(index, False)
    assert rules.to_engine().find_hits(f"Certificate reference {ID18}") == []


def test_id_inside_wordlist_hit_preserves_adjacent_text(tmp_path: Path):
    reference = f"CASE-{ID18}"
    rules = RuleSet(default_rules())
    rules.add(Rule(name="Case reference", kind=KIND_WORDLIST, terms=[reference], replacement="[CASE]"))
    src = tmp_path / "reference.docx"
    dest = tmp_path / "reference.redacted.docx"
    doc = Document()
    doc.add_paragraph(f"Before {reference} and after")
    doc.save(src)

    assert redact_docx(src, dest, rules.to_engine()) == {"Case reference": 1}
    assert Document(dest).paragraphs[0].text == "Before [CASE] and after"
