"""Offline QR and ID-photo detectors. No network, no model download."""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from doc_redactor.geometry import clip_box
from doc_redactor.resources import yunet_model_path

QR_NAME = "二维码"
PHOTO_NAME = "证件照"

# Expand a detected face so hair, neck/shoulders and the photo backdrop are covered.
_FACE_PAD_LEFT = 0.35
_FACE_PAD_RIGHT = 0.35
_FACE_PAD_TOP = 0.70
_FACE_PAD_BOTTOM = 1.10
_QR_PAD = 0.12
_YUNET_SCORE = 0.7


@dataclass(frozen=True)
class PixelBox:
    box: tuple[int, int, int, int]
    category: str
    label: str


def _to_rgb_array(image: Image.Image):
    import numpy as np

    rgb = image.convert("RGB")
    return np.asarray(rgb)


def _quad_box(points, width: int, height: int, pad: float = _QR_PAD) -> tuple[int, int, int, int] | None:
    xs = [int(p[0]) for p in points]
    ys = [int(p[1]) for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    bw, bh = x1 - x0, y1 - y0
    extra_x = max(2, int(bw * pad))
    extra_y = max(2, int(bh * pad))
    return clip_box((x0 - extra_x, y0 - extra_y, bw + 2 * extra_x, bh + 2 * extra_y), width, height)


def _zxing_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    import zxingcpp

    formats = (
        zxingcpp.BarcodeFormat.QRCode,
        zxingcpp.BarcodeFormat.MicroQRCode,
        zxingcpp.BarcodeFormat.RMQRCode,
    )
    try:
        results = zxingcpp.read_barcodes(image.convert("RGB"), formats=formats)
    except TypeError:
        results = [
            item
            for item in zxingcpp.read_barcodes(image.convert("RGB"))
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
    detector = cv2.QRCodeDetector()
    boxes = []
    seen: set[tuple[int, int, int, int]] = set()
    try:
        ok, decoded, points, _ = detector.detectAndDecodeMulti(array)
    except Exception:
        ok, points = False, None
        try:
            _val, points, _ = detector.detectAndDecode(array)
            ok = points is not None
        except Exception:
            return []
    if not ok or points is None:
        return []
    for quad in np.asarray(points):
        pts = [(float(x), float(y)) for x, y in quad]
        box = _quad_box(pts, image.width, image.height)
        if box and box not in seen:
            seen.add(box)
            boxes.append(box)
    return boxes


def detect_qr_boxes(image: Image.Image) -> list[tuple[int, int, int, int]]:
    """Locate QR codes. zxing-cpp first; OpenCV QRCodeDetector as upright fallback."""
    boxes = _zxing_boxes(image)
    if boxes:
        return boxes
    return _opencv_qr_boxes(image)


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


def detect_photo_boxes(image: Image.Image, *, model_path: str | None = None) -> list[tuple[int, int, int, int]]:
    """Offline YuNet face boxes, expanded to cover the ID photograph."""
    import cv2
    import numpy as np

    array = _to_rgb_array(image)
    height, width = array.shape[0], array.shape[1]
    path = model_path or str(yunet_model_path())
    detector = cv2.FaceDetectorYN.create(path, "", (width, height), _YUNET_SCORE)
    detector.setInputSize((width, height))
    _retval, faces = detector.detect(array)
    if faces is None or len(faces) == 0:
        return []
    boxes = []
    for face in faces:
        x, y, w, h = [int(round(v)) for v in face[:4]]
        expanded = expand_face_box((x, y, max(1, w), max(1, h)), width, height)
        if expanded:
            boxes.append(expanded)
    return boxes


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
