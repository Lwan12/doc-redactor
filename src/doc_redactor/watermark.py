"""Fixed 「已脱敏」 diagonal watermark for written PDF pages and raster images."""

from __future__ import annotations

from io import BytesIO

from PIL import Image

WATERMARK_TEXT = "已脱敏"
# Light gray, about 45 degrees, translucent; must not hide remaining text.
_COLOR = (0.45, 0.45, 0.45)
_OPACITY = 0.16
_ANGLE = 45
_FONTSIZE = 28
_STEP_X = 220
_STEP_Y = 160


def _cjk_fontname() -> str:
    return "china-s"


def apply_pdf_watermark(document, text: str = WATERMARK_TEXT) -> None:
    """Stamp every page. Call after hidden-data cleanup, before save."""
    for page in document:
        _stamp_page(page, text)


def _stamp_page(page, text: str) -> None:
    import pymupdf

    rect = page.rect
    # Tile in a band larger than the page so rotated glyphs still cover corners.
    start_x = rect.x0 - _STEP_X
    start_y = rect.y0 - _STEP_Y
    end_x = rect.x1 + _STEP_X
    end_y = rect.y1 + _STEP_Y
    matrix = pymupdf.Matrix(_ANGLE)
    y = start_y
    row = 0
    while y < end_y:
        x = start_x + (row % 2) * (_STEP_X / 2)
        while x < end_x:
            point = pymupdf.Point(x, y)
            kwargs = dict(
                fontsize=_FONTSIZE,
                fontname=_cjk_fontname(),
                color=_COLOR,
                morph=(point, matrix),
                overlay=True,
            )
            try:
                page.insert_text(point, text, fill_opacity=_OPACITY, render_mode=0, **kwargs)
            except TypeError:
                page.insert_text(point, text, **kwargs)
            x += _STEP_X
        y += _STEP_Y
        row += 1


def apply_image_watermark(image: Image.Image, text: str = WATERMARK_TEXT) -> Image.Image:
    """Burn the same tiled watermark into a raster image via PyMuPDF."""
    import pymupdf

    rgb = image.convert("RGB")
    # Work in CSS pixels ≈ 72 dpi points so the type size matches PDF pages.
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=rgb.width, height=rgb.height)
        stream = BytesIO()
        rgb.save(stream, format="PNG")
        page.insert_image(page.rect, stream=stream.getvalue())
        _stamp_page(page, text)
        pix = page.get_pixmap(alpha=False)
        stamped = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()
    return stamped
