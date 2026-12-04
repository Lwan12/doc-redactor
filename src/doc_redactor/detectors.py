"""Offline QR and ID-photo detectors. No network, no model download."""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageFilter

from doc_redactor.geometry import clip_box
from doc_redactor.resources import yunet_model_path

QR_NAME = "二维码"
PHOTO_NAME = "证件照"

# Expand a detected face so hair, neck/shoulders and the photo backdrop are covered.
_FACE_PAD_LEFT = 0.55
_FACE_PAD_RIGHT = 0.55
_FACE_PAD_TOP = 0.90
_FACE_PAD_BOTTOM = 1.35
_QR_PAD = 0.16
_YUNET_SCORE = 0.6
_YUNET_SCORE_RELAXED = 0.45
# Drop YuNet glints: a real ID photo is a meaningful fraction of the page.
_MIN_PHOTO_FRAC = 0.04
_MIN_PHOTO_AREA_FRAC = 0.0025
_ROTATIONS = (0, 90, 180, 270)


@dataclass(frozen=True)
class PixelBox:
    box: tuple[int, int, int, int]
    category: str
    label: str


def _to_rgb_array(image: Image.Image):
    import numpy as np

    rgb = image.convert("RGB")
    return np.asarray(rgb)


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ax1, ay1 = ax0 + aw, ay0 + ah
    bx1, by1 = bx0 + bw, by0 + bh
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def _merge_unique(
    boxes: list[tuple[int, int, int, int]], overlap: float = 0.4
) -> list[tuple[int, int, int, int]]:
    kept: list[tuple[int, int, int, int]] = []
    for box in sorted(boxes, key=lambda item: item[2] * item[3], reverse=True):
        if any(_iou(box, other) >= overlap for other in kept):
            continue
        kept.append(box)
    return kept


def map_box_from_rotated(
    box: tuple[int, int, int, int], angle: int, orig_w: int, orig_h: int
) -> tuple[int, int, int, int] | None:
    """Map a box found on ``image.rotate(angle, expand=True)`` back to the original."""
    left, top, width, height = box
    pts = (
        (left, top),
        (left + width, top),
        (left, top + height),
        (left + width, top + height),
    )
    angle = angle % 360
    mapped = []
    for x, y in pts:
        if angle == 0:
            mapped.append((x, y))
        elif angle == 90:
            mapped.append((orig_w - y, x))
        elif angle == 180:
            mapped.append((orig_w - x, orig_h - y))
        elif angle == 270:
            mapped.append((y, orig_h - x))
        else:
            mapped.append((x, y))
    xs, ys = zip(*mapped)
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    return clip_box((int(round(x0)), int(round(y0)), int(round(x1 - x0)), int(round(y1 - y0))), orig_w, orig_h)


