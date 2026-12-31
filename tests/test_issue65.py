"""Core coverage for Issue #65 (fictional fixtures only)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import fitz
import pytest
from PIL import Image, ImageDraw

from doc_redactor.detectors import (
    PHOTO_NAME,
    QR_NAME,
    detect_qr_boxes,
    expand_face_box,
    photo_location_text,
    qr_location_text,
)
from doc_redactor.engine import RedactionEngine
from doc_redactor.geometry import PREVIEW_DPI, pdf_rect_to_pixmap_box, pixmap_box_to_pdf_rect, render_page_pixmap
from doc_redactor.idcard import ID15_NAME, ID18_NAME, ID_PLACEHOLDER, find_id_hits, is_valid_id18
from doc_redactor.persist import flags_from_names, parse_add_watermark, upgrade_rules
from doc_redactor.resources import YUNET_FILENAME, YUNET_SHA256, YUNET_SIZE, bundled_roots, yunet_model_path
from doc_redactor.ruleset import (
    MANUAL_NAME,
    PHOTO_NAME as LIB_PHOTO,
    QR_NAME as LIB_QR,
    RuleSet,
    common_library,
    default_rules,
)
from doc_redactor.scan import KIND_IMAGE, KIND_PDF, FileScan, LocatedHit, write_scans
from doc_redactor.watermark import WATERMARK_TEXT, apply_pdf_watermark

# Fictional GB 11643-1999 numbers used only in tests.
ID18 = "110101199001010015"
ID18_X = "11010119900101004X"
ID18_x = "11010119900101004x"
ID18_BAD = "110101199001010010"
ID15 = "110101900101001"
QR_PAYLOAD = "FICT-QR-NOT-A-PERSON"


def _engine(*, include_15: bool = False, detectors=None) -> RedactionEngine:
    rules = list(default_rules())
    if include_15:
        item = next(item for item in common_library() if item.name == ID15_NAME)
        from doc_redactor.ruleset import library_item_to_rule

        rules.append(library_item_to_rule(item, enabled=True))
    engine = RuleSet(rules).to_engine()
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
        canvas = Image.new("RGB", (size, size), "white")
        x = max(0, (size - image.width) // 2)
        y = max(0, (size - image.height) // 2)
        canvas.paste(image, (x, y))
        return canvas
    return image


def _pdf_with_text(path: Path, text: str, *, rotation: int = 0, size=(400, 300)):
    doc = fitz.open()
    page = doc.new_page(width=size[0], height=size[1])
    page.insert_font(fontname="helv")
    page.insert_text((40, 80), text, fontsize=16, fontname="helv")
    if rotation:
        page.set_rotation(rotation)
    doc.save(path)
    doc.close()


def test_a1_valid_18_digit_ids_are_kept_invalid_dropped():
    assert is_valid_id18(ID18)
    assert is_valid_id18(ID18_X)
    assert is_valid_id18(ID18_x)
    assert not is_valid_id18(ID18_BAD)
    text = f"ok {ID18} also {ID18_X} and {ID18_x} but not {ID18_BAD}"
    hits = _engine().find_hits(text)
    values = [hit.text for hit in hits if hit.category == ID18_NAME]
    assert values == [ID18, ID18_X, ID18_x]
    assert all(hit.category != ID18_NAME or hit.text != ID18_BAD for hit in hits)
    assert ID_PLACEHOLDER == "[ID NUMBER]"
    assert _engine().label(ID18_NAME) == "[ID NUMBER]"


def test_a2_interior_whitespace_still_matches():
    spaced = "110101 19900101 0015"
    broken = "1101011990\n01010015"
    hits = find_id_hits(f"id {spaced} and {broken}", include_18=True, include_15=False)
    assert [h.text for h in hits] == [spaced, broken]
    engine_hits = _engine().find_hits(f"id {spaced}")
    assert any(h.category == ID18_NAME and "110101" in h.text for h in engine_hits)


def test_a3_legacy_15_digit_off_by_default_and_gated():
    text = f"legacy {ID15} and also {ID18}"
    off = _engine(include_15=False).find_hits(text)
    assert all(hit.category != ID15_NAME for hit in off)
    on = _engine(include_15=True).find_hits(text)
    fifteens = [hit.text for hit in on if hit.category == ID15_NAME]
    assert fifteens == [ID15]
    # A 15-digit slice inside a valid 18 must not be reported on its own.
    only18 = _engine(include_15=True).find_hits(ID18)
    assert [hit.category for hit in only18] == [ID18_NAME]


def test_a4_report_json_has_counts_but_no_id_text(tmp_path: Path):
    src = tmp_path / "sample-id.pdf"
    _pdf_with_text(src, f"Subject {ID18}")
    engine = _engine()
    from doc_redactor.scan import scan_paths

    scans = scan_paths([src], engine)
    assert scans and any(hit.category == ID18_NAME for hit in scans[0].hits)
    out = tmp_path / "out"
    results = write_scans(scans, out, engine=engine)
    written = [row for row in results if not row.skipped and row.report]
    assert written
    raw = written[0].report.read_text(encoding="utf-8")
    assert ID18 not in raw
    payload = json.loads(raw)
    assert payload.get(ID18_NAME, 0) >= 1
    # Unchecking the hit means the file is no longer written for that hit.
    scans[0].hits[0].enabled = False
    if not scans[0].will_write():
        skipped = write_scans(scans, tmp_path / "out2", engine=engine)
        assert skipped[0].skipped


def test_b1_qr_upright_rotated_and_multiple():
    qr = _qr_image()
    canvas = Image.new("RGB", (500, 280), "white")
    canvas.paste(qr, (20, 40))
    canvas.paste(qr.rotate(90, expand=True, fillcolor="white"), (280, 20))
    boxes = detect_qr_boxes(canvas)
    assert len(boxes) >= 2
    # Black-box the first code and confirm it no longer decodes as that payload.
    from doc_redactor.image_redactor import paint_image_boxes

    left, top, width, height = boxes[0]
    painted = paint_image_boxes(canvas, [boxes[0]])
    import zxingcpp

    cropped = painted.crop((left, top, left + width, top + height))
    results = list(zxingcpp.read_barcodes(cropped))
    payloads = [getattr(item, "text", "") for item in results]
    assert QR_PAYLOAD not in payloads


def test_b2_qr_labels_never_include_payload():
    assert QR_PAYLOAD not in qr_location_text(1, 1)
    assert "二维码 #1" in qr_location_text(1, 1)
    assert "证件照 #2" in photo_location_text(3, 2)
    qr = _qr_image(QR_PAYLOAD)
    from doc_redactor.image_redactor import visual_entities
    from doc_redactor.engine import RedactionEngine

    engine = _engine(detectors={QR_NAME})
    entities = visual_entities(qr, engine, page=1)
    for entity in entities:
        blob = json.dumps(entity, ensure_ascii=False)
        assert QR_PAYLOAD not in blob
        assert QR_PAYLOAD not in entity["text"]


def test_c1_face_box_expands_and_clips_without_eating_far_text():
    # 100x120 face in a 400x300 canvas; expansion must stay well short of x=350.
    box = expand_face_box((40, 40, 100, 120), 400, 300)
    assert box is not None
    left, top, width, height = box
    assert left <= 40
    assert top <= 40
    assert left + width >= 140
    assert top + height >= 160
    assert left + width < 350
    model = yunet_model_path()
    assert model.is_file()
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    assert digest == YUNET_SHA256
    assert model.stat().st_size == YUNET_SIZE


def test_c2_disabled_photo_hit_is_not_written(tmp_path: Path):
    image = Image.new("RGB", (200, 200), "white")
    src = tmp_path / "photo.png"
    image.save(src)
    hit_on = LocatedHit(
        hit_id=1, category=PHOTO_NAME, text="证件照 #1", location="证件照 #1",
        unit="image", boxes=[(10, 10, 40, 40)], rects=[], page=0, enabled=True,
    )
    hit_off = LocatedHit(
        hit_id=2, category=PHOTO_NAME, text="证件照 #2", location="证件照 #2",
        unit="image", boxes=[(120, 120, 40, 40)], rects=[], page=0, enabled=False,
    )
    scan = FileScan(path=src, kind=KIND_IMAGE, status="ok", hits=[hit_on, hit_off])
    assert scan.category_counts() == {PHOTO_NAME: 1}
    out = tmp_path / "out"
    results = write_scans([scan], out)
    dest = results[0].dest
    assert dest is not None
    painted = Image.open(dest)
    px_on = painted.getpixel((25, 25))
    px_off = painted.getpixel((140, 140))
    assert px_on[0] < 20 and px_on[1] < 20 and px_on[2] < 20
    assert px_off[0] > 200


def test_c3_manual_boxes_drive_counts_and_write(tmp_path: Path):
    src = tmp_path / "blank.png"
    Image.new("RGB", (120, 80), "white").save(src)
    hit = LocatedHit(
        hit_id=1, category=MANUAL_NAME, text="手动涂黑 #1", location="手动涂黑 #1",
        unit="image", boxes=[(10, 10, 30, 20)], rects=[], page=0,
    )
    scan = FileScan(path=src, kind=KIND_IMAGE, status="ok", hits=[hit], image=None)
    assert scan.will_write()
    assert scan.category_counts() == {MANUAL_NAME: 1}
    empty = FileScan(path=src, kind=KIND_IMAGE, status="ok", hits=[])
    assert not empty.will_write()
    results = write_scans([scan], tmp_path / "out")
    assert not results[0].skipped
    painted = Image.open(results[0].dest)
    assert painted.getpixel((20, 20))[0] < 20


def test_d1_pdf_rotation_maps_visual_box_to_unrotated_rect(tmp_path: Path):
    for rotation in (0, 90, 180, 270):
        doc = fitz.open()
        page = doc.new_page(width=300, height=200)
        # A known unrotated rect near the top-left of the media box.
        target = fitz.Rect(20, 20, 80, 80)
        page.draw_rect(target, color=(0, 0, 0), fill=(0, 0, 0))
        page.set_rotation(rotation)
        pix = render_page_pixmap(page, PREVIEW_DPI)
        # Locate the black square on the upright pixmap.
        import numpy as np

        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        rgb = arr[:, :, :3]
        mask = (rgb[:, :, 0] < 20) & (rgb[:, :, 1] < 20) & (rgb[:, :, 2] < 20)
        rows, cols = np.where(mask)
        assert len(rows) > 0, rotation
        box = (
            int(cols.min()),
            int(rows.min()),
            int(cols.max() - cols.min() + 1),
            int(rows.max() - rows.min() + 1),
        )
        rect = pixmap_box_to_pdf_rect(page, box, PREVIEW_DPI)
        # The inverse mapping should land back on the painted square.
        mapped = fitz.Rect(rect)
        assert mapped.intersects(target), (rotation, rect, target)
        # IoU-ish: mapped should largely overlap the 60x60 square.
        inter = fitz.Rect(mapped)
        inter.intersect(target)
        assert inter.get_area() / target.get_area() > 0.6, (rotation, rect)
        back = pdf_rect_to_pixmap_box(page, (target.x0, target.y0, target.x1, target.y1), PREVIEW_DPI)
        doc.close()


def test_e1_old_settings_upgrade_and_missing_watermark_defaults_off():
    old_names = [item.name for item in common_library() if item.name not in {ID18_NAME, ID15_NAME, LIB_QR, LIB_PHOTO}]
    flags = flags_from_names(old_names)
    by_name = {item.name: flag for item, flag in zip(common_library(), flags)}
    assert by_name[ID18_NAME] is True
    assert by_name[LIB_QR] is True
    assert by_name[LIB_PHOTO] is True
    assert by_name[ID15_NAME] is False
    raw_old = json.dumps({"library_checked": old_names, "remove_header_footer": True})
    assert parse_add_watermark(raw_old) is False
    assert parse_add_watermark(json.dumps({"add_watermark": True})) is True
    assert parse_add_watermark(json.dumps({"add_watermark": "yes"})) is False
    from doc_redactor.ruleset import library_item_to_rule

    legacy_rules = [library_item_to_rule(item, enabled=True) for item in common_library() if item.name in old_names]
    upgraded = upgrade_rules(legacy_rules, flags)
    names = {rule.name for rule in upgraded}
    assert ID18_NAME in names and LIB_QR in names and LIB_PHOTO in names
    assert ID15_NAME not in names  # default off, subitem not appended


def test_e2_cli_watermark_flags_default_off():
    from doc_redactor.cli import build_parser

    parser = build_parser()
    help_text = parser.format_help()
    assert "--watermark" in help_text
    assert "--no-watermark" in help_text
    assert "默认关" in help_text or "默认关闭" in help_text or "off" in help_text.lower() or "默认" in help_text
    args = parser.parse_args(["in.pdf", "-r", "rules.yaml", "-o", "out"])
    assert args.add_watermark is False
    args_on = parser.parse_args(["in.pdf", "-r", "rules.yaml", "-o", "out", "--watermark"])
    assert args_on.add_watermark is True
    args_off = parser.parse_args(["in.pdf", "-r", "rules.yaml", "-o", "out", "--no-watermark"])
    assert args_off.add_watermark is False


def test_e3_watermark_after_cleanup_pdf_and_images_only_when_writing(tmp_path: Path):
    src = tmp_path / "mark.pdf"
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((40, 80), f"ID {ID18}", fontsize=16, fontname="helv")
    page.insert_text((40, 40), "CONFIDENTIAL HEADER", fontsize=10, fontname="helv")
    doc.save(src)
    doc.close()
    engine = _engine()
    from doc_redactor.scan import scan_paths

    scans = scan_paths([src], engine)
    assert scans[0].will_write()
    out = tmp_path / "out"
    results = write_scans(scans, out, engine=engine, add_watermark=True)
    dest = results[0].dest
    assert dest is not None
    redacted = fitz.open(dest)
    text = "".join(page.get_text() for page in redacted)
    assert ID18 not in text
    # Watermark text is stamped; accept either extractable glyphs or visible pixels.
    pix = redacted[0].get_pixmap(dpi=120)
    redacted.close()
    arr = list(pix.samples)
    # A clean replaced page without a watermark would be nearly white + black redaction.
    mid = sum(1 for i in range(0, len(arr), pix.n) if 40 < arr[i] < 230)
    assert mid > 50 or WATERMARK_TEXT in text

    # 0-hit image is not written just because watermark is on.
    blank = tmp_path / "blank.png"
    Image.new("RGB", (40, 40), "white").save(blank)
    empty = FileScan(path=blank, kind=KIND_IMAGE, status="ok", hits=[])
    skipped = write_scans([empty], tmp_path / "skip", engine=engine, add_watermark=True)
    assert skipped[0].skipped
    assert skipped[0].dest is None

    # Images get a watermark when actually written; a plain Word path is not
    # handled by apply_pdf_watermark / apply_image_watermark.
    src_img = tmp_path / "hit.png"
    Image.new("RGB", (500, 400), "white").save(src_img)
    hit = LocatedHit(
        hit_id=1, category=MANUAL_NAME, text="手动涂黑 #1", location="手动涂黑 #1",
        unit="image", boxes=[(5, 5, 10, 10)], rects=[], page=0,
    )
    written = write_scans(
        [FileScan(path=src_img, kind=KIND_IMAGE, status="ok", hits=[hit])],
        tmp_path / "imgout",
        add_watermark=True,
    )
    assert written[0].dest is not None
    out_img = Image.open(written[0].dest)
    # The unpainted area should no longer be pure white once the watermark is on.
    samples = [out_img.getpixel((x, y)) for x in range(40, 460, 20) for y in range(40, 360, 20)]
    assert any(pixel != (255, 255, 255) for pixel in samples)


def test_f2_model_is_bundled_and_modules_do_not_call_network():
    path = yunet_model_path()
    assert path.name == YUNET_FILENAME
    assert YUNET_FILENAME in str(path)
    src_dir = Path(__file__).resolve().parents[1] / "src" / "doc_redactor"
    banned = ("requests.", "urllib.request", "httpx", "huggingface", "torch.hub")
    for name in ("detectors.py", "resources.py", "watermark.py", "idcard.py"):
        text = (src_dir / name).read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, (name, token)


def test_f3_meipass_and_packaging_declare_onnx(tmp_path: Path, monkeypatch):
    from doc_redactor import resources

    meipass = tmp_path / "中文目录" / "meipass"
    dest = meipass / "doc_redactor" / "models"
    dest.mkdir(parents=True)
    data = yunet_model_path().read_bytes()
    target = dest / YUNET_FILENAME
    target.write_bytes(data)
    monkeypatch.setattr(resources.sys, "_MEIPASS", str(meipass), raising=False)
    roots = bundled_roots()
    assert any(Path(root) == meipass or str(meipass) in str(root) for root in roots)
    found = resources.resolve_data("models", YUNET_FILENAME)
    assert found is not None
    assert found.resolve() == target.resolve()

    root = Path(__file__).resolve().parents[1]
    spec = (root / "doc-redactor.spec").read_text(encoding="utf-8")
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    assert YUNET_FILENAME in spec
    assert "zxingcpp" in spec
    assert "models/*.onnx" in pyproject
    assert "zxing-cpp" in pyproject
    assert "zxing-cpp" in requirements


def test_f1_window_minimum_is_1440x900_when_desktop_has_room(monkeypatch):
    from doc_redactor.gui.app import App, _desktop_client_area, create_root

    orig_platform = sys.platform
    is_win32 = orig_platform == "win32"
    monkeypatch.setattr("doc_redactor.gui.app._windows_client_area", lambda: (1920, 1000, 0, 0))
    monkeypatch.setattr("doc_redactor.gui.app._desktop_client_area", lambda _root: (1920, 1000, 0, 0))

    class _FakeRoot:
        def winfo_screenwidth(self):
            return 1280

        def winfo_screenheight(self):
            return 720

    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", "darwin")
    assert _desktop_client_area(_FakeRoot()) == (1280, 640, 0, 25)
    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", "linux")
    assert _desktop_client_area(_FakeRoot()) == (1280, 640, 0, 0)
    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", "win32")
    assert _desktop_client_area(_FakeRoot()) == (1920, 1000, 0, 0)
    monkeypatch.setattr("doc_redactor.gui.app.sys.platform", orig_platform)

    if is_win32 and not os.environ.get("DOC_REDACTOR_GUI_TESTS"):
        return

    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    try:
        app = App(root, dnd, shoot=True)
        root.update_idletasks()
        assert int(root.minsize()[0]) <= 960
        assert int(root.minsize()[1]) <= 640
        assert root.geometry().startswith("1440x900+")
        # Do not fold the three columns just because the window is 1440 wide.
        assert app.narrow is False
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    monkeypatch.setattr("doc_redactor.gui.app._desktop_client_area", lambda _root: (1024, 620, 0, 25))
    try:
        small_root, small_dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    try:
        App(small_root, small_dnd, shoot=True)
        small_root.update_idletasks()
        assert small_root.geometry().startswith("1024x620+")
        assert int(small_root.minsize()[0]) <= 960
        assert int(small_root.minsize()[1]) <= 620
    finally:
        try:
            small_root.destroy()
        except Exception:
            pass


def test_library_defaults_match_full_a_decisions():
    items = {item.name: item for item in common_library()}
    assert items[ID18_NAME].default_checked is True
    assert items[ID15_NAME].default_checked is False
    assert items[ID15_NAME].parent_name == ID18_NAME
    assert items[LIB_QR].default_checked is True
    assert items[LIB_PHOTO].default_checked is True
    names = [rule.name for rule in default_rules()]
    assert ID18_NAME in names and LIB_QR in names and LIB_PHOTO in names
    assert ID15_NAME not in names



def _shoot_app():
    pytest.importorskip("tkinter")
    from doc_redactor.gui.app import App, create_root

    try:
        root, dnd = create_root()
    except Exception as exc:
        pytest.skip(f"no display: {exc}")
    app = App(root, dnd, shoot=True)
    app.refresh = lambda: None
    return app, root


def test_toggle_manual_hit_does_not_flip_other_file(tmp_path: Path):
    app, root = _shoot_app()
    try:
        file_a = tmp_path / "a.png"
        file_b = tmp_path / "b.png"
        Image.new("RGB", (40, 40), "white").save(file_a)
        Image.new("RGB", (40, 40), "white").save(file_b)
        auto = LocatedHit(
            hit_id=1,
            category="项目号",
            text="AAA-0000-000",
            location="第 1 页",
            unit="page:1",
            boxes=[],
            rects=[],
            page=0,
            enabled=True,
        )
        scan_a = FileScan(path=file_a, kind=KIND_IMAGE, status="ok", hits=[auto])
        scan_b = FileScan(path=file_b, kind=KIND_IMAGE, status="ok", hits=[])
        app.scans = [scan_a, scan_b]
        app.add_manual_hit(scan_b, page=0, boxes=[(4, 4, 10, 10)], rects=[], unit="image")
        manual = scan_b.hits[0]
        assert manual.hit_id != auto.hit_id
        assert manual.category == MANUAL_NAME
        app.toggle_hit(manual.hit_id)
        assert auto.enabled is True
        assert manual.enabled is False
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def test_manual_hit_redo_restores_hit_and_counts(tmp_path: Path):
    app, root = _shoot_app()
    try:
        src = tmp_path / "blank.png"
        Image.new("RGB", (80, 60), "white").save(src)
        scan = FileScan(path=src, kind=KIND_IMAGE, status="ok", hits=[])
        app.scans = [scan]
        app.add_manual_hit(scan, page=0, boxes=[(8, 8, 20, 16)], rects=[], unit="image")
        assert len(scan.hits) == 1
        assert scan.category_counts() == {MANUAL_NAME: 1}
        app.undo_manual()
        assert scan.hits == []
        assert scan.category_counts() == {}
        app.redo_manual()
        assert len(scan.hits) == 1
        assert scan.hits[0].category == MANUAL_NAME
        assert scan.category_counts() == {MANUAL_NAME: 1}
        assert scan.will_write()
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def test_redact_image_skips_invalid_id18_checksum(monkeypatch):
    from doc_redactor.image_redactor import redact_image

    image = Image.new("RGB", (400, 80), "white")
    box = (20, 20, 200, 40)

    def fake_ocr(prepared, engine, config=None):
        return (
            [
                {
                    "category": ID18_NAME,
                    "text": ID18_BAD,
                    "start": 0,
                    "end": len(ID18_BAD),
                    "boxes": [box],
                }
            ],
            ID18_BAD,
            None,
        )

    monkeypatch.setattr("doc_redactor.image_redactor._ocr_entities", fake_ocr)
    redacted, counts = redact_image(image, _engine())
    assert counts.get(ID18_NAME, 0) == 0
    assert ID18_NAME not in counts
    pixel = redacted.getpixel((30, 30))
    assert pixel[0] > 200 and pixel[1] > 200 and pixel[2] > 200


def test_unchecked_new_library_item_stays_off_after_reload(tmp_path: Path):
    from doc_redactor.persist import load_session, rule_to_dict, save_session
    from doc_redactor.ruleset import library_item_to_rule

    old_names = [item.name for item in common_library() if item.name not in {ID18_NAME, ID15_NAME, LIB_QR, LIB_PHOTO}]
    old_rules = [library_item_to_rule(item, enabled=True) for item in common_library() if item.name in old_names]
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "output_dir": str(tmp_path / "out"),
                "library_checked": old_names,
                "rules": [rule_to_dict(rule) for rule in old_rules],
                "remove_header_footer": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    first = load_session(path=path)
    upgraded = {item.name: flag for item, flag in zip(common_library(), first.library_checked)}
    assert upgraded[ID18_NAME] is True
    assert upgraded[LIB_QR] is True
    assert upgraded[LIB_PHOTO] is True
    assert upgraded[ID15_NAME] is False

    flags = list(first.library_checked)
    qr_index = next(i for i, item in enumerate(common_library()) if item.name == LIB_QR)
    flags[qr_index] = False
    assert save_session(
        first.rules,
        flags,
        first.output_dir,
        path=path,
        remove_hf=first.remove_hf,
        add_watermark=first.add_watermark,
    )
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert LIB_QR not in saved["library_checked"]
    assert LIB_QR in saved["known_library_items"]

    again = load_session(path=path)
    after = {item.name: flag for item, flag in zip(common_library(), again.library_checked)}
    assert after[LIB_QR] is False
    assert after[ID18_NAME] is True
    assert after[LIB_PHOTO] is True
    assert after[ID15_NAME] is False
