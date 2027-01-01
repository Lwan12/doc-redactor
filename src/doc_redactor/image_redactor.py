"""Raster redaction via Presidio's image engines and pytesseract.

ImageAnalyzerEngine / ImageRedactorEngine receive this project's AnalyzerEngine,
so OCR does not construct the default engine and does not download a spaCy model.
Language is chi_sim+eng. Hits are replaced with opaque pixels.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from PIL import Image, ImageFilter

from doc_redactor.engine import RedactionEngine
from doc_redactor.export_style import is_certificate_export
from doc_redactor.tesseract_cmd import find_tesseract, ocr_image_to_data, require_tesseract

_OCR_LANG = "chi_sim+eng"
_PAD = 4
# A one-word logo is smaller than a scanned page. Default page segmentation
# returns no text for it. A 2x single-block pass is only worth trying there.
_SMALL_LOGO_MAX_SIDE = 800


def redact_image_file(
    src: Path, dest: Path, engine: RedactionEngine, *, add_watermark: bool = False
) -> dict[str, int]:
    _refuse_same_path(src, dest)
    with Image.open(src) as opened:
        opened.load()
        redacted, counts = redact_image(opened, engine, add_watermark=add_watermark)
    if not counts:
        return counts
    dest.parent.mkdir(parents=True, exist_ok=True)
    _save_image(redacted, dest)
    return counts


def analyze_image_entities(
    image: Image.Image,
    engine: RedactionEngine,
    *,
    visual: bool = True,
    _ocr_out: dict | None = None,
) -> list[dict]:
    """Return unique entities with OCR snippet and bounding boxes.

    Each item: category, text, start, end, boxes (list of left, top, width, height).
    """
    require_tesseract()
    prepared = _to_rgb(image)
    entities, ocr_text, ocr_dict = _ocr_entities(prepared, engine)
    scale = 1.0
    if not (entities or ocr_text.strip() or max(prepared.size) > _SMALL_LOGO_MAX_SIDE):
        scaled = prepared.resize(
            (prepared.width * 2, prepared.height * 2),
            Image.Resampling.LANCZOS,
        )
        entities, ocr_text, ocr_dict = _ocr_entities(scaled, engine, config="--psm 6")
        scale = 0.5
        for item in entities:
            item["boxes"] = [_halve_box(box) for box in item["boxes"]]
    entities = _filter_id_entities(entities)
    from doc_redactor.idcard import ID18_NAME

    if engine.category_enabled(ID18_NAME):
        # Always merge checksum-valid 18-digit windows from the same OCR
        # string. A bounded regex hit must not hide a second number on the page.
        entities.extend(_id18_from_ocr_dict(ocr_text, ocr_dict, entities, prepared.size, scale=scale))
        ctx_dict = ocr_dict if scale == 1.0 else None
        ctx_text = ocr_text if scale == 1.0 else ""
        strips = None
        if not any(item.get("category") == ID18_NAME for item in entities):
            if min(prepared.size) >= 400:
                strips = _number_strips(prepared)
            entities.extend(
                _id18_image_entities(
                    prepared,
                    entities,
                    ocr_dict=ctx_dict,
                    ocr_text=ctx_text,
                    strips=strips,
                )
            )
        # Field label is enough to paint the value even when digit OCR fails the check.
        entities.extend(_id18_from_field_label(ocr_dict, entities, prepared.size, scale=scale))
        if not any(item["category"] == ID18_NAME for item in entities):
            entities.extend(_retry_id_rows(prepared, ocr_dict=ctx_dict, strips=strips))
    if engine.category_enabled("出生日期") and ocr_dict:
        _cover_birth_fields(ocr_dict, entities, prepared.size, scale)
        if (not any(item["category"] == "出生日期" for item in entities)
                and min(prepared.size) >= 800 and len(re.findall("[一-鿿]", ocr_text)) < 10):
            entities.extend(_sideways_fields(prepared, engine))
    if _ocr_out is not None:
        upright = _is_upright_ocr(ocr_dict)
        _ocr_out["upright"] = upright
        _ocr_out["ocr_dict"] = ocr_dict
    else:
        upright = _is_upright_ocr(ocr_dict) if visual else False
    if visual:
        orientations = (0,) if upright else (0, 90, 180, 270)
        entities.extend(visual_entities(prepared, engine, orientations=orientations))
    return entities


def _boxes_overlap(a, b, overlap: float = 0.3) -> bool:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    inter = max(0, min(ax0 + aw, bx0 + bw) - max(ax0, bx0)) * max(0, min(ay0 + ah, by0 + bh) - max(ay0, by0))
    if inter <= 0:
        return False
    return inter / min(aw * ah, bw * bh) >= overlap



def _id18_from_ocr_dict(
    ocr_text: str,
    ocr_dict: dict | None,
    existing: list[dict],
    size: tuple[int, int],
    *,
    scale: float = 1.0,
) -> list[dict]:
    """Turn every checksum-valid 18-digit span in OCR text into a paint box."""
    from doc_redactor.geometry import clip_box
    from doc_redactor.idcard import ID18_NAME, is_plausible_id18, valid_id18_spans

    if not ocr_text or not ocr_dict:
        return []
    # Image OCR often invents a checksum-valid 18-digit window from other
    # form numbers; require a real calendar date in positions 7-14 as well.
    spans = [
        (start, end)
        for start, end in valid_id18_spans(ocr_text)
        if is_plausible_id18(ocr_text[start:end])
    ]
    if not spans:
        return []
    words = ocr_dict.get("text") or []
    intervals: list[tuple[int, int, tuple[int, int, int, int] | None]] = []
    pos = 0
    for index, word in enumerate(words):
        if index:
            pos += 1  # same space join as TesseractOCR.get_text_from_ocr_dict
        start = pos
        token = word or ""
        pos += len(token)
        try:
            box_w, box_h = int(ocr_dict["width"][index]), int(ocr_dict["height"][index])
            box = (int(ocr_dict["left"][index]), int(ocr_dict["top"][index]), box_w, box_h)
        except (KeyError, IndexError, TypeError, ValueError):
            box = None
        else:
            if box_w <= 0 or box_h <= 0:
                box = None
        intervals.append((start, pos, box))
    already = [box for item in existing if item.get("category") == ID18_NAME for box in item.get("boxes") or []]
    width, height = size
    added = []
    pad = 2
    for start, end in spans:
        group = [box for s, e, box in intervals if box and e > start and s < end]
        if not group:
            continue
        x0 = min(box[0] for box in group)
        y0 = min(box[1] for box in group)
        x1 = max(box[0] + box[2] for box in group)
        y1 = max(box[1] + box[3] for box in group)
        box = clip_box((x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad), width if scale == 1 else int(width / scale), height if scale == 1 else int(height / scale))
        if box and scale != 1:
            box = clip_box(
                (int(box[0] * scale), int(box[1] * scale), int(box[2] * scale), int(box[3] * scale)),
                width,
                height,
            )
        if not box or any(_boxes_overlap(box, other) for other in already):
            continue
        already.append(box)
        added.append(
            {
                "category": ID18_NAME,
                "text": ocr_text[start:end],
                "start": start,
                "end": end,
                "boxes": [box],
            }
        )
    return added


def _id18_image_entities(
    image: Image.Image,
    existing: list[dict],
    *,
    ocr_dict: dict | None = None,
    ocr_text: str = "",
    strips=None,
) -> list[dict]:
    """Extra pass for faint, struck-through, or embedded 18-digit numbers."""
    from doc_redactor.idcard import ID18_NAME

    already = [box for item in existing if item.get("category") == ID18_NAME for box in item.get("boxes") or []]
    added = []
    for box, snippet in detect_id18_boxes(image, ocr_dict=ocr_dict, ocr_text=ocr_text, strips=strips):
        if any(_boxes_overlap(box, other) for other in already):
            continue
        already.append(box)
        added.append(
            {
                "category": ID18_NAME,
                "text": snippet,
                "start": 0,
                "end": 0,
                "boxes": [box],
            }
        )
    return added



def _same_line_box(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ay = a[1] + a[3] / 2
    by = b[1] + b[3] / 2
    return abs(ay - by) <= max(8, 0.75 * max(a[3], b[3]))


def _iter_ocr_words(ocr_dict: dict) -> list[tuple[tuple[int, int, int, int], str]]:
    words: list[tuple[tuple[int, int, int, int], str]] = []
    texts = ocr_dict.get("text") or []
    for index, raw in enumerate(texts):
        token = (raw or "").strip()
        if not token:
            continue
        try:
            box_w, box_h = int(ocr_dict["width"][index]), int(ocr_dict["height"][index])
            box = (int(ocr_dict["left"][index]), int(ocr_dict["top"][index]), box_w, box_h)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if box_w <= 0 or box_h <= 0:
            continue
        words.append((box, token))
    return words


def _cover_birth_fields(data, entities, size, scale):
    """Cover the printed value when a line or stamp breaks the date digits."""
    from doc_redactor.geometry import clip_box

    words = _iter_ocr_words(data)
    for index, (first, token) in enumerate(words):
        if not token.startswith("出"):
            continue
        label = ""
        for box, part in words[index:index + 6]:
            if not _same_line_box(first, box):
                break
            label += part
            if not re.fullmatch(r"出生(?:日期|年月日?)[:：;；]?", label):
                continue
            height = first[3]
            left = box[0] + box[2]
            # Allow a gap before an underlined date. A neighbouring field
            # on the same row bounds the mask, even on a two-column scan.
            right = left + 12 * height
            for other, text in words[index+1:]:
                if other[0] <= left or not _same_line_box(first, other):
                    continue
                if re.match(r"性别|姓名|民族|籍贯|签发|有效|证件|工作|电话", text):
                    right = min(right, other[0])
                elif text in ("月", "日") and other[0] < left + 28 * height:
                    right = max(right, other[0] + other[2] + height // 3)
            raw = (left, first[1] - height // 3, right - left, int(height * 1.75))
            field = clip_box(tuple(round(v * scale) for v in raw), *size)
            if field:
                for item in entities:
                    if item["category"] == "出生日期" and any(_boxes_overlap(field, b) for b in item["boxes"]):
                        item["boxes"].append(field)
                        break
                else:
                    entities.append(dict(category="出生日期", text="出生日期", boxes=[field], start=0, end=0))
            break


def _sideways_fields(image, engine):
    """Retry sparse, sideways certificate text at reading resolution."""
    from doc_redactor.detectors import map_box_from_rotated
    from doc_redactor.idcard import ID18_NAME

    small = image.copy()
    small.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
    for angle in (90, 270):
        work = small.rotate(angle, expand=True).convert("L").filter(ImageFilter.GaussianBlur(1))
        data = ocr_image_to_data(work, lang=_OCR_LANG, config="--psm 11")
        if not data or not data.get("text"):
            continue
        found = []
        scale = image.height / work.width
        size = (image.height, image.width)
        _cover_birth_fields(data, found, size, scale)
        if engine.category_enabled(ID18_NAME):
            text = " ".join(data["text"])
            found.extend(_id18_from_ocr_dict(text, data, found, size, scale=scale))
            found.extend(_id18_from_field_label(data, found, size, scale=scale))
        if found:
            for item in found:
                item["boxes"] = [map_box_from_rotated(box, angle, *image.size) for box in item["boxes"]]
            return found
    return []


_ID18_LABEL_ANCHORS = ("身份证号", "身份证", "身份")
_ID18_LABEL_CONTINUATIONS = frozenset({"证", "号", "证号", "号码"})


def _id18_from_field_label(
    ocr_dict: dict | None,
    existing: list[dict],
    size: tuple[int, int],
    *,
    scale: float = 1.0,
) -> list[dict]:
    """Paint the value on a printed 身份证号 row even if digit OCR fails the check.

    The label may be split across tokens (身份 / 证 / 号). The box starts after
    the label and stops before a large gap so a right-hand column is not painted.
    """
    from doc_redactor.geometry import clip_box
    from doc_redactor.idcard import ID18_NAME

    if not ocr_dict:
        return []
    words = _iter_ocr_words(ocr_dict)
    # Chinese OCR may emit one character per token.
    for i, (first, text) in enumerate(words[:-1]):
        second, part = words[i + 1]
        if (text == "身" and part.startswith("份") and _same_line_box(first, second)
                and 0 < second[0] - first[0] <= 2 * first[3]):
            words[i + 1] = (second, text + part)
    anchors = [(box, text) for box, text in words if any(marker in text for marker in _ID18_LABEL_ANCHORS)]
    if not anchors:
        return []
    already = [box for item in existing if item.get("category") == ID18_NAME for box in item.get("boxes") or []]
    width, height = size
    clip_w = width if scale == 1 else int(width / scale)
    clip_h = height if scale == 1 else int(height / scale)
    added: list[dict] = []
    used: list[tuple[int, int, int, int]] = []
    for anchor_box, _anchor_text in anchors:
        if any(_boxes_overlap(anchor_box, other, overlap=0.5) for other in used):
            continue
        label_boxes = [anchor_box]
        growing = True
        while growing:
            growing = False
            right = max(box[0] + box[2] for box in label_boxes)
            char_w = max(8, int(sum(box[3] for box in label_boxes) / len(label_boxes) * 0.7))
            for box, text in words:
                if any(_boxes_overlap(box, owned, overlap=0.5) for owned in label_boxes):
                    continue
                if not _same_line_box(box, anchor_box):
                    continue
                if text not in _ID18_LABEL_CONTINUATIONS and not any(
                    marker in text for marker in _ID18_LABEL_ANCHORS
                ):
                    continue
                gap = box[0] - right
                # Continuations may start inside a wide "身份" box and stick out.
                if gap <= 3 * char_w and box[0] + box[2] > right - 4:
                    label_boxes.append(box)
                    growing = True
                    break
        used.extend(label_boxes)
        label_right = max(box[0] + box[2] for box in label_boxes)
        label_top = min(box[1] for box in label_boxes)
        label_bottom = max(box[1] + box[3] for box in label_boxes)
        label_h = max(1, label_bottom - label_top)
        char_w = max(8, int(0.6 * label_h))
        gap_limit = 3 * char_w
        line_ref = (label_boxes[0][0], label_top, 1, label_h)
        candidates = []
        for box, _text in words:
            if any(_boxes_overlap(box, owned, overlap=0.5) for owned in label_boxes):
                continue
            if not _same_line_box(box, line_ref):
                continue
            if box[0] + box[2] <= label_right:
                continue
            candidates.append(box)
        candidates.sort(key=lambda item: item[0])
        value_boxes: list[tuple[int, int, int, int]] = []
        column_x = None
        cursor = label_right
        for box in candidates:
            if box[0] - cursor > gap_limit and not (
                not value_boxes and box[0] - cursor <= 5 * label_h and box[2] >= 4 * label_h
            ):
                column_x = box[0]
                break
            value_boxes.append(box)
            cursor = max(cursor, box[0] + box[2])
        est_right = label_right + 18 * char_w
        if value_boxes:
            right = max(est_right, max(box[0] + box[2] for box in value_boxes))
            top = min(label_top, min(box[1] for box in value_boxes))
            bottom = max(label_bottom, max(box[1] + box[3] for box in value_boxes))
        else:
            right = est_right
            top = label_top
            bottom = label_bottom
        if column_x is not None:
            right = min(right, column_x - 4)
        else:
            right += 6
        if right <= label_right + 8:
            continue
        # Values are often a little taller/lower than the label glyphs.
        vpad = max(1, round(0.10 * label_h))
        box = clip_box((label_right, top - vpad, right - label_right, bottom - top + 2 * vpad), clip_w, clip_h)
        if box and scale != 1:
            box = clip_box(
                (int(box[0] * scale), int(box[1] * scale), int(box[2] * scale), int(box[3] * scale)),
                width,
                height,
            )
        if not box or box[2] < 8:
            continue
        if any(_boxes_overlap(box, other) for other in already):
            continue
        already.append(box)
        added.append(
            {
                "category": ID18_NAME,
                "text": ID18_NAME,
                "start": 0,
                "end": 0,
                "boxes": [box],
            }
        )
    return added


def _number_strips(image: Image.Image):
    """Pack long text rows for digit retries, keeping their source coordinates."""
    import cv2
    import numpy as np

    gray = np.asarray(image.convert("L"))
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                cv2.THRESH_BINARY_INV, 31, 12)
    gap = max(21, image.width // 70)
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, gap), np.uint8))
    contours, _ = cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    strips = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if h < 7 or w < max(80, 5 * h):
            continue
        # A straight border cannot contain a number.
        if np.count_nonzero(np.diff(ink[y:y+h, x:x+w], axis=1)) < 8 * h:
            continue
        pad = h // 2
        rect = (max(0, x-pad), max(0, y-pad), min(image.width, x+w+pad), min(image.height, y+h+pad))
        crop = image.crop(rect)
        width = round(64 * crop.width / crop.height)
        strips.append((rect, crop.resize((width, 64), Image.Resampling.LANCZOS)))
    return strips


_CJK_ID_LABEL_CHARS = frozenset("身份证号")
_ID_LABEL_TOKENS = frozenset(("ID", "ID:", "ID：", "NO", "NO.", "NO:"))
_ID_WORD_RE = re.compile(r"(?<![A-Za-z])ID(?![A-Za-z])", re.IGNORECASE)
_DIGIT_X_RUN_RE = re.compile(r"[0-9Xx\uff10-\uff19\uff38\uff58]{5,}")


def _is_id_label_token(token: str) -> bool:
    if any(ch in _CJK_ID_LABEL_CHARS for ch in token):
        return True
    if token.upper() in _ID_LABEL_TOKENS:
        return True
    return _ID_WORD_RE.search(token) is not None


def _is_upright_ocr(ocr_dict: dict | None) -> bool:
    """True when primary OCR already found >= 8 confident upright tokens."""
    if not ocr_dict:
        return False
    texts = ocr_dict.get("text") or []
    confs = ocr_dict.get("conf") or []
    good = 0
    for index, raw in enumerate(texts):
        token = (raw or "").strip()
        if not token:
            continue
        try:
            conf = float(confs[index])
        except (IndexError, TypeError, ValueError):
            continue
        if conf >= 55 and (
            len(token) >= 2
            or any(ch.isalpha() or "\u4e00" <= ch <= "\u9fff" for ch in token)
        ):
            good += 1
            if good >= 8:
                return True
    return False


def _prune_non_digit_strips(strips, ocr_dict: dict | None):
    """Drop strips cleanly covered by confident non-digit, non-ID-label prose."""
    if not ocr_dict or not strips:
        return strips
    texts = ocr_dict.get("text") or []
    confs = ocr_dict.get("conf") or []
    lefts = ocr_dict.get("left") or []
    tops = ocr_dict.get("top") or []
    widths = ocr_dict.get("width") or []
    heights = ocr_dict.get("height") or []
    tokens = []
    for index, raw in enumerate(texts):
        token = (raw or "").strip()
        if not token:
            continue
        try:
            bw, bh = int(widths[index]), int(heights[index])
            bx, by = int(lefts[index]), int(tops[index])
        except (IndexError, TypeError, ValueError):
            continue
        if bw <= 0 or bh <= 0:
            continue
        try:
            conf = float(confs[index])
        except (IndexError, TypeError, ValueError):
            conf = -1.0
        digit_count = sum(1 for ch in token if ch.isdigit())
        is_risky_token = _is_id_label_token(token) or _DIGIT_X_RUN_RE.search(token) is not None
        tokens.append((bx, by, bx + bw, by + bh, conf, digit_count, is_risky_token))
    if not tokens:
        return strips

    kept = []
    for item in strips:
        sx0, sy0, sx1, sy1 = item[0]
        sw = max(1, sx1 - sx0)
        sh = max(1, sy1 - sy0)
        strip_area = sw * sh
        has_risky = False
        strip_digits = 0
        cov_area = 0
        x_spans: list[tuple[int, int]] = []
        for tx0, ty0, tx1, ty1, conf, digit_count, is_risky_token in tokens:
            ix0 = max(sx0, tx0)
            iy0 = max(sy0, ty0)
            ix1 = min(sx1, tx1)
            iy1 = min(sy1, ty1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            if is_risky_token:
                has_risky = True
                break
            strip_digits += digit_count
            if strip_digits >= 6:
                has_risky = True
                break
            if conf >= 65:
                cov_area += (ix1 - ix0) * (iy1 - iy0)
                x_spans.append((ix0, ix1))
        if not has_risky and x_spans:
            x_spans.sort()
            merged_w = 0
            cur_s, cur_e = x_spans[0]
            for s, e in x_spans[1:]:
                if s <= cur_e:
                    if e > cur_e:
                        cur_e = e
                else:
                    merged_w += cur_e - cur_s
                    cur_s, cur_e = s, e
            merged_w += cur_e - cur_s
            if cov_area >= 0.70 * strip_area or merged_w >= 0.70 * sw:
                continue
        kept.append(item)
    return kept


def _retry_id_rows(
    image: Image.Image,
    *,
    ocr_dict: dict | None = None,
    strips=None,
) -> list[dict]:
    """Read a short label and its separated, faint number as a single row."""
    if image.width < 240 or image.height < 120:
        return []
    if strips is None:
        strips = _number_strips(image)
    if ocr_dict:
        strips = _prune_non_digit_strips(strips, ocr_dict)
    found = []
    for (x, y, end, base), _ in strips:
        height = base - y
        if not 5 * height <= end - x <= 12 * height:
            continue
        # The label can be too fragmented to form a strip of its own.
        left = max(0, x - 5 * height)
        pad = int(height * 0.15)
        top = max(0, y - pad)
        row = image.crop((left, top, end, min(image.height, base + pad)))
        data = ocr_image_to_data(row, lang=_OCR_LANG, config="--psm 7")
        if not data or not data.get("text"):
            continue
        for hit in _id18_from_field_label(data, [], row.size):
            # Keep the whole digit run even when OCR loses the last few digits.
            bx, by, w, h = hit["boxes"][0]
            start = left + bx
            if start < x and start + w > x:
                inset = height // 4
                upper = min(top + by, y + inset)
                lower = max(top + by + h, base - inset)
                hit["boxes"] = [(start, upper, end - start, lower - upper)]
            else:
                hit["boxes"] = [(start, top + by, w, h)]
            found.append(hit)
    return found


def detect_id18_boxes(
    image: Image.Image,
    *,
    ocr_dict: dict | None = None,
    ocr_text: str = "",
    strips=None,
) -> list[tuple[tuple[int, int, int, int], str]]:
    """Locate checksum-valid 18-digit numbers on a raster, including rotated pages."""
    from doc_redactor.detectors import map_box_from_rotated
    from doc_redactor.geometry import clip_box
    from doc_redactor.idcard import is_plausible_id18

    prepared = _to_rgb(image)
    orig_w, orig_h = prepared.size
    found: list[tuple[tuple[int, int, int, int], str]] = []
    # A corner QR or icon is too small to hold a readable 18-digit line.
    if min(orig_w, orig_h) < 400:
        return []

    def variants(src: Image.Image) -> list[Image.Image]:
        import cv2
        import numpy as np

        gray = np.asarray(src.convert("L"))
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        out = [Image.fromarray(clahe).convert("RGB"), src]
        binary = cv2.adaptiveThreshold(clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
        # Drop long horizontal strokes that often strike through handwritten numbers.
        inv = 255 - binary
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, src.width // 40), 1))
        strokes = cv2.morphologyEx(inv, cv2.MORPH_OPEN, kernel)
        if np.any(strokes):
            cleaned = cv2.bitwise_or(binary, strokes)
            out.append(Image.fromarray(cleaned).convert("RGB"))
        return out

    def boxes_from(src: Image.Image, config: str) -> list[tuple[tuple[int, int, int, int], str]]:
        data = ocr_image_to_data(src, lang="eng", config=config)
        texts = data.get("text") or [] if data else []
        n = len(texts)
        items = []
        for i in range(n):
            raw = texts[i] or ""
            digits = "".join(ch for ch in raw if ch.isdigit() or ch in "Xx")
            if not digits:
                continue
            w, h = int(data["width"][i]), int(data["height"][i])
            if w <= 0 or h <= 0:
                continue
            items.append(((int(data["left"][i]), int(data["top"][i]), w, h), digits))
        if not items:
            return []
        # Only glue digits that sit on the same baseline. Concatenating every
        # number on the page invents false 18-digit windows whose union box
        # can cover a whole column.
        items.sort(key=lambda item: (item[0][1], item[0][0]))
        lines: list[list[tuple[tuple[int, int, int, int], str]]] = []
        for item in items:
            placed = False
            for line in lines:
                if _same_line_box(line[0][0], item[0]):
                    line.append(item)
                    placed = True
                    break
            if not placed:
                lines.append([item])
        hits = []
        for line in lines:
            line.sort(key=lambda item: item[0][0])
            compact = "".join(text for _box, text in line)
            char_boxes = []
            for box, text in line:
                for _ch in text:
                    char_boxes.append(box)
            index = 0
            while index + 18 <= len(compact):
                window = compact[index : index + 18]
                if is_plausible_id18(window):
                    group = char_boxes[index : index + 18]
                    x0 = min(b[0] for b in group)
                    y0 = min(b[1] for b in group)
                    x1 = max(b[0] + b[2] for b in group)
                    y1 = max(b[1] + b[3] for b in group)
                    pad = 3
                    box = clip_box((x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad), src.width, src.height)
                    if box:
                        hits.append((box, window))
                    index += 18
                else:
                    index += 1
        return hits

    upright = _is_upright_ocr(ocr_dict)
    angles = (0,) if upright else (0, 90)
    turns = (0,) if upright else (0, 180)
    digits = "--psm 6 -c tessedit_char_whitelist=0123456789Xx"
    for angle in angles:
        if angle == 0:
            cur_strips = strips if strips is not None else _number_strips(prepared)
            if ocr_dict:
                cur_strips = _prune_non_digit_strips(cur_strips, ocr_dict)
        else:
            work = prepared.rotate(angle, expand=True)
            cur_strips = _number_strips(work)
        if not cur_strips:
            continue
        for offset in range(0, len(cur_strips), 64):
            batch = cur_strips[offset : offset + 64]
            canvas = Image.new("RGB", (max(row.width for _, row in batch), 64 * len(batch)), "white")
            for index, (_, row) in enumerate(batch):
                canvas.paste(row, (0, 64 * index))
            for variant in variants(canvas):
                for turn in turns:
                    view = variant if not turn else variant.rotate(turn)
                    for box, snippet in boxes_from(view, digits):
                        x, y, w, h = map_box_from_rotated(box, turn, *canvas.size)
                        index = (y + h // 2) // 64
                        (left, top, right, bottom), row = batch[index]
                        sx, sy = (right - left) / row.width, (bottom - top) / 64
                        source = (
                            left + int(x * sx),
                            top + int((y - index * 64) * sy),
                            int(w * sx) + 2,
                            int(h * sy) + 2,
                        )
                        mapped = map_box_from_rotated(source, angle, orig_w, orig_h)
                        if mapped:
                            found.append((mapped, snippet))
                if found:
                    break
        if found:
            break
    # Dedupe by box overlap.
    kept: list[tuple[tuple[int, int, int, int], str]] = []
    for box, snippet in found:
        if any(_boxes_overlap(box, other[0]) for other in kept):
            continue
        kept.append((box, snippet))
    return kept


def _filter_id_entities(entities: list[dict]) -> list[dict]:
    from doc_redactor.idcard import ID15_NAME, ID18_NAME, is_id15, is_plausible_id18, valid_id18_spans

    text = ""
    # Reconstructing full OCR text is unnecessary: validate each entity's own text.
    kept = []
    for item in entities:
        category = item.get("category")
        snippet = item.get("text") or ""
        if category == ID18_NAME:
            if is_plausible_id18(snippet):
                kept.append(item)
            continue
        if category == ID15_NAME:
            if is_id15(snippet):
                kept.append(item)
            continue
        kept.append(item)
    return kept


def visual_entities(
    image: Image.Image,
    engine: RedactionEngine,
    *,
    page: int = 1,
    orientations: tuple[int, ...] = (0, 90, 180, 270),
) -> list[dict]:
    from doc_redactor.detectors import PHOTO_NAME, QR_NAME, detect_visual_boxes, photo_location_text, qr_location_text

    detectors = getattr(engine, "detectors", set()) or set()
    found = detect_visual_boxes(
        image,
        find_qr=QR_NAME in detectors,
        find_photo=PHOTO_NAME in detectors,
        orientations=orientations,
    )
    entities = []
    qr_i = 0
    photo_i = 0
    for item in found:
        if item.category == QR_NAME:
            qr_i += 1
            label = qr_location_text(page, qr_i)
        else:
            photo_i += 1
            label = photo_location_text(page, photo_i)
        entities.append(
            {
                "category": item.category,
                "text": label,
                "start": 0,
                "end": 0,
                "boxes": [item.box],
            }
        )
    return entities


def _box_painted_ratio(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    """Detect already painted regions on the second PDF pass."""
    import numpy as np

    left, top, width, height = box
    if width <= 0 or height <= 0:
        return 0.0
    crop = image.crop((left, top, left + width, top + height)).convert("L")
    arr = np.asarray(crop)
    if arr.size == 0:
        return 0.0
    # Only a completely blank white area is safe to skip. Faint numbers
    # on white paper may occupy a very small fraction of the rectangle.
    if is_certificate_export() and arr.min() == 255:
        return 1.0
    return float((arr < 40).mean())


def page_pixmap_id_entities(
    image: Image.Image,
    engine: RedactionEngine,
    *,
    skip_black: float | None = 0.85,
) -> list[dict]:
    """ID-number boxes on a page pixmap (catches xref OCR misses).

    When skip_black is set, boxes that are already mostly painted are dropped so
    a prior image-replacement pass is not double-counted.
    """
    from doc_redactor.idcard import ID15_NAME, ID18_NAME

    if not engine.category_enabled(ID18_NAME):
        return []
    # Text-only PDFs should still write when Tesseract is not installed.
    if find_tesseract() is None:
        return []
    prepared = _to_rgb(image)
    found = analyze_image_entities(prepared, engine, visual=False)
    kept: list[dict] = []
    for entity in found:
        if entity.get("category") not in (ID18_NAME, ID15_NAME):
            continue
        boxes = []
        for box in entity.get("boxes") or []:
            if skip_black is not None and _box_painted_ratio(prepared, box) >= skip_black:
                continue
            boxes.append(box)
        if not boxes:
            continue
        item = dict(entity)
        item["boxes"] = boxes
        kept.append(item)
    return kept


def _ocr_entities(
    image: Image.Image,
    engine: RedactionEngine,
    *,
    config: str | None = None,
) -> tuple[list[dict], str, dict]:
    raw_dict = ocr_image_to_data(image, lang=_OCR_LANG, config=config or "")
    if not raw_dict or not raw_dict.get("text"):
        return [], "", {}
    # Match ImageAnalyzerEngine.remove_space_boxes identically.
    texts = raw_dict["text"]
    idx = [i for i, text in enumerate(texts) if text != "" and not text.isspace()]
    if not idx:
        return [], "", {key: [] for key in raw_dict}
    ocr_dict = {key: [raw_dict[key][i] for i in idx] for key in raw_dict}
    words = ocr_dict["text"]
    # Match OCR.get_text_from_ocr_dict identically (single space join).
    ocr_text = " ".join(words)
    hits = engine.for_ocr().find_hits(ocr_text)
    grouped: list[dict] = []
    if hits:
        intervals: list[tuple[int, int, str, tuple[int, int, int, int]]] = []
        pos = 0
        lefts = ocr_dict["left"]
        tops = ocr_dict["top"]
        widths = ocr_dict["width"]
        heights = ocr_dict["height"]
        for i, word in enumerate(words):
            start = pos
            end = pos + len(word)
            intervals.append((start, end, word, (int(lefts[i]), int(tops[i]), int(widths[i]), int(heights[i]))))
            pos = end + 1
        seen: dict[tuple[str, int, int], dict] = {}
        for hit in hits:
            hit_boxes = [
                rect
                for w_start, w_end, w_text, rect in intervals
                if w_text and not w_text.isspace() and max(w_start, hit.start) < min(hit.end, w_end)
            ]
            if not hit_boxes:
                continue
            key = (hit.category, int(hit.start), int(hit.end))
            item = seen.get(key)
            if item is None:
                read = ocr_text[hit.start : hit.end].strip()
                item = {
                    "category": hit.category,
                    "start": int(hit.start),
                    "end": int(hit.end),
                    # What OCR read for this hit. Kept in memory for the screen only:
                    # the hit list and reports carry category counts, never this text.
                    "text": read or _ocr_crop(image, hit_boxes[0]) or hit.category,
                    "boxes": list(hit_boxes),
                    "approx": engine.is_approximate_ocr_match(read) if read else False,
                }
                seen[key] = item
                grouped.append(item)
            else:
                item["boxes"].extend(hit_boxes)
    return grouped, ocr_text, ocr_dict


def _halve_box(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    left, top, width, height = box
    return (
        (left + 1) // 2,
        (top + 1) // 2,
        max(1, (width + 1) // 2),
        max(1, (height + 1) // 2),
    )


def paint_image_boxes(image: Image.Image, boxes: list[tuple[int, int, int, int]], pad: int = _PAD) -> Image.Image:
    prepared = _to_rgb(image)
    if pad <= 0:
        return prepared
    fill = "white" if is_certificate_export() else "black"
    if is_certificate_export():
        pad = min(pad, 2)
    for left, top, width, height in boxes:
        prepared.paste(fill, (left - pad, top - pad, left + width + pad, top + height + pad))
    return prepared


def _build_image_analyzer(engine: RedactionEngine):
    import os

    os.environ.setdefault("MPLBACKEND", "Agg")
    from presidio_image_redactor import ImageAnalyzerEngine, TesseractOCR

    analyzer = ImageAnalyzerEngine(
        # OCR text forgives one misread character in long terms (see engine).
        analyzer_engine=engine.for_ocr().analyzer,
        ocr=TesseractOCR(),
    )
    # Keep the text the rules ran on, so a hit can show what OCR read.
    joined = analyzer.ocr.get_text_from_ocr_dict

    def remember(ocr_result, *args, **kwargs):
        text = joined(ocr_result, *args, **kwargs)
        analyzer.last_ocr_text = text
        analyzer.last_ocr_dict = ocr_result
        return text

    analyzer.ocr.get_text_from_ocr_dict = remember
    return analyzer


def _ocr_crop(image: Image.Image, box: tuple[int, int, int, int]) -> str:
    import pytesseract

    left, top, width, height = box
    region = image.crop((left, top, left + max(width, 1), top + max(height, 1)))
    return (pytesseract.image_to_string(region, lang=_OCR_LANG) or "").strip()


def redact_image(
    image: Image.Image, engine: RedactionEngine, *, add_watermark: bool = False
) -> tuple[Image.Image, dict[str, int]]:
    require_tesseract()
    prepared = _to_rgb(image)
    # Same analysis + ID checksum filter as the GUI scan path, then paint
    # from the untouched image so dropped entities are never blacked out.
    entities = analyze_image_entities(prepared, engine, visual=False)
    counts: dict[str, int] = {}
    if entities:
        rects = [box for entity in entities for box in entity["boxes"]]
        redacted = paint_image_boxes(prepared, rects)
        for entity in entities:
            counts[entity["category"]] = counts.get(entity["category"], 0) + 1
    else:
        redacted = prepared.copy()
    visual = visual_entities(prepared, engine)
    if visual:
        redacted = paint_image_boxes(redacted, [box for entity in visual for box in entity["boxes"]])
        for entity in visual:
            counts[entity["category"]] = counts.get(entity["category"], 0) + 1
    if add_watermark and counts:
        from doc_redactor.watermark import apply_image_watermark

        redacted = apply_image_watermark(redacted)
    return redacted, counts


def redact_image_bytes(data: bytes, suffix: str, engine: RedactionEngine) -> tuple[bytes, dict[str, int]]:
    with Image.open(io.BytesIO(data)) as opened:
        opened.load()
        redacted, counts = redact_image(opened, engine)
    buf = io.BytesIO()
    fmt = _format_for_suffix(suffix)
    if fmt == "JPEG":
        redacted.save(buf, format=fmt, quality=95)
    else:
        redacted.save(buf, format=fmt)
    return buf.getvalue(), counts


def _build_redactor(engine: RedactionEngine):
    from presidio_image_redactor import ImageRedactorEngine

    return ImageRedactorEngine(image_analyzer_engine=_build_image_analyzer(engine))


def _counts_from_boxes(boxes) -> dict[str, int]:
    counts: dict[str, int] = {}
    seen: set[tuple[str, int, int]] = set()
    for box in boxes:
        # One entity can cover several OCR words. Count the entity once.
        key = (box.entity_type, int(box.start), int(box.end))
        if key in seen:
            continue
        seen.add(key)
        counts[box.entity_type] = counts.get(box.entity_type, 0) + 1
    return counts


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image.copy()
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _save_image(image: Image.Image, dest: Path) -> None:
    fmt = _format_for_suffix(dest.suffix)
    if fmt == "JPEG":
        image.save(dest, format=fmt, quality=95)
    else:
        image.save(dest, format=fmt)


_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".gif": "GIF",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}


def _format_for_suffix(suffix: str) -> str:
    fmt = _FORMATS.get(suffix.lower())
    if fmt is None:
        raise ValueError(f"不支持的图片类型: {suffix}")
    return fmt


def _refuse_same_path(src: Path, dest: Path) -> None:
    if src.resolve() == dest.resolve():
        raise ValueError("输出路径与原文件相同，已拒绝覆盖原文件")


def is_raster_suffix(suffix: str) -> bool:
    return suffix.lower() in {".png", ".jpg", ".jpeg"}


# Pictures inside a Word file that are read with OCR and painted in place.
# Animated GIF and multi-page TIFF keep only the first frame.
EMBEDDED_RASTER_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"})


def is_embedded_raster_suffix(suffix: str) -> bool:
    return suffix.lower() in EMBEDDED_RASTER_SUFFIXES


class WriteBlocked(ValueError):
    """The file holds something that cannot be checked, so it is not written.

    The message names the reason and counts only; it never carries source text.
    """


class PdfImageOcrFailed(WriteBlocked):
    """A decoded PDF picture could not be OCR-checked; it may be kept with a warning."""


def checked_pdf_image_entities(image, engine, page: int, index: int, *, analyze=None) -> list[dict]:
    """Only OCR-stage failures are eligible for a partial PDF export.

    Decoding, painting and write verification remain outside this boundary.
    Missing Tesseract or language data retains the existing blocking behavior.
    """
    try:
        return (analyze or analyze_image_entities)(image, engine)
    except Exception as exc:
        if (isinstance(exc, RuntimeError) and "Tesseract" in str(exc)) or type(exc).__name__ == "TesseractNotFoundError":
            raise
        raise PdfImageOcrFailed(MSG_OCR_SKIPPED_AT.format(page=page, index=index)) from exc


def skipped_pdf_image(page: int, index: int, unit: str) -> dict:
    """Safe location metadata only. Never store the exception or recognized text."""
    return {"page": page, "index": index, "unit": unit, "reason": "识别文字时出错，图片保留原样"}


def partial_image_notice(skipped_images, written: bool = False) -> str:
    if not skipped_images:
        return ""
    places = "、".join(f"第 {item['page']} 页图 {item['index']}" for item in skipped_images)
    prefix = "已写出部分脱敏文件，图片需人工检查" if written else "部分脱敏，图片需人工检查"
    return f"{prefix}：{places}。这些图片保留原样，可能仍含敏感信息"


def write_partial_warning(dest: Path, skipped_images, *, hf_warning=None) -> Path | None:
    """Persist the partial status beside an exported PDF, without source text."""
    if not skipped_images and not hf_warning:
        return None
    path = dest.with_suffix(".warnings.json")
    payload = {
        "status": "partial",
        "message": partial_image_notice(skipped_images, written=True),
        "skipped_images": list(skipped_images),
    }
    if hf_warning:
        payload["header_footer"] = {"left": hf_warning.left, "by_page": hf_warning.by_page}
        payload["message"] = "。".join(filter(None, [payload["message"], hf_warning.notice()]))
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


# 没装 Tesseract：说清为什么不写出（图里的字查不了），和怎么办（MSG_NO_OCR_FIX）。
MSG_NO_OCR = "有 {n} 张图片没法检查：没找到 Tesseract（识别图片文字的程序），查不了图里的字有没有敏感词，所以未写出"
MSG_NO_OCR_FIX = "装好 Tesseract（带中文 chi_sim 和英文 eng 语言数据）后重新扫描；已经装了的，把环境变量 TESSERACT_CMD 设成 tesseract 程序的路径"
MSG_IMAGE_FIX = "可以先把这张图删掉或换成普通图片，再拖进来"
MSG_BAD_IMAGE = "有 {n} 张图片打不开，没法检查，未写出"
MSG_OCR_FAILED = "有 {n} 张图片识别文字时出错，没法检查，未写出"
# PDF 里的图按页和图号写明是哪一张；读图失败和识别文字出错分开说。
MSG_BAD_IMAGE_AT = "第 {page} 页图 {index} 打不开，没法检查，未写出"
MSG_OCR_FAILED_AT = "第 {page} 页图 {index} 识别文字时出错，没法检查，未写出"
MSG_OCR_SKIPPED_AT = "第 {page} 页图 {index} 识别文字时出错，图片保留原样，需人工检查"
MSG_VECTOR = "有 {n} 张矢量图（EMF、WMF 等），没法检查其中文字，未写出"
MSG_INLINE_FAILED = "有 {n} 张内嵌图没能遮盖，未写出"

_NO_OCR_PATTERN = re.compile(re.escape(MSG_NO_OCR).replace(re.escape("{n}"), r"\d+"))


def blocked_message(exc: Exception, *, ocr: bool = False) -> str:
    """Sentence for a picture that stopped the file from being written."""
    if isinstance(exc, WriteBlocked):
        return str(exc)
    if type(exc).__name__ == "TesseractNotFoundError" or (
        isinstance(exc, RuntimeError) and "Tesseract" in str(exc)
    ):
        return MSG_NO_OCR.format(n=1)
    if ocr:
        return MSG_OCR_FAILED.format(n=1)
    return MSG_BAD_IMAGE.format(n=1)


def blocked_advice(reason: str) -> str:
    """What the user can do about a file that was not written for ``reason``."""
    return MSG_NO_OCR_FIX if _NO_OCR_PATTERN.fullmatch(reason or "") else MSG_IMAGE_FIX