def _quad_box(points, width: int, height: int, pad: float = _QR_PAD) -> tuple[int, int, int, int] | None:
    xs = [int(p[0]) for p in points]
    ys = [int(p[1]) for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    bw, bh = x1 - x0, y1 - y0
    extra_x = max(2, int(bw * pad))
    extra_y = max(2, int(bh * pad))
    return clip_box((x0 - extra_x, y0 - extra_y, bw + 2 * extra_x, bh + 2 * extra_y), width, height)


def _zxing_boxes(image: Image.Image, *, denoise: bool = True) -> list[tuple[int, int, int, int]]:
    import zxingcpp

    formats = (
        zxingcpp.BarcodeFormat.QRCode,
        zxingcpp.BarcodeFormat.MicroQRCode,
        zxingcpp.BarcodeFormat.RMQRCode,
    )
    rgb = image.convert("RGB")
    try:
        results = zxingcpp.read_barcodes(rgb, formats=formats, try_denoise=denoise)
    except TypeError:
        try:
            results = zxingcpp.read_barcodes(rgb, formats=formats)
        except TypeError:
            results = [
                item
                for item in zxingcpp.read_barcodes(rgb)
                if "QR" in str(item.format).upper()
            ]
    boxes = []
    seen: set[tuple[int, int, int, int]] = set()
    for item in results or []:
        if not getattr(item, "valid", True):
            continue
        pos = item.position
        points = [
            (pos.top_left.x, pos.top_left.y),
            (pos.top_right.x, pos.top_right.y),
            (pos.bottom_right.x, pos.bottom_right.y),
            (pos.bottom_left.x, pos.bottom_left.y),
        ]
        box = _quad_box(points, image.width, image.height)
        if box and box not in seen:
            seen.add(box)
            boxes.append(box)
    return boxes


def _opencv_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    import cv2
    import numpy as np

    array = _to_rgb_array(image)
    boxes: list[tuple[int, int, int, int]] = []
    seen: set[tuple[int, int, int, int]] = set()

    def _collect(points) -> None:
        if points is None:
            return
        for quad in np.asarray(points):
            pts = [(float(x), float(y)) for x, y in quad]
            box = _quad_box(pts, image.width, image.height)
            if box and box not in seen:
                seen.add(box)
                boxes.append(box)

    detector = cv2.QRCodeDetector()
    try:
        ok, _decoded, points, _ = detector.detectAndDecodeMulti(array)
        if ok:
            _collect(points)
    except Exception:
        try:
            _val, points, _ = detector.detectAndDecode(array)
            _collect(points)
        except Exception:
            pass
    if hasattr(cv2, "QRCodeDetectorAruco"):
        try:
            aruco = cv2.QRCodeDetectorAruco()
            ok, _decoded, points, _ = aruco.detectAndDecodeMulti(array)
            if ok:
                _collect(points)
        except Exception:
            pass
    return boxes


def _clahe_rgb(image: Image.Image) -> Image.Image:
    import cv2
    import numpy as np

    gray = np.asarray(image.convert("L"))
    enhanced = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    return Image.fromarray(enhanced).convert("RGB")


def _scaled(image: Image.Image, scale: float) -> Image.Image:
    if scale == 1:
        return image
    width = max(1, int(round(image.width * scale)))
    height = max(1, int(round(image.height * scale)))
    return image.resize((width, height), Image.Resampling.LANCZOS)


def _scale_box(box: tuple[int, int, int, int], scale: float, width: int, height: int):
    if scale == 1:
        return clip_box(box, width, height)
    left, top, box_w, box_h = box
    return clip_box(
        (
            int(round(left / scale)),
            int(round(top / scale)),
            int(round(box_w / scale)),
            int(round(box_h / scale)),
        ),
        width,
        height,
    )


def detect_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    """Locate QR codes. zxing-cpp first; OpenCV as fallback; retry at 2× and on CLAHE."""
    found: list[tuple[int, int, int, int]] = []

    def add(boxes, scale: float = 1.0) -> None:
        for box in boxes:
            mapped = _scale_box(box, scale, image.width, image.height)
            if mapped:
                found.append(mapped)

    add(_zxing_boxes(image))
    add(_opencv_qr_boxes(image))
    # A clean large code can be found at native size while a small page-corner
    # or slightly blurred code still needs more pixels.
    short = min(image.width, image.height)
    # Full-frame 2× is worth it on small or mid-size rasters. A 3000-px
    # page scan already has enough pixels; corner crops below cover margin codes.
    if short <= 1600:
        scale = 2.0
        up = _scaled(image, scale)
        add(_zxing_boxes(up), scale)
        add(_opencv_qr_boxes(up), scale)
    # Scan the four corners at 3× — app-generated codes often sit in a margin
    # and are a small fraction of a full-page scan.
    add(_corner_qr_boxes(image))
    if not found:
        enhanced = _clahe_rgb(image)
        add(_zxing_boxes(enhanced))
        add(_opencv_qr_boxes(enhanced))
        sharp = image.filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=3))
        add(_zxing_boxes(sharp))
    return _merge_unique(found, overlap=0.3)


def _corner_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    width, height = image.size
    frac = 0.28
    cw, ch = max(96, int(width * frac)), max(96, int(height * frac))
    origins = (
        (0, 0),
        (width - cw, 0),
        (0, height - ch),
        (width - cw, height - ch),
    )
    found: list[tuple[int, int, int, int]] = []
    scale = 3.0
    for x0, y0 in origins:
        crop = image.crop((x0, y0, x0 + cw, y0 + ch))
        work = _scaled(crop, scale)
        for box in _zxing_boxes(work) + _opencv_qr_boxes(work):
            mapped = _scale_box(box, scale, cw, ch)
            if not mapped:
                continue
            left, top, box_w, box_h = mapped
            adjusted = clip_box((left + x0, top + y0, box_w, box_h), width, height)
            if adjusted:
                found.append(adjusted)
    return found


def expand_face_box(
    box: tuple[int, int, int, int],
    width: int,
    height: int,
    *,
    pad_left: float = _FACE_PAD_LEFT,
    pad_right: float = _FACE_PAD_RIGHT,
    pad_top: float = _FACE_PAD_TOP,
    pad_bottom: float = _FACE_PAD_BOTTOM,
) -> tuple[int, int, int, int] | None:
    """Grow a face box to cover the ID photo, then clip to the image."""
    left, top, box_w, box_h = box
    x0 = int(left - box_w * pad_left)
    y0 = int(top - box_h * pad_top)
    x1 = int(left + box_w * (1 + pad_right))
    y1 = int(top + box_h * (1 + pad_bottom))
    return clip_box((x0, y0, x1 - x0, y1 - y0), width, height)


