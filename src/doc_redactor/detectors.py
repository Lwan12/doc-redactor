"""Offline QR and ID-photo detectors. No network, no model download."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import weakref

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
# Drop YuNet glints: a real ID photo is a meaningful fraction of the page.
_MIN_PHOTO_FRAC = 0.03
_MIN_PHOTO_AREA_FRAC = 0.0012
_ROTATIONS = (0, 90, 180, 270)

_MODEL_BYTES_LOCK = threading.Lock()
_MODEL_BYTES_CACHE: dict[tuple[str, int, int], bytes] = {}
_YUNET_LOCAL = threading.local()


@dataclass(frozen=True)
class PixelBox:
    box: tuple[int, int, int, int]
    category: str
    label: str


def _make_cls_ref(cls):
    try:
        return weakref.ref(cls)
    except TypeError:
        return cls


def _same_cls(ref, current) -> bool:
    if ref is current:
        return True
    if isinstance(ref, weakref.ReferenceType):
        return ref() is current
    return False


def _load_model_bytes(path: Path) -> tuple[tuple[str, int, int], bytes]:
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _MODEL_BYTES_LOCK:
        data = _MODEL_BYTES_CACHE.get(key)
        if data is None:
            data = path.read_bytes()
            _MODEL_BYTES_CACHE[key] = data
    return key, data


def _get_yunet_detector(cv2, model_path: str | None, width: int, height: int, score: float):
    # OpenCV's Windows file reader cannot reliably open Unicode paths.
    path = Path(model_path) if model_path else yunet_model_path()
    model_key, model_bytes = _load_model_bytes(path)
    detector_cls = cv2.FaceDetectorYN
    cache = getattr(_YUNET_LOCAL, "detectors", None)
    if cache is None:
        cache = {}
        _YUNET_LOCAL.detectors = cache
    key = (id(detector_cls), model_key, float(score))
    entry = cache.get(key)
    if entry is not None:
        cls_ref, detector, last_size = entry
        if _same_cls(cls_ref, detector_cls):
            if last_size != (width, height):
                detector.setInputSize((width, height))
                cache[key] = (cls_ref, detector, (width, height))
            return detector
    detector = detector_cls.create("onnx", model_bytes, b"", (width, height), float(score))
    detector.setInputSize((width, height))
    cache[key] = (_make_cls_ref(detector_cls), detector, (width, height))
    return detector


def _to_rgb_array(image: Image.Image):
    import numpy as np

    if isinstance(image, np.ndarray):
        return image
    rgb = image.convert("RGB")
    return np.asarray(rgb)


def _to_bgr_array(image):
    import cv2
    import numpy as np

    if isinstance(image, np.ndarray):
        if image.ndim == 2:
            return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        return image
    rgb = np.asarray(image.convert("RGB"))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _to_gray_array(image):
    import cv2
    import numpy as np

    if isinstance(image, np.ndarray):
        if image.ndim == 2:
            return image
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if image.mode == "L":
        return np.asarray(image)
    return np.asarray(image.convert("L"))


def _rotate_array(array, angle: int):
    import cv2

    angle = angle % 360
    if angle == 0:
        return array
    if angle == 90:
        return cv2.rotate(array, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if angle == 180:
        return cv2.rotate(array, cv2.ROTATE_180)
    if angle == 270:
        return cv2.rotate(array, cv2.ROTATE_90_CLOCKWISE)
    return array


def _resize_array(array, scale: float):
    import cv2

    if scale == 1:
        return array
    height, width = array.shape[0], array.shape[1]
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    return cv2.resize(array, (new_w, new_h), interpolation=interp)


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


def _zxing_boxes_gray(gray, *, denoise: bool = True) -> list[tuple[int, int, int, int]]:
    import zxingcpp

    formats = (
        zxingcpp.BarcodeFormat.QRCode,
        zxingcpp.BarcodeFormat.MicroQRCode,
        zxingcpp.BarcodeFormat.RMQRCode,
    )
    height, width = gray.shape[0], gray.shape[1]
    try:
        results = zxingcpp.read_barcodes(gray, formats=formats, try_denoise=denoise)
    except TypeError:
        try:
            results = zxingcpp.read_barcodes(gray, formats=formats)
        except TypeError:
            results = [
                item
                for item in zxingcpp.read_barcodes(gray)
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
        box = _quad_box(points, width, height)
        if box and box not in seen:
            seen.add(box)
            boxes.append(box)
    return boxes


def _zxing_boxes(image: Image.Image, *, denoise: bool = True) -> list[tuple[int, int, int, int]]:
    return _zxing_boxes_gray(_to_gray_array(image), denoise=denoise)


def _opencv_qr_boxes_array(array) -> list[tuple[int, int, int, int]]:
    import cv2
    import numpy as np

    height, width = array.shape[0], array.shape[1]
    boxes: list[tuple[int, int, int, int]] = []
    seen: set[tuple[int, int, int, int]] = set()

    def _collect(points) -> None:
        if points is None:
            return
        for quad in np.asarray(points):
            pts = [(float(x), float(y)) for x, y in quad]
            box = _quad_box(pts, width, height)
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


def _opencv_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    return _opencv_qr_boxes_array(_to_rgb_array(image))


def _clahe_rgb(image: Image.Image) -> Image.Image:
    import cv2

    gray = _to_gray_array(image)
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
    import cv2
    import numpy as np

    gray = _to_gray_array(image)
    height, width = gray.shape[0], gray.shape[1]
    if gray.size == 0 or float((gray < 230).mean()) < 0.002:
        return []

    found: list[tuple[int, int, int, int]] = []

    def add(boxes, scale: float = 1.0) -> None:
        for box in boxes:
            mapped = _scale_box(box, scale, width, height)
            if mapped:
                found.append(mapped)

    add(_zxing_boxes_gray(gray, denoise=False))
    if not found:
        add(_zxing_boxes_gray(gray, denoise=True))
    # A clean large code can be found at native size while a small page-corner
    # or slightly blurred code still needs more pixels.
    short = min(width, height)
    if short <= 1000:
        scale = 2.0
        up = _resize_array(gray, scale)
        add(_zxing_boxes_gray(up, denoise=False), scale)
    # Scan the four corners (capped at ~900px) — app-generated codes often sit
    # in a margin and are a small fraction of a full-page scan.
    add(_corner_qr_boxes_gray(gray))
    if not found:
        max_side = max(width, height)
        cv_scale = min(1.0, 1200.0 / max_side) if max_side > 1200 else 1.0
        cv_work = _resize_array(gray, cv_scale) if cv_scale < 1.0 else gray
        add(_opencv_qr_boxes_array(cv_work), cv_scale)
    if not found:
        enhanced = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        add(_zxing_boxes_gray(enhanced, denoise=True))
    if not found:
        sharp = np.asarray(
            Image.fromarray(gray).filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=3))
        )
        add(_zxing_boxes_gray(sharp, denoise=True))
    if not found:
        # Fine modules can bleed into the quiet gaps. Only the location
        # matters for masking, even if the payload cannot be decoded.
        pixels = np.where(gray > 85, np.uint8(255), np.uint8(0))
        ok, points = cv2.QRCodeDetector().detect(pixels)
        if ok:
            # Sparse ruled forms can produce the same four corners.
            x, y, w, h = cv2.boundingRect(points[0])
            region = pixels[max(0, y) : y + h, max(0, x) : x + w]
            if region.size and 0.25 <= (region == 0).mean() <= 0.75:
                box = _quad_box(points[0], width, height)
                if box:
                    found.append(box)
    return _merge_unique(found, overlap=0.3)


def _corner_qr_boxes_gray(gray) -> list[tuple[int, int, int, int]]:
    height, width = gray.shape[0], gray.shape[1]
    frac = 0.28
    cw, ch = max(96, int(width * frac)), max(96, int(height * frac))
    cw, ch = min(cw, width), min(ch, height)
    origins = (
        (0, 0),
        (width - cw, 0),
        (0, height - ch),
        (width - cw, height - ch),
    )
    found: list[tuple[int, int, int, int]] = []
    scale = min(3.0, max(1.0, 900.0 / max(cw, ch)))
    for x0, y0 in origins:
        crop = gray[y0 : y0 + ch, x0 : x0 + cw]
        if crop.size == 0 or float((crop < 235).mean()) < 0.003:
            continue
        work = _resize_array(crop, scale)
        for box in _zxing_boxes_gray(work, denoise=True):
            mapped = _scale_box(box, scale, cw, ch)
            if not mapped:
                continue
            left, top, box_w, box_h = mapped
            adjusted = clip_box((left + x0, top + y0, box_w, box_h), width, height)
            if adjusted:
                found.append(adjusted)
    return found


def _corner_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    return _corner_qr_boxes_gray(_to_gray_array(image))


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
    if min(box_w, box_h) < max(24, short * _MIN_PHOTO_FRAC):
        return False
    if box_w * box_h < width * height * _MIN_PHOTO_AREA_FRAC:
        return False
    return True


def _yunet_faces_bgr(
    bgr, *, score: float, model_path: str | None, enlarged: bool = False
) -> list[tuple[int, int, int, int]]:
    import cv2
    import numpy as np

    if bgr.size == 0 or int(bgr.max()) - int(bgr.min()) < 15:
        return []
    height, width = bgr.shape[0], bgr.shape[1]
    detector = _get_yunet_detector(cv2, model_path, width, height, score)
    _retval, faces = detector.detect(bgr)
    if faces is None or len(faces) == 0:
        return []
    boxes = []
    for face in faces:
        x, y, w, h = [int(round(v)) for v in face[:4]]
        box = clip_box((x, y, max(1, w), max(1, h)), width, height)
        if not box:
            continue
        if enlarged and face[-1] < 0.75:
            # Enlarged paper grain and printed rules can resemble a face.
            # Ignore the border and outlying strokes when checking contrast.
            x, y, w, h = box
            center = bgr[y + h // 6 : y + h - h // 6, x + w // 6 : x + w - w // 6]
            if center.size:
                low, high = np.percentile(cv2.cvtColor(center, cv2.COLOR_BGR2GRAY), [20, 80])
                if high - low < 20:
                    continue
        boxes.append(box)
    return boxes


def _yunet_faces(
    image: Image.Image, *, score: float, model_path: str | None, enlarged: bool = False
) -> list[tuple[int, int, int, int]]:
    return _yunet_faces_bgr(_to_bgr_array(image), score=score, model_path=model_path, enlarged=enlarged)


def _yunet_multiscale_bgr(bgr, *, score: float, model_path: str | None) -> list[tuple[int, int, int, int]]:
    found: list[tuple[int, int, int, int]] = []
    height, width = bgr.shape[0], bgr.shape[1]
    if bgr.size == 0 or int(bgr.max()) - int(bgr.min()) < 15:
        return []
    short = min(width, height)
    scales = [1.0]
    # A very large render can hide faces that YuNet finds at a mid size; a
    # small render can hide faces that need more pixels.
    if short >= 1400:
        scales.append(0.5)
    if max(width, height) <= 600:
        scales.append(2.0)
    for scale in scales:
        work = _resize_array(bgr, scale)
        for box in _yunet_faces_bgr(work, score=score, model_path=model_path, enlarged=scale > 1):
            mapped = _scale_box(box, scale, width, height)
            if mapped:
                found.append(mapped)
    return _merge_unique(found)


def _yunet_multiscale(image: Image.Image, *, score: float, model_path: str | None) -> list[tuple[int, int, int, int]]:
    return _yunet_multiscale_bgr(_to_bgr_array(image), score=score, model_path=model_path)


def _snap_to_frame_bgr(
    bgr, face: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    """Grow a face box to a nearby rectangular photo frame when one is visible."""
    import cv2

    height, width = bgr.shape[0], bgr.shape[1]
    left, top, box_w, box_h = face
    # Search a generous neighbourhood around the face.
    x0 = max(0, int(left - box_w * 1.2))
    y0 = max(0, int(top - box_h * 1.2))
    x1 = min(width, int(left + box_w * 2.2))
    y1 = min(height, int(top + box_h * 2.6))
    region = bgr[y0:y1, x0:x1]
    if region.size == 0:
        return None
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 40, 120)
    edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    face_cx, face_cy = left + box_w / 2, top + box_h / 2
    best = None
    best_area = 0
    for contour in contours:
        rx, ry, rw, rh = cv2.boundingRect(contour)
        if not (0.9 * box_w <= rw <= 2.6 * box_w and 0.9 * box_h <= rh <= 3.1 * box_h):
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


def _snap_to_frame(
    image: Image.Image, face: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    return _snap_to_frame_bgr(_to_bgr_array(image), face)


def _mosaic_or_slot_boxes_bgr(bgr) -> list[tuple[int, int, int, int]]:
    """Find ID-photo slots when YuNet cannot see a face (mosaic / heavy blur)."""
    import cv2
    import numpy as np

    if bgr.size == 0 or int(bgr.max()) - int(bgr.min()) < 15:
        return []
    height, width = bgr.shape[0], bgr.shape[1]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    found: list[tuple[int, int, int, int]] = []

    # Join adjacent blocks of a pixelated portrait even without a frame.
    mask = cv2.inRange(gray, 0, 235)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (0.48 <= w / h <= 0.92 and 0.006 <= w * h / (width * height) <= 0.16):
            continue
        roi = bgr[y : y + h, x : x + w].astype(np.int16)
        blue, green, red = roi.transpose(2, 0, 1)
        warm = (red > green + 8) & (green > blue + 4) & (red > 90)
        if warm.mean() < 0.10 or (gray[y : y + h, x : x + w] < 95).mean() < 0.08:
            continue
        pad = max(2, w // 30)
        box = clip_box((x - pad, y - pad, w + 2 * pad, h + 3 * pad), width, height)
        if box:
            found.append(box)
    return _merge_unique(found, overlap=0.3)


def _mosaic_or_slot_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    return _mosaic_or_slot_boxes_bgr(_to_bgr_array(image))


def detect_photo_boxes(
    image: Image.Image,
    *,
    model_path: str | None = None,
    orientations: tuple[int, ...] = _ROTATIONS,
) -> list[tuple[int, int, int, int]]:
    """Offline YuNet face boxes, expanded to cover the ID photograph.

    Also retries 90/180/270° (visually rotated scans), a second scale, and a
    classical photo-slot / mosaic finder when no face is found.
    """
    bgr = _to_bgr_array(image)
    height, width = bgr.shape[0], bgr.shape[1]
    if bgr.size == 0 or int(bgr.max()) - int(bgr.min()) < 15:
        return []
    scale = min(1.0, 1100 / max(width, height))
    work_bgr = _resize_array(bgr, scale) if scale < 1 else bgr
    work_h, work_w = work_bgr.shape[0], work_bgr.shape[1]
    faces = []
    angle = 0
    rotated_work = work_bgr
    for angle in orientations:
        rotated_work = _rotate_array(work_bgr, angle) if angle else work_bgr
        candidates = _yunet_multiscale_bgr(rotated_work, score=_YUNET_SCORE, model_path=model_path)
        rh, rw = rotated_work.shape[0], rotated_work.shape[1]
        faces = [box for box in candidates if _photo_large_enough(box, rw, rh)]
        if faces:
            break
    if faces and angle:
        # Expand in portrait orientation so the shoulder margin follows the scan.
        expanded = [
            mapped
            for box in _expand_photos_bgr(rotated_work, faces, orientations=orientations)
            if (mapped := map_box_from_rotated(box, angle, work_w, work_h))
        ]
    else:
        expanded = _expand_photos_bgr(work_bgr, faces, orientations=orientations)
    if scale < 1:
        return [
            mapped
            for box in expanded
            if (mapped := _scale_box(box, scale, width, height))
        ]
    return expanded


def _expand_photos_bgr(bgr, faces, *, orientations: tuple[int, ...] = _ROTATIONS):
    height, width = bgr.shape[0], bgr.shape[1]
    expanded: list[tuple[int, int, int, int]] = []
    for face in faces:
        snapped = _snap_to_frame_bgr(bgr, face)
        # A full-page portrait needs less vertical padding than a small
        # certificate inset to keep the name immediately below it readable.
        if face[3] >= height * 0.15:
            grown = expand_face_box(
                face, width, height, pad_left=0.85, pad_right=0.85, pad_top=0.7,
                pad_bottom=0.85,
            )
        else:
            grown = expand_face_box(face, width, height, pad_left=0.77, pad_right=0.77,
                                    pad_top=0.75, pad_bottom=1.0)
        # Only trust an enclosing photo frame, never an edge inside the face.
        if snapped:
            x, y, w, h = snapped
            fx, fy, fw, fh = face
            if (x <= fx and y <= fy and x + w >= fx + fw and y + h >= fy + fh
                    and w >= 1.4 * fw and h >= 1.6 * fh):
                expanded.append(snapped)
                continue
        if grown:
            expanded.append(grown)
    if not expanded:
        if 0 in orientations:
            expanded.extend(_mosaic_or_slot_boxes_bgr(bgr))
        if not expanded:
            for angle in orientations:
                if angle == 0:
                    continue
                rotated = _rotate_array(bgr, angle)
                for box in _mosaic_or_slot_boxes_bgr(rotated):
                    mapped = map_box_from_rotated(box, angle, width, height)
                    if mapped and _photo_large_enough(mapped, width, height):
                        expanded.append(mapped)
                if expanded:
                    break
    return _merge_unique(expanded, overlap=0.3)


def _expand_photos(image, faces):
    return _expand_photos_bgr(_to_bgr_array(image), faces)


def detect_visual_boxes(
    image: Image.Image,
    *,
    find_qr: bool = False,
    find_photo: bool = False,
    orientations: tuple[int, ...] = _ROTATIONS,
) -> list[PixelBox]:
    found: list[PixelBox] = []
    if find_qr:
        for index, box in enumerate(detect_qr_boxes(image), start=1):
            found.append(PixelBox(box=box, category=QR_NAME, label=f"二维码 #{index}"))
    if find_photo:
        for index, box in enumerate(detect_photo_boxes(image, orientations=orientations), start=1):
            found.append(PixelBox(box=box, category=PHOTO_NAME, label=f"证件照 #{index}"))
    return found


def qr_location_text(page: int, index: int) -> str:
    """List/report label. Never include decoded payload."""
    return f"第 {page} 页 · 二维码 #{index}"


def photo_location_text(page: int, index: int) -> str:
    return f"第 {page} 页 · 证件照 #{index}"
