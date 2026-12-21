"""Single screening result at the top of each displayed page."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO

from PIL import Image

from doc_redactor.export_style import is_certificate_export
from doc_redactor.output_names import REVIEW, SENSITIVE

WATERMARK_TEXT = SENSITIVE


def _header(status: str) -> str:
    if not is_certificate_export():
        return status
    now = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    note = " - Review required" if status == REVIEW else ""
    return f"This document has been screened for sensitive information by Tigermed on {now}{note}"


def apply_pdf_watermark(document, text: str = WATERMARK_TEXT) -> None:
    text = _header(text)
    for page in document:
        _stamp_page(page, text)


def _stamp_page(page, text: str, *, raster: bool = False) -> None:
    import pymupdf

    width, height = page.rect.width, page.rect.height
    font = "helv" if is_certificate_export() else "china-s"
    units = pymupdf.get_text_length(text, fontname=font, fontsize=1)
    size = min(max(14, width / 75) if raster else 9, width * 0.94 / max(units, 1), height / 5)
    baseline = size * 1.6
    if raster and not is_certificate_export():
        baseline = min(height / 5, max(46, baseline))
    point = pymupdf.Point((width - units * size) / 2, baseline)
    page.insert_text(point * page.derotation_matrix, text, rotate=page.rotation,
                     fontsize=size, fontname=font, color=(0.35, 0.35, 0.35))


def apply_image_watermark(image: Image.Image, text: str = WATERMARK_TEXT) -> Image.Image:
    """Burn the same header into a raster image via PyMuPDF."""
    import pymupdf

    rgb = image.convert("RGB")
    # Work in CSS pixels ≈ 72 dpi points so the type size matches PDF pages.
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=rgb.width, height=rgb.height)
        stream = BytesIO()
        rgb.save(stream, format="PNG")
        page.insert_image(page.rect, stream=stream.getvalue())
        _stamp_page(page, _header(text), raster=True)
        pix = page.get_pixmap(alpha=False)
        stamped = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()
    return stamped