def _photo_large_enough(box: tuple[int, int, int, int], width: int, height: int) -> bool:
    _left, _top, box_w, box_h = box
    short = min(width, height)
    if min(box_w, box_h) < max(32, short * _MIN_PHOTO_FRAC):
        return False
    if box_w * box_h < width * height * _MIN_PHOTO_AREA_FRAC:
        return False
    return True


def _yunet_faces(image: Image.Image, *, score: float, model_path: str | None) -> list[tuple[int, int, int, int]]:
    import cv2

    array = _to_rgb_array(image)
    height, width = array.shape[0], array.shape[1]
    path = model_path or str(yunet_model_path())
    detector = cv2.FaceDetectorYN.create(path, "", (width, height), float(score))
    detector.setInputSize((width, height))
    _retval, faces = detector.detect(array)
    if faces is None or len(faces) == 0:
        return []
    boxes = []
    for face in faces:
        x, y, w, h = [int(round(v)) for v in face[:4]]
        box = clip_box((x, y, max(1, w), max(1, h)), width, height)
        if box:
            boxes.append(box)
    return boxes


def _yunet_multiscale(image: Image.Image, *, score: float, model_path: str | None) -> list[tuple[int, int, int, int]]:
    found: list[tuple[int, int, int, int]] = []
    short = min(image.width, image.height)
    scales = [1.0]
    # A very large render can hide faces that YuNet finds at a mid size; a
    # small render can hide faces that need more pixels.
    if short >= 1400:
        scales.append(0.5)
    if short <= 1600:
        scales.append(2.0)
    for scale in scales:
        work = _scaled(image, scale)
        for box in _yunet_faces(work, score=score, model_path=model_path):
            mapped = _scale_box(box, scale, image.width, image.height)
            if mapped:
                found.append(mapped)
    return _merge_unique(found)


def _snap_to_frame(
    image: Image.Image, face: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    """Grow a face box to a nearby rectangular photo frame when one is visible."""
    import cv2
    import numpy as np

    width, height = image.size
    left, top, box_w, box_h = face
    # Search a generous neighbourhood around the face.
    x0 = max(0, int(left - box_w * 1.2))
    y0 = max(0, int(top - box_h * 1.2))
    x1 = min(width, int(left + box_w * 2.2))
    y1 = min(height, int(top + box_h * 2.6))
    region = _to_rgb_array(image)[y0:y1, x0:x1]
    if region.size == 0:
        return None
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 40, 120)
    edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    face_cx, face_cy = left + box_w / 2, top + box_h / 2
    best = None
    best_area = 0
    for contour in contours:
        rx, ry, rw, rh = cv2.boundingRect(contour)
        if rw < box_w * 0.9 or rh < box_h * 0.9:
            continue
        aspect = rw / max(rh, 1)
        if aspect < 0.55 or aspect > 1.15:
            continue
        abs_box = (x0 + rx, y0 + ry, rw, rh)
        if not (abs_box[0] <= face_cx <= abs_box[0] + rw and abs_box[1] <= face_cy <= abs_box[1] + rh):
            continue
        area = rw * rh
        if area > width * height * 0.25:
            continue
        if area > best_area:
            best_area = area
            best = abs_box
    return clip_box(best, width, height) if best else None


