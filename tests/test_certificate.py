import pymupdf
from PIL import Image, ImageDraw

from doc_redactor.detectors import detect_photo_boxes
from doc_redactor.image_redactor import detect_id18_boxes
from doc_redactor.scan import scan_path, write_scans
from doc_redactor.ruleset import RuleSet, default_rules


def test_number_retries_skip_empty_page(monkeypatch):
    import pytesseract

    def unnecessary(*args, **kwargs):
        raise AssertionError("空白页不应重复识别身份证号")

    monkeypatch.setattr(pytesseract, "image_to_data", unnecessary)
    assert detect_id18_boxes(Image.new("RGB", (900, 1100), "white")) == []


def test_frameless_pixelated_portrait_and_round_seal():
    page = Image.new("RGB", (780, 1100), "white")
    draw = ImageDraw.Draw(page)
    draw.ellipse((60, 50, 200, 190), outline="red", width=7)
    draw.rectangle((450, 180, 545, 280), fill="black")
    draw.rectangle((460, 210, 535, 305), fill=(254, 210, 180))
    draw.rectangle((480, 300, 515, 330), fill=(233, 182, 155))
    boxes = detect_photo_boxes(page)
    assert any(x <= 450 and y <= 180 and x+w >= 545 and y+h >= 330 for x, y, w, h in boxes)
    assert all(x > 200 for x, y, w, h in boxes)


def test_certificate_scan_from_chinese_install_folder(tmp_path, monkeypatch):
    import sys
    from doc_redactor.resources import yunet_model_path

    model = yunet_model_path()
    bundle = tmp_path / "脱敏 工具"
    models = bundle / "doc_redactor" / "models"
    models.mkdir(parents=True)
    (models / model.name).write_bytes(model.read_bytes())
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    source = tmp_path / "license.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 80), "DOB: 1997-09-19")
        doc.save(source)
    engine = RuleSet.desktop(default_rules()).to_engine()
    scan = scan_path(source, engine)
    assert not scan.blocked_reason
    assert any(hit.category == "出生日期" for hit in scan.hits)


def test_desktop_birth_dates_are_contextual():
    engine = RuleSet.desktop(default_rules()).to_engine()
    for field, value in [
        ("出生年月", "1997.09.19"), ("出 生 日 期", "1997 年 9 月 19 日"),
        ("出生年月日", "1997年9月"), ("Date of Birth", "1997-09-19"),
        ("DOB", "19/09/1997"), ("出生年份", "1997"), ("出生年月", "199709"),
    ]:
        hits = engine.find_hits(f"{field}：{value}  签发日期：2020-01-02")
        assert [(hit.category, hit.text) for hit in hits] == [("出生日期", value)]


def test_result_header_and_name_follow_each_scan(tmp_path):
    engine = RuleSet.desktop(default_rules()).to_engine()
    scans = []
    for i, label in enumerate(["DOB", "Signed"]):
        path = tmp_path / f"{i}.pdf"
        with pymupdf.open() as doc:
            for rotation in (0, 90, 180, 270):
                page = doc.new_page()
                page.insert_text((50, 80), f"{label}: 1997-09-19")
                page.set_rotation(rotation)
            doc.save(path)
        scans.append(scan_path(path, engine))
    results = write_scans(scans, tmp_path / "out", engine=engine, classify=True, add_watermark=True)
    for result, status in zip(results, ["敏感", "非敏感"], strict=True):
        assert not result.error and result.dest and result.report
        for file in (result.dest, result.report):
            assert file.name.startswith(f"【已处理-{status}】")
        with pymupdf.open(result.dest) as doc:
            for page in doc:
                assert ("1997-09-19" in page.get_text()) == (status == "非敏感")
                marks = page.search_for(f"已处理-{status}")
                assert len(marks) == 1 and (marks[0] * page.rotation_matrix).y1 < 30
    for hit in scans[0].hits:
        hit.enabled = False
    assert write_scans(scans[:1], tmp_path / "off", classify=True)[0].skipped


def test_scan_masks_date_when_digits_are_unreadable(monkeypatch):
    from doc_redactor import image_redactor as raster

    data = dict(text=["出", "生日", "期", "签发日期"], left=[10, 30, 70, 10],
                top=[40, 40, 40, 100], width=[19, 39, 20, 80], height=[20]*4)
    monkeypatch.setattr(raster, "_ocr_entities", lambda *args: ([], "出 生日 期 签发日期", data))
    monkeypatch.setattr(raster, "require_tesseract", lambda: None)
    page = Image.new("RGB", (650, 400), "white")
    engine = RuleSet.desktop([]).to_engine()
    painted, counts = raster.redact_image(page, engine)
    assert counts == {"出生日期": 1}
    assert painted.getpixel((255, 50)) == (0, 0, 0)
    assert painted.getpixel((255, 110)) == (255, 255, 255)


def test_only_completed_checks_get_result_labels(tmp_path):
    from doc_redactor.scan import FileScan, KIND_IMAGE

    src = tmp_path / "pending.png"
    Image.new("RGB", (100, 100), "white").save(src)
    pending = FileScan(path=src, kind=KIND_IMAGE, status="nohit")
    result, = write_scans([pending], tmp_path / "out", classify=True)
    assert result.skipped and result.dest is None


def test_sparse_form_is_not_a_damaged_qr(monkeypatch):
    import cv2
    import numpy as np

    from doc_redactor.detectors import detect_qr_boxes

    class AmbiguousCode:
        def detectAndDecodeMulti(self, pixels):
            return False, (), None, ()

        def detect(self, pixels):
            return True, np.array([[[40, 40], [220, 40], [220, 220], [40, 220]]])

    monkeypatch.setattr(cv2, "QRCodeDetector", AmbiguousCode)
    page = Image.new("RGB", (260, 260), "white")
    draw = ImageDraw.Draw(page)
    for y in range(40, 221, 30):
        draw.line((40, y, 220, y), fill="black", width=1)
    assert not detect_qr_boxes(page)


def test_retained_hit_requires_review_even_with_old_prefix(tmp_path):
    from doc_redactor.engine import WordlistRule, build_engine

    engine = build_engine([], [WordlistRule("药名", ["Fictizumab", "Othermab"], True)])
    src = tmp_path / "study.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 80), "Fictizumab and Othermab")
        doc.save(src)
    scan = scan_path(src, engine)
    scan.hits[0].enabled = False
    result, = write_scans([scan], tmp_path / "out", classify=True, engine=engine,
                          add_watermark=True, prefix="[已处理-非敏感] 研究")
    assert result.dest and result.dest.name.startswith("【需复核】研究 ")
    with pymupdf.open(result.dest) as doc:
        assert "需复核" in doc[0].get_text()
