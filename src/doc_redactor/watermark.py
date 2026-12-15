"""Single screening result at the top of each displayed page."""

from __future__ import annotations

from io import BytesIO

from PIL import Image

from doc_redactor.output_names import SENSITIVE

WATERMARK_TEXT = SENSITIVE


def apply_pdf_watermark(document, text: str = WATERMARK_TEXT) -> None:
    for page in document:
        _stamp_page(page, text)


def _stamp_page(page, text: str, *, raster: bool = False) -> None:
    import pymupdf

    width, height = page.rect.width, page.rect.height
    size = min(max(14, width / 75) if raster else 9, width / (len(text) + 2), height / 5)
    baseline = min(height / 5, max(46, size * 1.6)) if raster else size * 1.6
    point = pymupdf.Point((width - len(text) * size) / 2, baseline)
    page.insert_text(point * page.derotation_matrix, text, rotate=page.rotation,
                     fontsize=size, fontname="china-s", color=(0.35, 0.35, 0.35))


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
        _stamp_page(page, text, raster=True)
        pix = page.get_pixmap(alpha=False)
        stamped = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()
    return stamped