def _mosaic_or_slot_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    """Find ID-photo slots when YuNet cannot see a face (mosaic / heavy blur)."""
    import cv2
    import numpy as np

    array = _to_rgb_array(image)
    height, width = array.shape[0], array.shape[1]
    gray = cv2.cvtColor(array, cv2.COLOR_RGB2GRAY)
    found: list[tuple[int, int, int, int]] = []

    def blockiness(roi: np.ndarray, block: int) -> float:
        rh, rw = roi.shape
        if rh < block * 4 or rw < block * 4:
            return 0.0
        intra = []
        means = []
        for y in range(0, rh - block + 1, block):
            for x in range(0, rw - block + 1, block):
                cell = roi[y : y + block, x : x + block]
                intra.append(float(cell.var()))
                means.append(float(cell.mean()))
        if not intra:
            return 0.0
        intra_mean = float(np.mean(intra))
        inter = float(np.var(means))
        if intra_mean > 80:
            return 0.0
        return inter / (intra_mean + 1.0)

    # Rectangular frames first (electronic-certificate photo windows).
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 50, 150)
    edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    short = min(width, height)
    min_side = max(48, int(short * 0.08))
    max_side = int(short * 0.55)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < min_side or h < min_side or w > max_side or h > max_side:
            continue
        aspect = w / max(h, 1)
        if aspect < 0.55 or aspect > 1.05:
            continue
        area_frac = (w * h) / (width * height)
        if area_frac < 0.01 or area_frac > 0.18:
            continue
        roi = gray[y : y + h, x : x + w]
        score = max(blockiness(roi, 6), blockiness(roi, 8), blockiness(roi, 12))
        # A photo slot is either blocky (mosaic) or a mid-contrast portrait patch
        # sitting off the blank page margin.
        contrast = float(roi.std())
        if score < 4 and not (18 <= contrast <= 80):
            continue
        # Prefer slots in the upper two-thirds (typical certificate layout).
        if y > height * 0.72:
            continue
        box = clip_box((x, y, w, h), width, height)
        if box and _photo_large_enough(box, width, height):
            found.append(box)
    return _merge_unique(found, overlap=0.3)


def detect_photo_boxes(image: Image.Image, *, model_path: str | None = None) -> list[tuple[int, int, int, int]]:
    """Offline YuNet face boxes, expanded to cover the ID photograph.

    Also retries 90/180/270° (visually rotated scans), a second scale, and a
    classical photo-slot / mosaic finder when no face is found.
    """
    width, height = image.size
    faces: list[tuple[int, int, int, int]] = []
    upright = _yunet_multiscale(image, score=_YUNET_SCORE, model_path=model_path)
    if not upright:
        upright = _yunet_multiscale(image, score=_YUNET_SCORE_RELAXED, model_path=model_path)
    faces.extend(upright)
    if not faces:
        for angle in _ROTATIONS[1:]:
            rotated = image.rotate(angle, expand=True)
            found = _yunet_multiscale(rotated, score=_YUNET_SCORE, model_path=model_path)
            if not found:
                found = _yunet_multiscale(rotated, score=_YUNET_SCORE_RELAXED, model_path=model_path)
            for box in found:
                mapped = map_box_from_rotated(box, angle, width, height)
                if mapped:
                    faces.append(mapped)
            if found:
                break
    faces = [box for box in _merge_unique(faces) if _photo_large_enough(box, width, height)]
    expanded: list[tuple[int, int, int, int]] = []
    for face in faces:
        snapped = _snap_to_frame(image, face)
        grown = expand_face_box(face, width, height)
        if snapped and grown:
            # Union: frame if it covers the face, else the padded box, whichever is larger
            # but still on-page.
            sx, sy, sw, sh = snapped
            gx, gy, gw, gh = grown
            union = clip_box(
                (min(sx, gx), min(sy, gy), max(sx + sw, gx + gw) - min(sx, gx), max(sy + sh, gy + gh) - min(sy, gy)),
                width,
                height,
            )
            if union:
                expanded.append(union)
                continue
        if snapped:
            expanded.append(snapped)
        elif grown:
            expanded.append(grown)
    if not expanded:
        expanded.extend(_mosaic_or_slot_boxes(image))
        if not expanded:
            for angle in _ROTATIONS[1:]:
                rotated = image.rotate(angle, expand=True)
                for box in _mosaic_or_slot_boxes(rotated):
                    mapped = map_box_from_rotated(box, angle, width, height)
                    if mapped and _photo_large_enough(mapped, width, height):
                        expanded.append(mapped)
                if expanded:
                    break
    return _merge_unique(expanded, overlap=0.3)


def detect_visual_boxes(
    image: Image.Image, *, find_qr: bool = False, find_photo: bool = False
) -> list[PixelBox]:
    found: list[PixelBox] = []
    if find_qr:
        for index, box in enumerate(detect_qr_boxes(image), start=1):
            found.append(PixelBox(box=box, category=QR_NAME, label=f"二维码 #{index}"))
    if find_photo:
        for index, box in enumerate(detect_photo_boxes(image), start=1):
            found.append(PixelBox(box=box, category=PHOTO_NAME, label=f"证件照 #{index}"))
    return found


def qr_location_text(page: int, index: int) -> str:
    """List/report label. Never include decoded payload."""
    return f"第 {page} 页 · 二维码 #{index}"


def photo_location_text(page: int, index: int) -> str:
    return f"第 {page} 页 · 证件照 #{index}"
