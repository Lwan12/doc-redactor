"""Convert between PDF redaction space and an upright page pixmap.

Text redaction clears /Rotate and uses that unrotated space (see
pdf_redactor.find_hit_rects). page.get_pixmap renders the page upright
as the user sees it. These helpers are the only place that maps one to
the other; the GUI must not apply DPI itself.
"""

from __future__ import annotations

PREVIEW_DPI = 144.0
# Visual detectors use a higher render so small or slightly blurred
# page-corner QR codes still have enough pixels. Preview stays at 144.
DETECT_DPI = 288.0


def preview_matrix(dpi: float = PREVIEW_DPI):
    import pymupdf

    scale = float(dpi) / 72.0
    return pymupdf.Matrix(scale, scale)


def render_page_pixmap(page, dpi: float = PREVIEW_DPI):
    """Upright pixmap of ``page`` at ``dpi``. Rotation is already applied."""
    return page.get_pixmap(matrix=preview_matrix(dpi), alpha=False)


def pixmap_box_to_pdf_rect(
    page, box: tuple[int, int, int, int], dpi: float = PREVIEW_DPI
) -> tuple[float, float, float, float]:
    """Map a pixmap pixel box (left, top, width, height) to redaction space."""
    import pymupdf

    left, top, width, height = box
    scale = float(dpi) / 72.0
    visual = pymupdf.Rect(
        page.rect.x0 + left / scale,
        page.rect.y0 + top / scale,
        page.rect.x0 + (left + width) / scale,
        page.rect.y0 + (top + height) / scale,
    )
    unrotated = visual * page.derotation_matrix
    return (float(unrotated.x0), float(unrotated.y0), float(unrotated.x1), float(unrotated.y1))


def pdf_rect_to_pixmap_box(
    page, rect: tuple[float, float, float, float], dpi: float = PREVIEW_DPI
) -> tuple[int, int, int, int]:
    """Map a redaction-space rect to a pixmap pixel box."""
    import pymupdf

    scale = float(dpi) / 72.0
    unrotated = pymupdf.Rect(*rect)
    visual = unrotated * page.rotation_matrix
    left = int(round((visual.x0 - page.rect.x0) * scale))
    top = int(round((visual.y0 - page.rect.y0) * scale))
    right = int(round((visual.x1 - page.rect.x0) * scale))
    bottom = int(round((visual.y1 - page.rect.y0) * scale))
    return (left, top, max(1, right - left), max(1, bottom - top))


def clip_box(
    box: tuple[int, int, int, int], width: int, height: int
) -> tuple[int, int, int, int] | None:
    left, top, box_w, box_h = box
    x0 = max(0, left)
    y0 = max(0, top)
    x1 = min(width, left + box_w)
    y1 = min(height, top + box_h)
    if x1 <= x0 or y1 <= y0:
        return None
    return (int(x0), int(y0), int(x1 - x0), int(y1 - y0))
