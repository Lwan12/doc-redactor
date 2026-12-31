"""Redact PDF text by deletion, and raster images by OCR plus opaque masks.

PDF placeholders stay on one line. The full label shrinks down to 6pt.
If it still does not fit, the category's short code is used. If that does
not fit either, the box stays blank. A half-written label is never emitted.
"""

from __future__ import annotations

from bisect import bisect_right
import difflib
import hashlib
import io
import math
import secrets
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image

from doc_redactor.engine import Hit, RedactionEngine, merge_counts
from doc_redactor.export_style import pdf_fill
from doc_redactor.image_redactor import (
    MSG_BAD_IMAGE,
    MSG_INLINE_FAILED,
    MSG_NO_OCR,
    WriteBlocked,
    PdfImageOcrFailed,
    analyze_image_entities,
    checked_pdf_image_entities,
    paint_image_boxes,
    skipped_pdf_image,
)
from doc_redactor import tesseract_cmd

MIN_PLACEHOLDER_SIZE = 6.0
MSG_REPL_HINT = (
    "PDF 里位置窄时，会先把字缩小；还放不下就换成短码（如 [SP]），并在 PDF 最后加一页说明。Word 里总是写完整的替换文字。"
)
# Non-breaking spaces keep the count on the same line as 处. A normal space
# lets the result column wrap as "2 / 处".
MSG_FIT_SHORT = "ⓘ 这个 PDF 有\u00a0{n}\u00a0处位置太窄，已换成短码，最后一页有对照说明。"
MSG_FIT_BLANK = "⚠ 另有\u00a0{m}\u00a0处太窄，连短码也放不下，只留了空白，原文已删除。"
MSG_UNLOCATED = "{n} 处无法定位，未写出"
MSG_PDF_WIDTH = "PDF 只能在原来的位置写字，空位和原文一样宽，看的人能看出原文大概多长。"
LEGEND_TITLE = "替换说明"
LEGEND_FOOTER = "本页由 doc-redactor 生成，只说明替换文字的意思，不含任何原文。"

# Shared by aliases. The title is the name printed on the legend page.
_SHORT_GROUPS = (
    ("[PR]", "项目号", ("PROJECT_ID", "项目号")),
    ("[PN]", "方案号清单", ("方案号清单", "字母加数字")),
    ("[SP]", "申办方", ("SPONSOR", "申办方")),
    ("[SD]", "药名", ("DRUG", "药名")),
    ("[NCT]", "NCT", ("NCT", "NCT 试验登记号")),
    ("[EM]", "邮箱", ("EMAIL", "邮箱")),
    ("[PH]", "手机", ("PHONE", "手机号", "手机号（中国大陆）")),
)
_BUILTIN_SHORT = {
    key: (code, title) for code, title, keys in _SHORT_GROUPS for key in keys
}
_CODE_RANK = {code: index for index, (code, _title, _keys) in enumerate(_SHORT_GROUPS)}
_FONT_INFO: dict[str, dict] = {}
_HEIGHT_EPSILON = 1e-5

# Scan the whole page, not only what the CropBox shows. Text placed outside the
# page or cut off by the CropBox is invisible on screen, but pypdf and
# pdftotext still read it.
PAGE_TEXT_FLAGS = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_MEDIABOX_CLIP
# A line ending in one of these, between two letters, is one word broken over
# two lines. pdftotext joins it back, so the scan must too.
_BREAK_HYPHENS = "-\u00ad\u2010"


class UnlocatedText(ValueError):
    """Plain text has a hit whose glyphs could not be placed on the page.

    The file must not be written: a partial PDF would keep the original text.
    ``count`` is the number of such hits. The message does not include them.
    """

    def __init__(self, count: int) -> None:
        self.count = int(count)
        super().__init__(MSG_UNLOCATED.format(n=self.count))


class RedactionCounts(dict):
    """Category counts plus how many boxes used a short code or stayed blank.

    ``json.dumps`` and ``==`` only see the category keys, so a report stays
    free of the extra tallies.
    """

    def __init__(
        self, counts: dict | None = None, short_count: int = 0, blank_count: int = 0,
        skipped_images: list[dict] | None = None,
    ):
        super().__init__()
        if counts:
            self.update(counts)
        self.short_count = int(short_count)
        self.blank_count = int(blank_count)
        self.skipped_images = list(skipped_images or [])


@dataclass
class PlaceholderStats:
    short_count: int = 0
    blank_count: int = 0
    used: list[tuple[str, str, str]] = field(default_factory=list)


class ShortPlan:
    """One short code per category, stable for a single PDF."""

    def __init__(self, category_order: list[str] | None = None) -> None:
        self._custom: dict[str, tuple[str, str]] = {}
        seen: set[str] = set()
        number = 0
        for name in category_order or []:
            if not name or name in _BUILTIN_SHORT or name in seen:
                continue
            seen.add(name)
            number += 1
            self._custom[name] = (f"[R{number}]", name)
        self._next = number + 1

    def resolve(self, category: str) -> tuple[str, str]:
        builtin = _BUILTIN_SHORT.get(category)
        if builtin is not None:
            return builtin
        known = self._custom.get(category)
        if known is not None:
            return known
        code = (f"[R{self._next}]", category)
        self._next += 1
        self._custom[category] = code
        return code


def legend_lines(used: list[tuple[str, str, str]]) -> list[str]:
    """One line per short code actually used. The first full label wins."""
    chosen: dict[str, tuple[str, str]] = {}
    for code, title, full in used:
        if code not in chosen:
            chosen[code] = (title, full)

    def sort_key(code: str) -> tuple:
        if code in _CODE_RANK:
            return (0, _CODE_RANK[code], 0, code)
        body = code[1:-1] if code.startswith("[") and code.endswith("]") else code
        if body.startswith("R") and body[1:].isdigit():
            return (1, int(body[1:]), 0, code)
        return (2, 0, 0, code)

    lines = []
    for code in sorted(chosen, key=sort_key):
        title, full = chosen[code]
        lines.append(f"{code} = {title}（{full}）")
    return lines


def fit_notice(short_count: int, blank_count: int, unlocated: int = 0) -> str:
    """One sentence per reason, joined by a space so the column can wrap them."""
    parts = []
    if short_count > 0:
        parts.append(MSG_FIT_SHORT.format(n=short_count))
    if blank_count > 0:
        parts.append(MSG_FIT_BLANK.format(m=blank_count))
    if unlocated > 0:
        parts.append(f"{unlocated}\u00a0处无法定位，未写出")
    return " ".join(parts)


def _font_for(text: str) -> str:
    if any(ord(ch) > 255 for ch in text):
        return "china-s"
    return "helv"


def _fontinfo(fontname: str) -> dict:
    cached = _FONT_INFO.get(fontname)
    if cached is not None:
        return cached
    document = pymupdf.open()
    try:
        page = document.new_page()
        xref = page.insert_font(fontname=fontname)
        fontdict = pymupdf.CheckFontInfo(document, xref)[1]
        glyphs = document.get_char_widths(xref)
        cached = {
            "ascender": float(fontdict["ascender"]),
            "descender": float(fontdict["descender"]),
            "ordering": int(fontdict["ordering"]),
            "glyphs": glyphs,
        }
    finally:
        document.close()
    _FONT_INFO[fontname] = cached
    return cached


def _line_box(fontsize: float, info: dict) -> float:
    ascender = info["ascender"]
    descender = info["descender"]
    factor = 1.2 if ascender - descender <= 1 else ascender - descender
    return fontsize * factor - descender * fontsize


def _single_line_fits(text: str, fontsize: float, max_width: float, max_height: float, info: dict) -> bool:
    """True only when insert_textbox would keep the whole string on one line."""
    if not text or "\n" in text or max_width <= 0 or max_height <= 0:
        return False
    if _line_box(fontsize, info) - max_height > _HEIGHT_EPSILON:
        return False
    ordering = info["ordering"]
    glyphs = info["glyphs"]

    def pixlen(value: str) -> float:
        if ordering >= 0:
            return len(value) * fontsize
        return sum(glyphs[ord(ch)][1] for ch in value) * fontsize

    space = fontsize if ordering >= 0 else glyphs[32][1] * fontsize
    words = text.expandtabs(1).split(" ")
    rest = max_width
    for index, word in enumerate(words):
        width = pixlen(word)
        if width > max_width or rest < width:
            return False
        rest -= width
        if index < len(words) - 1:
            rest -= space
    return True


def fitted_fontsize(rect, text: str, *, min_size: float = MIN_PLACEHOLDER_SIZE) -> float | None:
    box = pymupdf.Rect(rect)
    if not text or "\n" in text or box.is_empty or box.width <= 0 or box.height <= 0:
        return None
    info = _fontinfo(_font_for(text))
    min_half = int(round(min_size * 2))
    max_half = int(math.floor(min(float(box.height), 72.0) * 2 + 1e-9))
    if max_half < min_half:
        return None
    max_width = float(box.width)
    max_height = float(box.height)
    ascender = info["ascender"]
    descender = info["descender"]
    factor = 1.2 if ascender - descender <= 1 else ascender - descender
    line_factor = factor - descender
    max_h = (max_height + _HEIGHT_EPSILON) / line_factor if line_factor > 0 else max_height
    ordering = info["ordering"]
    glyphs = info["glyphs"]
    expanded = text.expandtabs(1)
    if ordering >= 0:
        unit_w = float(len(expanded))
    else:
        unit_w = sum(glyphs[ord(ch)][1] for ch in expanded)
    max_w = max_width / max(unit_w, 1e-9)
    est_half = int(math.ceil(min(max_h, max_w) * 2)) + 1
    half = min(max_half, est_half)
    if half < min_half:
        return None
    while half >= min_half:
        size = half / 2.0
        if _single_line_fits(text, size, max_width, max_height, info):
            return size
        half -= 1
    return None


def placeholder_choice(rect, full: str, short: str) -> tuple[str, str]:
    if fitted_fontsize(rect, full) is not None:
        return "full", full
    if short and fitted_fontsize(rect, short) is not None:
        return "short", short
    return "blank", ""


def placeholder_rect(rects, full: str, short: str, text: str = ""):
    """Box that receives the placeholder. Other segments of the hit stay blank.

    The first segment is the default. A one-character first segment, or a first
    segment that cannot hold even the short code, uses the widest segment.
    """
    boxes = []
    for rect in rects or []:
        box = pymupdf.Rect(rect)
        if box.is_empty or box.width <= 0 or box.height <= 0:
            continue
        boxes.append(box)
    if not boxes:
        return None
    if len(boxes) == 1:
        return boxes[0]
    first_len = len(text.split("\n", 1)[0]) if text else 0
    if first_len == 1 or placeholder_choice(boxes[0], full, short)[0] == "blank":
        return max(boxes, key=lambda box: (box.width, box.height))
    return boxes[0]


def pdf_fit_counts(hits, label, category_order: list[str] | None = None) -> tuple[int, int]:
    """How many enabled hits with rectangles need a short code or a blank."""
    plan = ShortPlan(category_order)
    short_count = 0
    blank_count = 0
    for hit in hits:
        if not getattr(hit, "enabled", True):
            continue
        rects = getattr(hit, "rects", None) or []
        if not rects:
            continue
        full = label(hit.category)
        code, _title = plan.resolve(hit.category)
        anchor = placeholder_rect(rects, full, code, getattr(hit, "text", "") or "")
        if anchor is None:
            continue
        kind, _shown = placeholder_choice(anchor, full, code)
        if kind == "short":
            short_count += 1
        elif kind == "blank":
            blank_count += 1
    return short_count, blank_count


def page_textpage(page):
    """Text page of everything drawn on ``page``, inside the CropBox or not."""
    return page.get_textpage(flags=PAGE_TEXT_FLAGS, clip=pymupdf.INFINITE_RECT())


def find_page_hits(engine: RedactionEngine, text: str) -> list[Hit]:
    """Hits in one page's text, plus words broken by a hyphen at a line end.

    The page text is matched as it is. Then a copy with every ``letter-\\nletter``
    break removed is matched too; a hit there that crosses a removed break is
    mapped back to the original offsets (it then covers both line fragments
    and the hyphen) and kept unless it overlaps a hit already found.
    """
    hits = list(engine.find_hits(text))
    kept: list[int] = []
    breaks: list[int] = []
    index = 0
    while index < len(text):
        ch = text[index]
        if (
            ch in _BREAK_HYPHENS
            and index > 0
            and text[index - 1].isalpha()
            and text[index + 1 : index + 2] == "\n"
            and text[index + 2 : index + 3].isalpha()
        ):
            breaks.append(index)
            index += 2
            continue
        kept.append(index)
        index += 1
    if not breaks:
        return hits
    joined = "".join(text[i] for i in kept)
    extra: list[Hit] = []
    for hit in engine.find_hits(joined):
        if hit.end <= hit.start:
            continue
        start = kept[hit.start]
        end = kept[hit.end - 1] + 1
        if not any(start < position < end for position in breaks):
            continue
        if any(start < other.end and other.start < end for other in hits + extra):
            continue
        extra.append(Hit(start=start, end=end, category=hit.category, text=text[start:end]))
    return sorted(hits + extra, key=lambda item: item.start)


def prepare_pdf(document) -> None:
    """Drop text a reader would take instead of the glyphs. Call right after opening.

    Scanning and writing both call it, so the scan sees the glyphs that are
    really drawn and the written file carries no tagged copy of them:
    ``/ActualText``, ``/Alt`` and ``/E`` on marked content, and the structure
    tree (``/StructTreeRoot``) with its ``/Alt`` texts.
    """
    catalog = document.pdf_catalog()
    for key in ("StructTreeRoot", "MarkInfo"):
        if document.xref_get_key(catalog, key)[0] != "null":
            document.xref_set_key(catalog, key, "null")
    streams: set[int] = set()
    for page in document:
        streams.update(page.get_contents())
    for xref in range(1, document.xref_length()):
        try:
            keys = document.xref_get_keys(xref)
        except Exception:
            continue
        if (
            "Subtype" in keys
            and document.xref_is_stream(xref)
            and document.xref_get_key(xref, "Subtype") == ("name", "/Form")
        ):
            streams.add(xref)
        # Property lists stored as their own objects (``/Span /MC0 BDC``).
        tagged = [key for key in ("ActualText", "Alt") if key in keys]
        if tagged:
            for key in tagged + (["E"] if "E" in keys else []):
                document.xref_set_key(xref, key, "null")
    for xref in sorted(streams):
        try:
            data = document.xref_stream(xref)
        except Exception:
            continue
        if not data or b"BDC" not in data and b"DP" not in data:
            continue
        cleaned = strip_marked_content_properties(data)
        if cleaned != data:
            document.update_stream(xref, cleaned)


_PDF_WHITESPACE = b" \t\r\n\f\x00"
_PDF_DELIMITERS = b"()<>[]{}/%"


def strip_marked_content_properties(data: bytes) -> bytes:
    """Turn ``/Tag <<...>> BDC`` and ``/Tag /Name BDC`` into ``/Tag BMC`` (and DP into MP).

    The property list is where ``/ActualText``, ``/Alt`` and ``/E`` live.
    ``/OC`` (optional content) is kept: dropping it would show hidden layers.
    Strings, comments and inline images are skipped so their bytes are never
    taken for operators.
    """
    out: list[tuple[int, int, bytes]] = []
    operands: list[tuple[int, int, bytes]] = []  # (start, end, kind)
    i = 0
    n = len(data)
    while i < n:
        c = data[i : i + 1]
        if c in (b" ", b"\t", b"\r", b"\n", b"\f", b"\x00"):
            i += 1
            continue
        if c == b"%":
            while i < n and data[i : i + 1] not in (b"\r", b"\n"):
                i += 1
            continue
        if c == b"(":
            start = i
            i = _skip_literal(data, i)
            operands.append((start, i, b"str"))
            continue
        if data.startswith(b"<<", i):
            start = i
            i = _skip_dict(data, i)
            operands.append((start, i, b"dict"))
            continue
        if c == b"<":
            start = i
            end = data.find(b">", i)
            i = n if end < 0 else end + 1
            operands.append((start, i, b"str"))
            continue
        if c == b"[":
            start = i
            i = _skip_array(data, i)
            operands.append((start, i, b"array"))
            continue
        if c in (b"]", b">", b")", b"{", b"}"):
            i += 1
            continue
        start = i
        i += 1
        while i < n and data[i] not in _PDF_WHITESPACE and data[i] not in _PDF_DELIMITERS:
            i += 1
        token = data[start:i]
        if c == b"/":
            operands.append((start, i, b"name"))
            continue
        if token[:1].isdigit() or token[:1] in (b"-", b"+", b".") or token in (b"true", b"false", b"null"):
            operands.append((start, i, b"num"))
            continue
        # An operator.
        if token in (b"BDC", b"DP") and len(operands) >= 2:
            tag, props = operands[-2], operands[-1]
            if tag[2] == b"name" and props[2] in (b"dict", b"name") and data[tag[0] : tag[1]] != b"/OC":
                out.append((props[0], i, b"BMC" if token == b"BDC" else b"MP"))
        elif token == b"ID":
            # Inline image data runs to the next whitespace-delimited EI.
            j = i + 1
            while j < n:
                found = data.find(b"EI", j)
                if found < 0:
                    j = n
                    break
                before = data[found - 1 : found]
                after = data[found + 2 : found + 3]
                if before in (b" ", b"\t", b"\r", b"\n", b"\f", b"\x00") and (
                    not after or after in (b" ", b"\t", b"\r", b"\n", b"\f", b"\x00")
                ):
                    j = found + 2
                    break
                j = found + 2
            i = j
        operands = []
    if not out:
        return data
    pieces = []
    last = 0
    for start, end, replacement in out:
        pieces.append(data[last:start])
        pieces.append(replacement)
        last = end
    pieces.append(data[last:])
    return b"".join(pieces)


def _skip_literal(data: bytes, i: int) -> int:
    depth = 0
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:  # backslash
            i += 2
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _skip_dict(data: bytes, i: int) -> int:
    depth = 0
    n = len(data)
    while i < n:
        if data.startswith(b"<<", i):
            depth += 1
            i += 2
            continue
        if data.startswith(b">>", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        c = data[i : i + 1]
        if c == b"(":
            i = _skip_literal(data, i)
            continue
        if c == b"<":
            end = data.find(b">", i)
            i = n if end < 0 else end + 1
            continue
        i += 1
    return n


def _skip_array(data: bytes, i: int) -> int:
    depth = 0
    n = len(data)
    while i < n:
        c = data[i : i + 1]
        if c == b"(":
            i = _skip_literal(data, i)
            continue
        if data.startswith(b"<<", i):
            i = _skip_dict(data, i)
            continue
        if c == b"<":
            end = data.find(b">", i)
            i = n if end < 0 else end + 1
            continue
        if c == b"[":
            depth += 1
        elif c == b"]":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def redact_pdf(
    src: Path, dest: Path, engine: RedactionEngine, *, add_watermark: bool = False
) -> RedactionCounts:
    if src.resolve() == dest.resolve():
        raise ValueError("输出路径与原文件相同，已拒绝覆盖原文件")
    document = pymupdf.open(src)
    try:
        if document.is_encrypted:
            raise ValueError(f"不支持加密的 PDF: {src.name}")
        prepare_pdf(document)
        counts: dict[str, int] = {}
        items: list[tuple] = []
        unlocated = 0
        page_total = document.page_count
        for index in range(page_total):
            page = document[index]
            textpage = page_textpage(page)
            text = page.get_text("text", textpage=textpage)
            found = find_page_hits(engine, text)
            located = locate_text_hits(page, found, textpage)
            for hit, usable in zip(found, located):
                if not usable:
                    unlocated += 1
                    continue
                items.append((index, usable, hit.category, hit.text))
                counts[hit.category] = counts.get(hit.category, 0) + 1
        if unlocated:
            raise UnlocatedText(unlocated)
        reason = pdf_image_block_reason(document)
        if reason:
            raise WriteBlocked(reason)
        order = list(getattr(engine, "category_order", []) or [])
        stats = redact_text_placeholders(document, items, engine.label, order)
        image_cache: dict = {}
        image_counts = _redact_images(document, engine, _cache=image_cache)
        merge_counts(counts, image_counts)
        merge_counts(counts, _redact_page_visuals(document, engine, image_cache=image_cache))
        if stats.used:
            append_legend(document, legend_lines(stats.used))
        clear_pdf_hidden(document)
        if add_watermark and counts:
            from doc_redactor.output_names import REVIEW, SENSITIVE
            from doc_redactor.watermark import apply_pdf_watermark

            apply_pdf_watermark(document, REVIEW if image_counts.skipped_images else SENSITIVE)
        dest.parent.mkdir(parents=True, exist_ok=True)
        document.save(dest, garbage=4, clean=True)
    finally:
        document.close()
    return RedactionCounts(counts, stats.short_count, stats.blank_count, image_counts.skipped_images)


_INFO_FIELDS = ("title", "author", "subject", "keywords", "creator", "producer")


def clear_pdf_hidden(document) -> None:
    """Drop document info, XMP, annotations (including widgets), bookmarks, and attachments.

    CLI (`redact_pdf`) and the GUI write path (`scan._write_pdf`) both call this
    immediately before save, after text redactions have already been applied.
    MuPDF writes its own /Producer on save; the original producer string is removed.
    """
    for page in document:
        widget = page.first_widget
        while widget is not None:
            nxt = widget.next
            page.delete_widget(widget)
            widget = nxt
        annot = page.first_annot
        while annot is not None:
            nxt = annot.next
            page.delete_annot(annot)
            annot = nxt
        # Links are not in the annotation chain above. Their URI is still read
        # by pypdf and get_links().
        for link in page.get_links():
            page.delete_link(link)
        # A page thumbnail is a small picture of the page as it was.
        document.xref_set_key(page.xref, "Thumb", "null")
        document.xref_set_key(page.xref, "PieceInfo", "null")
    for name in list(document.embfile_names() or []):
        document.embfile_del(name)
    document.set_toc([])
    document.set_metadata({key: "" for key in _INFO_FIELDS})
    document.set_xml_metadata("")
    document.del_xml_metadata()
    # Custom Info keys (/Sponsor, /ContractNo...) stay after set_metadata.
    if document.xref_get_key(-1, "Info")[0] != "null":
        document.xref_set_key(-1, "Info", "null")
    # Application private data (Illustrator and others) can hold a copy of the page.
    document.xref_set_key(document.pdf_catalog(), "PieceInfo", "null")
    _drop_catalog_attachments(document)
    _rename_layers(document)
    # MuPDF keeps the first /ID string of the original on save; anything could
    # sit there. Write a fresh random one (both halves, the second is redone on save).
    new_id = secrets.token_hex(16)
    document.xref_set_key(-1, "ID", f"[<{new_id}> <{new_id}>]")


def _rename_layers(document) -> None:
    """Optional content groups keep working; only their names are replaced."""
    for number, xref in enumerate(sorted(document.get_ocgs() or {}), start=1):
        document.xref_set_key(xref, "Name", f"(Layer {number})")


def _drop_catalog_attachments(document) -> None:
    catalog = document.pdf_catalog()
    for key in ("AcroForm", "PageMode", "PageLabels"):
        kind, _value = document.xref_get_key(catalog, key)
        if kind != "null":
            document.xref_set_key(catalog, key, "null")
    kind, value = document.xref_get_key(catalog, "Names")
    if kind != "xref":
        return
    names_xref = int(value.replace("0 R", "").strip())
    embedded_kind, _embedded = document.xref_get_key(names_xref, "EmbeddedFiles")
    if embedded_kind != "null":
        document.xref_set_key(names_xref, "EmbeddedFiles", "null")


def redact_text_placeholders(document, items, label, category_order: list[str] | None = None) -> PlaceholderStats:
    """Delete each hit's rectangles and write one single-line placeholder.

    ``items`` are ``(page_index, rects, category)`` or
    ``(page_index, rects, category, text)``. Every rectangle is deleted.
    The label sits on one segment (see ``placeholder_rect``). The other
    segments of a cross-line hit stay blank. ``resolve`` runs once per hit.
    """
    plan = ShortPlan(category_order)
    stats = PlaceholderStats()
    by_page: dict[int, list[tuple]] = {}
    page_total = document.page_count
    for item in items:
        page_index, rects, category = item[0], item[1], item[2]
        text = item[3] if len(item) > 3 else ""
        if page_index < 0 or page_index >= page_total or not rects:
            continue
        by_page.setdefault(page_index, []).append((rects, category, text))
    for page_index, jobs in by_page.items():
        page = document[page_index]
        fills: list[tuple] = []
        placed = False
        glyphs = None
        # Images and vector paths are not deleted, only covered by the white
        # fill; a box that meets one keeps its whole height (M1, PR #40).
        under_boxes: list[tuple[float, float, float, float]] = []
        for info in page.get_image_info():
            r = info["bbox"]
            if r[2] > r[0] and r[3] > r[1]:
                under_boxes.append((float(r[0]), float(r[1]), float(r[2]), float(r[3])))
        for path in page.get_drawings():
            r = path["rect"]
            if r.x1 > r.x0 and r.y1 > r.y0:
                under_boxes.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
        under_boxes.sort(key=lambda b: b[1])
        prepared_jobs: list[tuple[list[tuple[pymupdf.Rect, bool]], str, str]] = []
        non_under_boxes: list[tuple[float, float, float, float]] = []
        for rects, category, text in jobs:
            job_boxes: list[tuple[pymupdf.Rect, bool]] = []
            for rect in rects:
                box = pymupdf.Rect(rect)
                if box.is_empty or box.width <= 0 or box.height <= 0:
                    continue
                bx0, by0, bx1, by1 = float(box.x0), float(box.y0), float(box.x1), float(box.y1)
                hits_under = False
                for ux0, uy0, ux1, uy1 in under_boxes:
                    if uy0 >= by1:
                        break
                    if uy1 > by0 and ux0 < bx1 and ux1 > bx0:
                        hits_under = True
                        break
                if not hits_under:
                    non_under_boxes.append((bx0, by0, bx1, by1))
                job_boxes.append((box, hits_under))
            if job_boxes:
                prepared_jobs.append((job_boxes, category, text))
        if non_under_boxes:
            glyphs = _page_glyphs_for_boxes(page, non_under_boxes)
        trimmed: list[tuple] = []
        for job_boxes, category, text in prepared_jobs:
            usable = []
            for box, hits_under in job_boxes:
                if hits_under:
                    cut = box
                else:
                    cut = _redaction_box(box, glyphs)
                page.add_redact_annot(cut, fill=(1, 1, 1), cross_out=False)
                if cut != box:
                    trimmed.append((box, _hit_glyphs(box, glyphs)))
                usable.append(box)
                placed = True
            if not usable:
                continue
            full = label(category)
            code, title = plan.resolve(category)
            anchor = placeholder_rect(usable, full, code, text) or usable[0]
            fills.append((anchor, full, code, title))
        if not placed:
            continue
        # images=0 keeps image xobjects intact so a later OCR pass can see them.
        page.apply_redactions(images=0, graphics=0, text=0)
        if trimmed:
            # A trimmed box that left a glyph of its own line behind is redone
            # with the whole box: never keep hit text to save a neighbour.
            _redo_trimmed(page, trimmed)
        batch_shape = (
            page.new_shape()
            if (_write_choice is _ORIG_WRITE_CHOICE and _commit_textbox is _ORIG_COMMIT_TEXTBOX)
            else None
        )
        batch_dirty = False
        for box, full, code, title in fills:
            if batch_shape is not None:
                kind, wrote = _write_choice_on_shape(batch_shape, box, full, code)
                if wrote:
                    batch_dirty = True
            else:
                kind = _write_choice(page, box, full, code)
            if kind == "short":
                stats.short_count += 1
                stats.used.append((code, title, full))
            elif kind == "blank":
                stats.blank_count += 1
        if batch_dirty:
            batch_shape.commit()
    return stats


# MuPDF removes every glyph whose box touches a redaction rectangle. A hit's
# rectangle is its glyph boxes from rawdict (ascender to descender; the
# height depends on the font: Helvetica about 1.37 × the font size, Times
# 1.334, Courier 1.249, the built-in CJK font 1.200), so with lines closer than that it also touched the
# line above or below and removed it (#38). The redaction box is trimmed
# vertically to stay clear of other lines' glyphs; the placeholder still
# uses the whole box.
_CORE = 0.15  # the trimmed box must keep this inner part of the hit's height
_MIN_CORE_OVERLAP = 0.3


def _page_glyphs(page) -> list[tuple[pymupdf.Rect, int]]:
    """(glyph box, line number) for every visible character of the page."""
    out: list[tuple[pymupdf.Rect, int]] = []
    line_no = 0
    for block in page.get_text("rawdict").get("blocks", ()):
        for line in block.get("lines", ()):
            line_no += 1
            for span in line.get("spans", ()):
                for ch in span.get("chars", ()):
                    if not (ch.get("c") or "").strip():
                        continue
                    box = pymupdf.Rect(ch["bbox"])
                    if box.width > 0 and box.height > 0:
                        out.append((box, line_no))
    return out


class _GlyphIndex:
    """The page's glyphs on a coarse grid, so a box only looks at the glyphs
    near it instead of every glyph of the page (S1, PR #40)."""

    STEP_Y = 4.0
    STEP_X = 24.0

    def __init__(self, glyphs):
        self.items = list(glyphs)
        self.cells: dict[tuple[int, int], list[int]] = {}
        for index, (glyph, _line) in enumerate(self.items):
            for cell in self._cells(glyph, 0):
                self.cells.setdefault(cell, []).append(index)

    def _cells(self, box, pad):
        for ky in range(int(box.y0 // self.STEP_Y) - pad, int(box.y1 // self.STEP_Y) + pad + 1):
            for kx in range(int(box.x0 // self.STEP_X) - pad, int(box.x1 // self.STEP_X) + pad + 1):
                yield ky, kx

    def near(self, box: pymupdf.Rect):
        """Each glyph that may meet ``box`` (one cell of slack), once."""
        found: set[int] = set()
        for cell in self._cells(box, 1):
            found.update(self.cells.get(cell, ()))
        return [self.items[index] for index in sorted(found)]


class _FastGlyphIndex:
    """Filtered glyphs stored as plain 5-tuples ``(x0, y0, x1, y1, line_no)`` on a coarse grid."""

    STEP_Y = 4.0
    STEP_X = 24.0

    def __init__(self, glyphs: list[tuple[float, float, float, float, int]]):
        self.items = glyphs
        self.cells: dict[tuple[int, int], list[int]] = {}
        step_y = self.STEP_Y
        step_x = self.STEP_X
        cells = self.cells
        for index, (x0, y0, x1, y1, _line_no) in enumerate(glyphs):
            ky0 = int(y0 // step_y)
            ky1 = int(y1 // step_y)
            kx0 = int(x0 // step_x)
            kx1 = int(x1 // step_x)
            for ky in range(ky0, ky1 + 1):
                for kx in range(kx0, kx1 + 1):
                    key = (ky, kx)
                    bucket = cells.get(key)
                    if bucket is None:
                        cells[key] = [index]
                    else:
                        bucket.append(index)

    def near(self, box) -> list[tuple[float, float, float, float, int]]:
        """Each glyph 5-tuple that may meet ``box`` (one cell of slack), once, in order."""
        if not self.items:
            return []
        x0, y0, x1, y1 = box[0], box[1], box[2], box[3]
        step_y = self.STEP_Y
        step_x = self.STEP_X
        cells = self.cells
        found: set[int] = set()
        for ky in range(int(y0 // step_y) - 1, int(y1 // step_y) + 2):
            for kx in range(int(x0 // step_x) - 1, int(x1 // step_x) + 2):
                bucket = cells.get((ky, kx))
                if bucket is not None:
                    found.update(bucket)
        if not found:
            return []
        items = self.items
        return [items[index] for index in sorted(found)]


def _merge_y_intervals(target_boxes, margin: float = 2.0) -> tuple[list[float], list[float]]:
    """Merge sorted ``[by0 - margin, by1 + margin]`` intervals into disjoint ``(starts, ends)``."""
    raw = sorted((float(b[1]) - margin, float(b[3]) + margin) for b in target_boxes)
    if not raw:
        return [], []
    starts = [raw[0][0]]
    ends = [raw[0][1]]
    for s, e in raw[1:]:
        if s <= ends[-1]:
            if e > ends[-1]:
                ends[-1] = e
        else:
            starts.append(s)
            ends.append(e)
    return starts, ends


def _page_glyphs_for_boxes(page, target_boxes) -> _FastGlyphIndex:
    """Build a ``_FastGlyphIndex`` keeping only visible glyphs on lines overlapping ``target_boxes``."""
    if not target_boxes:
        return _FastGlyphIndex([])
    starts, ends = _merge_y_intervals(target_boxes, margin=2.0)
    out: list[tuple[float, float, float, float, int]] = []
    line_no = 0
    page_rect = page.rect
    page_h = float(page_rect.height)
    band_h = sum(e - s for s, e in zip(starts, ends))
    use_clip = page.rotation == 0 and len(starts) <= 12 and page_h > 0 and band_h < page_h * 0.5
    if use_clip:
        rx0 = min(float(page_rect.x0), min(float(b[0]) for b in target_boxes) - 2.0)
        rx1 = max(float(page_rect.x1), max(float(b[2]) for b in target_boxes) + 2.0)
        raw_sources = (
            page.get_text("rawdict", clip=pymupdf.Rect(rx0, s, rx1, e))
            for s, e in zip(starts, ends)
        )
    else:
        raw_sources = (page.get_text("rawdict"),)
    for raw in raw_sources:
        for block in raw.get("blocks", ()):
            lines = block.get("lines", ())
            if not lines:
                continue
            bb = block.get("bbox")
            if bb is not None:
                idx = bisect_right(starts, bb[3]) - 1
                if idx < 0 or ends[idx] < bb[1]:
                    line_no += len(lines)
                    continue
            for line in lines:
                line_no += 1
                lb = line.get("bbox")
                if lb is not None:
                    idx = bisect_right(starts, lb[3]) - 1
                    if idx < 0 or ends[idx] < lb[1]:
                        continue
                for span in line.get("spans", ()):
                    for ch in span.get("chars", ()):
                        c = ch.get("c")
                        if not c or c == " " or not c.strip():
                            continue
                        x0, y0, x1, y1 = ch["bbox"]
                        if x1 > x0 and y1 > y0:
                            out.append((x0, y0, x1, y1, line_no))
    return _FastGlyphIndex(out)


def _near(glyphs, box):
    return glyphs.near(box) if isinstance(glyphs, (_GlyphIndex, _FastGlyphIndex)) else glyphs


def _centre_in(glyph: pymupdf.Rect, box: pymupdf.Rect) -> bool:
    cx = (glyph.x0 + glyph.x1) / 2
    cy = (glyph.y0 + glyph.y1) / 2
    return box.x0 <= cx <= box.x1 and box.y0 <= cy <= box.y1


def _own_line(box: pymupdf.Rect, glyphs) -> int | None:
    """The rawdict line the hit box was built from: the line of the glyph
    inside it whose top and bottom match the box best."""
    bx0, by0, bx1, by1 = box.x0, box.y0, box.x1, box.y1
    best, score = None, None
    if isinstance(glyphs, _FastGlyphIndex):
        for gx0, gy0, gx1, gy1, line_no in glyphs.near(box):
            cx = (gx0 + gx1) * 0.5
            cy = (gy0 + gy1) * 0.5
            if bx0 <= cx <= bx1 and by0 <= cy <= by1:
                diff = abs(gy0 - by0) + abs(gy1 - by1)
                if score is None or diff < score:
                    best, score = line_no, diff
        return best
    for glyph, line_no in _near(glyphs, box):
        if not _centre_in(glyph, box):
            continue
        diff = abs(glyph.y0 - by0) + abs(glyph.y1 - by1)
        if score is None or diff < score:
            best, score = line_no, diff
    return best


def _redaction_box(box: pymupdf.Rect, glyphs) -> pymupdf.Rect:
    """``box`` trimmed so it touches no glyph of another line, or ``box``
    itself when trimming would not leave enough of the hit's height."""
    own = _own_line(box, glyphs)
    if own is None:
        return box
    bx0, by0, bx1, by1 = box.x0, box.y0, box.x1, box.y1
    y0, y1 = by0, by1
    mid = (by0 + by1) * 0.5
    if isinstance(glyphs, _FastGlyphIndex):
        for gx0, gy0, gx1, gy1, line_no in glyphs.near(box):
            if line_no == own:
                continue
            if (gx1 if gx1 < bx1 else bx1) <= (gx0 if gx0 > bx0 else bx0):
                continue
            if (gy1 if gy1 < y1 else y1) <= (gy0 if gy0 > y0 else y0):
                continue
            if (gy0 + gy1) * 0.5 >= mid:
                if gy0 < y1:
                    y1 = gy0
            else:
                if gy1 > y0:
                    y0 = gy1
    else:
        for glyph, line_no in _near(glyphs, box):
            if line_no == own:
                continue
            if min(glyph.x1, bx1) <= max(glyph.x0, bx0):
                continue
            if min(glyph.y1, y1) <= max(glyph.y0, y0):
                continue
            if (glyph.y0 + glyph.y1) / 2 >= mid:
                y1 = min(y1, glyph.y0)
            else:
                y0 = max(y0, glyph.y1)
    if (y0, y1) == (by0, by1):
        return box
    core0 = by0 + _CORE * box.height
    core1 = by1 - _CORE * box.height
    if min(y1, core1) - max(y0, core0) < _MIN_CORE_OVERLAP:
        return box
    return pymupdf.Rect(bx0, y0, bx1, y1)


def _hit_glyphs(box: pymupdf.Rect, glyphs) -> list[pymupdf.Rect]:
    """Glyph boxes of the hit itself: its own line, centre inside the box."""
    own = _own_line(box, glyphs)
    if isinstance(glyphs, _FastGlyphIndex):
        bx0, by0, bx1, by1 = box.x0, box.y0, box.x1, box.y1
        return [
            pymupdf.Rect(gx0, gy0, gx1, gy1)
            for gx0, gy0, gx1, gy1, line_no in glyphs.near(box)
            if line_no == own and bx0 <= (gx0 + gx1) * 0.5 <= bx1 and by0 <= (gy0 + gy1) * 0.5 <= by1
        ]
    return [glyph for glyph, line_no in _near(glyphs, box) if line_no == own and _centre_in(glyph, box)]


def _same_box(a, b, tol: float = 0.25) -> bool:
    return (
        abs(a[0] - b[0]) <= tol
        and abs(a[1] - b[1]) <= tol
        and abs(a[2] - b[2]) <= tol
        and abs(a[3] - b[3]) <= tol
    )


def _redo_trimmed(page, trimmed) -> None:
    again = []
    target_boxes = [mine for _box, hit_glyphs in trimmed for mine in hit_glyphs]
    remaining = _page_glyphs_for_boxes(page, target_boxes)
    for box, hit_glyphs in trimmed:
        if any(_same_box(glyph, mine) for mine in hit_glyphs for glyph in remaining.near(mine)):
            again.append(box)
    for box in again:
        page.add_redact_annot(box, fill=(1, 1, 1), cross_out=False)
    if again:
        page.apply_redactions(images=0, graphics=0, text=0)


def _write_choice(page, rect, full: str, short: str) -> str:
    """Full label, then short code, then blank. Never a clipped string."""
    for kind, text in (("full", full), ("short", short)):
        if not text:
            continue
        size = fitted_fontsize(rect, text)
        if size is None:
            continue
        if _commit_textbox(page, rect, text, size, _font_for(text)):
            return kind
    return "blank"


def _write_choice_on_shape(shape, rect, full: str, short: str) -> tuple[str, bool]:
    """Full label, then short code, then blank on a shared Shape. Returns (kind, wrote)."""
    for kind, text in (("full", full), ("short", short)):
        if not text:
            continue
        size = fitted_fontsize(rect, text)
        if size is None:
            continue
        leftover = shape.insert_textbox(
            rect,
            text,
            fontsize=size,
            fontname=_font_for(text),
            color=(0, 0, 0),
            align=pymupdf.TEXT_ALIGN_LEFT,
        )
        if leftover >= 0:
            return kind, True
    return "blank", False


def fill_placeholder(page, rect, text: str, *, min_size: float = MIN_PLACEHOLDER_SIZE) -> bool:
    """Write ``text`` on one line inside ``rect``, or write nothing.

    Original page text must already have been deleted (apply_redactions).
    The size starts near the box height and stops at ``min_size``. A box that
    cannot hold the whole string is left empty — never a shortened label.
    """
    box = pymupdf.Rect(rect)
    size = fitted_fontsize(box, text, min_size=min_size)
    if size is None:
        return False
    return _commit_textbox(page, box, text, size, _font_for(text))


def _commit_textbox(page, rect, text: str, fontsize: float, fontname: str) -> bool:
    shape = page.new_shape()
    leftover = shape.insert_textbox(
        rect,
        text,
        fontsize=fontsize,
        fontname=fontname,
        color=(0, 0, 0),
        align=pymupdf.TEXT_ALIGN_LEFT,
    )
    if leftover < 0:
        return False
    shape.commit()
    return True


_ORIG_WRITE_CHOICE = _write_choice
_ORIG_COMMIT_TEXTBOX = _commit_textbox


def _font_runs(text: str):
    """Split into helv and china-s runs so ASCII keeps a proportional advance.

    A CJK font draws every character one em wide. pdftotext then treats the
    gaps inside ``[SP]`` as columns and reads the line out of order.
    """
    if not text:
        return
    font = _font_for(text[0])
    chunk = [text[0]]
    for ch in text[1:]:
        nxt = _font_for(ch)
        if nxt == font:
            chunk.append(ch)
            continue
        yield font, "".join(chunk)
        font = nxt
        chunk = [ch]
    yield font, "".join(chunk)


def _insert_mixed(page, x: float, y: float, text: str, fontsize: float) -> None:
    cursor = float(x)
    for font, chunk in _font_runs(text):
        page.insert_text((cursor, y), chunk, fontname=font, fontsize=fontsize, color=(0, 0, 0))
        if font == "helv":
            cursor += pymupdf.get_text_length(chunk, fontname="helv", fontsize=fontsize)
        else:
            cursor += len(chunk) * fontsize


def append_legend(document, lines: list[str]) -> None:
    """Add one unrotated page that explains the short codes used in this file."""
    if not lines:
        return
    template = document[document.page_count - 1]
    width = float(template.rect.width)
    height = float(template.rect.height)
    page = document.new_page(width=width, height=height)
    _insert_mixed(page, 72, 72, LEGEND_TITLE, 16)
    y = 108.0
    limit = height - 80
    for line in lines:
        if y > limit:
            break
        _insert_mixed(page, 72, y, line, 12)
        y += 22
    footer_y = min(max(y + 28, height - 56), height - 28)
    _insert_mixed(page, 72, footer_y, LEGEND_FOOTER, 11)


def find_hit_rects(page, hit: Hit, textpage) -> list[tuple[float, float, float, float]]:
    """Rectangles for this hit only, one per text line it covers.

    Offsets into the textpage's plain text select this hit. A line that matches
    character for character uses those glyphs. A line that does not is placed
    only from that line's own rawdict glyphs, and only when the plain text and
    the glyph string contain the fragment the same number of times. A cross-line
    hit returns one rectangle per line, including a one-character fragment.

    Those boxes are already in the space ``add_redact_annot`` and
    ``insert_textbox`` use. Extraction and redaction annotations temporarily
    clear ``/Rotate``, and ``insert_textbox`` adds the CropBox origin itself.
    Multiplying by ``page.derotation_matrix`` would move the placeholder off
    the deleted glyphs.
    """
    located = locate_text_hits(page, [hit], textpage)
    return located[0] if located else []


@dataclass
class _Aligned:
    """One plain-text line and, when known, the rawdict line it belongs to."""

    start: int
    end: int
    text: str
    entries: list | None
    bbox: tuple | None
    pieces: list | None = None


def locate_text_hits(page, hits, textpage=None) -> list[list[tuple[float, float, float, float]]]:
    """One rectangle list per hit. Empty means that hit is unlocated.

    Hits on this page whose rectangles are the same, or overlap by more than
    half the smaller box, are all returned empty so each one is counted.
    """
    if not hits:
        return []
    if textpage is None:
        textpage = page_textpage(page)
    text = page.get_text("text", textpage=textpage)
    raw = page.get_text("rawdict", textpage=textpage)
    aligned = _align_lines(text, raw)
    groups: list[list[tuple[float, float, float, float]]] = []
    for hit in hits:
        rects = _rects_for_hit(hit, aligned)
        groups.append(
            [
                (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))
                for rect in rects
            ]
        )
    return _without_shared_rects(groups)


def _plain_lines(text: str) -> list[tuple[int, int, str]]:
    """Lines of ``get_text("text")``. Offsets exclude the newline itself.

    A trailing newline does not add an empty line. A blank line stays, with
    equal start and end, so later lines keep the offsets ``find_hits`` used.
    """
    lines: list[tuple[int, int, str]] = []
    start = 0
    for index, ch in enumerate(text):
        if ch != "\n":
            continue
        lines.append((start, index, text[start:index]))
        start = index + 1
    if start < len(text):
        lines.append((start, len(text), text[start:]))
    elif not lines:
        lines.append((0, 0, ""))
    return lines


def _raw_lines(raw: dict):
    """Yield ``(pieces, line_bbox, text)`` for text lines that have glyphs.

    ``line_bbox`` is the rawdict line box, not the union of whatever glyphs
    remain. A line whose characters were dropped still keeps that box, so a
    later search can clip to the original line.
    """
    for block in raw.get("blocks") or []:
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines") or []:
            pieces = []
            for span in line.get("spans") or []:
                for ch in span.get("chars") or []:
                    value = ch.get("c") or ""
                    bbox = ch.get("bbox")
                    if not value or not bbox or len(bbox) < 4:
                        continue
                    pieces.append(
                        (
                            value,
                            (
                                float(bbox[0]),
                                float(bbox[1]),
                                float(bbox[2]),
                                float(bbox[3]),
                            ),
                        )
                    )
            if not pieces:
                continue
            text = "".join(value for value, _bbox in pieces)
            raw_box = line.get("bbox")
            if raw_box and len(raw_box) >= 4:
                bbox = tuple(float(value) for value in raw_box[:4])
            else:
                bbox = (
                    min(item[1][0] for item in pieces),
                    min(item[1][1] for item in pieces),
                    max(item[1][2] for item in pieces),
                    max(item[1][3] for item in pieces),
                )
            yield pieces, bbox, text


def _is_subsequence(needle: str, hay: str) -> bool:
    pos = 0
    for ch in hay:
        if ch == needle[pos]:
            pos += 1
            if pos == len(needle):
                return True
    return False


def _line_similarity(plain: str, raw: str) -> int:
    """How safely ``raw`` can stand in for ``plain``. Zero means do not pair.

    The whole shorter string must be a prefix, a substring, or (when it is at
    least two characters) a subsequence. A shared one-character prefix is not
    enough on its own unless one line actually starts with the other.
    """
    if not plain or not raw:
        return 0
    if plain == raw:
        return 1000 + len(plain)
    if plain.startswith(raw) or raw.startswith(plain):
        return 800 + min(len(plain), len(raw))
    if plain in raw or raw in plain:
        return 600 + min(len(plain), len(raw))
    shorter, longer = (plain, raw) if len(plain) <= len(raw) else (raw, plain)
    if len(shorter) >= 2 and _is_subsequence(shorter, longer):
        return 300 + len(shorter)
    return 0


def _best_pairs(plain_lines: list[tuple[int, int, str]], raw_lines: list) -> dict[int, int]:
    """Pair plain lines with raw lines without crossing, highest total score.

    Pairs keep line order: if plain line i goes to raw line j, a later plain
    line can only go to a later raw line. A greedy best-score-first pick could
    swap two neighbouring lines and give each hit the other line's box.
    """
    n, m = len(plain_lines), len(raw_lines)
    score = [[_line_similarity(plain_lines[i][2], raw_lines[j][2]) for j in range(m)] for i in range(n)]
    # best[i][j]: highest total for plain[i:] and raw[j:].
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            take = score[i][j] + best[i + 1][j + 1] if score[i][j] > 0 else 0
            best[i][j] = max(take, best[i + 1][j], best[i][j + 1])
    pairing: dict[int, int] = {}
    i = j = 0
    while i < n and j < m:
        if score[i][j] > 0 and best[i][j] == score[i][j] + best[i + 1][j + 1]:
            pairing[i] = j
            i += 1
            j += 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairing


def _entries_for_line(line_text: str, pieces, line_id: int, base: int):
    entries = []
    pos = 0
    for value, bbox in pieces:
        if not line_text.startswith(value, pos):
            return None
        entries.append((base + pos, base + pos + len(value), bbox, line_id))
        pos += len(value)
    if pos != len(line_text):
        return None
    return entries


def _align_lines(text: str, raw: dict) -> list[_Aligned]:
    """Pair plain lines with rawdict lines. A bad line does not move the others.

    Equal lines map character by character. A line that does not match keeps
    its rawdict box when one can be paired, and has no box otherwise. Nothing
    is searched across the whole page.
    """
    plain = _plain_lines(text)
    raw_lines = list(_raw_lines(raw))
    matcher = difflib.SequenceMatcher(
        a=[item[2] for item in plain],
        b=[item[2] for item in raw_lines],
        autojunk=False,
    )
    aligned: list[_Aligned] = []
    line_id = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            continue
        if tag == "equal":
            for offset, (start, end, line_text) in enumerate(plain[i1:i2]):
                pieces, bbox, _raw_text = raw_lines[j1 + offset]
                entries = _entries_for_line(line_text, pieces, line_id, start)
                aligned.append(_Aligned(start, end, line_text, entries, bbox, pieces))
                line_id += 1
            continue
        if tag == "delete":
            for start, end, line_text in plain[i1:i2]:
                aligned.append(_Aligned(start, end, line_text, None, None))
                line_id += 1
            continue
        plain_slice = plain[i1:i2]
        raw_slice = raw_lines[j1:j2]
        pairing = _best_pairs(plain_slice, raw_slice)
        for offset, (start, end, line_text) in enumerate(plain_slice):
            raw_index = pairing.get(offset)
            if raw_index is None:
                aligned.append(_Aligned(start, end, line_text, None, None))
            else:
                pieces, bbox, _raw_text = raw_slice[raw_index]
                aligned.append(_Aligned(start, end, line_text, None, bbox, pieces))
            line_id += 1
    return aligned


def _find_spans(haystack: str, needle: str) -> list[int]:
    """Start offsets of exact, case-sensitive occurrences. Overlaps count."""
    if not needle:
        return []
    spans = []
    pos = 0
    while True:
        found = haystack.find(needle, pos)
        if found < 0:
            break
        spans.append(found)
        pos = found + 1
    return spans


def _glyph_chars(pieces) -> list[tuple[str, tuple]]:
    chars = []
    for value, bbox in pieces or []:
        for ch in value:
            chars.append((ch, bbox))
    return chars


def _center_in_line(rect, bbox) -> bool:
    y0 = min(float(bbox[1]), float(bbox[3]))
    y1 = max(float(bbox[1]), float(bbox[3]))
    cy = (float(rect.y0) + float(rect.y1)) / 2.0
    return y0 <= cy <= y1


def _rects_from_glyphs(line: _Aligned, fragment: str, local_s: int) -> list:
    """Box of the k-th exact fragment in this line's glyphs, or nothing.

    ``k`` and the total are counted with ``_find_spans`` on the plain line and
    on the glyph string. The hit text is already the original casing, so the
    comparison stays exact. A different count, a missing k-th occurrence, or a
    box whose vertical center sits outside this line is not a location.
    """
    if line.bbox is None:
        return []
    chars = _glyph_chars(line.pieces)
    if not chars:
        return []
    glyph_text = "".join(ch for ch, _bbox in chars)
    plain_spans = _find_spans(line.text, fragment)
    glyph_spans = _find_spans(glyph_text, fragment)
    if len(plain_spans) != len(glyph_spans) or not plain_spans:
        return []
    k = sum(1 for start in plain_spans if start < local_s)
    if k >= len(plain_spans) or k >= len(glyph_spans) or plain_spans[k] != local_s:
        return []
    start = glyph_spans[k]
    end = start + len(fragment)
    if end > len(chars):
        return []
    rect = None
    for _ch, bbox in chars[start:end]:
        piece = pymupdf.Rect(bbox)
        rect = piece if rect is None else rect | piece
    if rect is None or rect.is_empty or rect.width <= 0 or rect.height <= 0:
        return []
    if not _center_in_line(rect, line.bbox):
        return []
    return [rect]


def _box_tuple(rect) -> tuple[float, float, float, float]:
    if isinstance(rect, (tuple, list)):
        return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    return (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))


def _box_area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap_over_half(left, right) -> bool:
    """True when the boxes are the same or the overlap exceeds half the smaller one."""
    a = _box_tuple(left)
    b = _box_tuple(right)
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    smaller = min(_box_area(a), _box_area(b))
    return smaller > 0 and inter > smaller * 0.5


def _without_shared_rects(groups: list[list[tuple[float, float, float, float]]]):
    bad: set[int] = set()
    for i in range(len(groups)):
        if not groups[i]:
            continue
        for j in range(i + 1, len(groups)):
            if not groups[j]:
                continue
            if any(_overlap_over_half(a, b) for a in groups[i] for b in groups[j]):
                bad.add(i)
                bad.add(j)
    return [[] if index in bad else group for index, group in enumerate(groups)]


def _rects_for_hit(hit: Hit, aligned: list[_Aligned]) -> list:
    """Rectangles for this hit. Any fragment that cannot be placed drops the hit."""
    start, end = hit.start, hit.end
    if end <= start:
        return []
    collected = []
    for line in aligned:
        if line.end <= start or line.start >= end:
            continue
        if line.entries is not None:
            rects = _rects_covering(line.entries, start, end)
            if rects:
                collected.extend(rects)
                continue
        local_s = max(0, start - line.start)
        local_e = min(len(line.text), end - line.start)
        if local_e <= local_s:
            continue
        fragment = line.text[local_s:local_e]
        if not fragment.strip():
            continue
        found = _rects_from_glyphs(line, fragment, local_s)
        if not found:
            return []
        collected.extend(found)
    return collected


def _rects_covering(entries, start: int, end: int) -> list:
    if end <= start:
        return []
    grouped = []
    current_line = None
    current = None
    for cstart, cend, bbox, line_id in entries:
        if cend <= start or cstart >= end:
            continue
        rect = pymupdf.Rect(bbox)
        rect.normalize()
        if current is None or current_line != line_id:
            if current is not None and not current.is_empty:
                grouped.append(current)
            current = rect
            current_line = line_id
        else:
            current |= rect
    if current is not None and not current.is_empty:
        grouped.append(current)
    return [rect for rect in grouped if rect.width > 0 and rect.height > 0]


def _analyze_pdf_image(image, engine):
    try:
        entities = analyze_image_entities(image, engine, visual=False)
    except TypeError:
        entities = analyze_image_entities(image, engine)
    # Native-pixel QR pass: a 30-pt page-corner code can be a small xref that
    # the page render at even 288 DPI still under-samples.
    from doc_redactor.detectors import QR_NAME, detect_qr_boxes, qr_location_text

    detectors = getattr(engine, "detectors", set()) or set()
    # Full-page scans are handled by _redact_page_visuals at DETECT_DPI.
    # Native QR here is for small embedded codes (page-corner 30-pt images).
    if QR_NAME in detectors and min(image.size) <= 800:
        already = [box for item in entities if item.get("category") == QR_NAME for box in item.get("boxes") or []]
        index = len(already)
        for box in detect_qr_boxes(image):
            if any(_boxes_close(box, other) for other in already):
                continue
            index += 1
            already.append(box)
            entities.append(
                {
                    "category": QR_NAME,
                    "text": qr_location_text(1, index),
                    "start": 0,
                    "end": 0,
                    "boxes": [box],
                }
            )
    return entities


def _boxes_close(a, b, overlap: float = 0.3) -> bool:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    inter = max(0, min(ax0 + aw, bx0 + bw) - max(ax0, bx0)) * max(0, min(ay0 + ah, by0 + bh) - max(ay0, by0))
    if inter <= 0:
        return False
    return inter / min(max(aw * ah, 1), max(bw * bh, 1)) >= overlap


def image_content_key(image: Image.Image) -> tuple[str, tuple[int, int], bytes]:
    """Content-addressable pixel key so duplicate images across xrefs run OCR/vision once."""
    return (image.mode, image.size, hashlib.blake2b(image.tobytes(), digest_size=16).digest())


def has_qr_like_drawings(
    page, *, exclude_rects: list[pymupdf.Rect] | None = None
) -> tuple[bool, list[pymupdf.Rect]]:
    """Detect tight clusters of compact vector primitives that could be a drawn QR code.

    Excludes long thin borders/rules, large cell backgrounds, and sparse corner dots.
    Returns ``(found, cluster_rects)`` in unrotated redaction space.
    """
    boxes: list[tuple[float, float, float, float]] = []
    for d in page.get_drawings():
        r = pymupdf.Rect(d["rect"])
        if r.is_empty or r.width <= 0 or r.height <= 0:
            continue
        w, h = r.width, r.height
        mn, mx = min(w, h), max(w, h)
        items = d.get("items") or ()
        if len(items) >= 15:
            re_rects: list[tuple[float, float, float, float]] = []
            for it in items:
                if it and it[0] == "re" and len(it) >= 2:
                    rr = pymupdf.Rect(it[1])
                    if not rr.is_empty and rr.width > 0 and rr.height > 0:
                        rmn, rmx = min(rr.width, rr.height), max(rr.width, rr.height)
                        if (rmn < 1.0 and rmx > 20.0) or (rmx / rmn > 10.0 and rmx > 15.0):
                            continue
                        re_rects.append((float(rr.x0), float(rr.y0), float(rr.x1), float(rr.y1)))
            if len(re_rects) >= 15:
                boxes.extend(re_rects)
                continue
            if 12.0 <= mx <= 400.0 and mx / max(mn, 1e-6) <= 2.5:
                box_t = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
                boxes.extend([box_t] * min(len(items), 20))
            continue
        if (mn < 1.0 and mx > 20.0) or (mx / mn > 10.0 and mx > 15.0):
            continue
        if mx > 40.0:
            continue
        boxes.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
    if exclude_rects:
        ex = [(float(er.x0), float(er.y0), float(er.x1), float(er.y1)) for er in exclude_rects]
        boxes = [
            b
            for b in boxes
            if not any(b[0] >= e[0] and b[1] >= e[1] and b[2] <= e[2] and b[3] <= e[3] for e in ex)
        ]
    if len(boxes) < 15:
        return False, []
    gap = 8.0
    clusters: list[tuple[float, float, float, float, int]] = []
    for bx0, by0, bx1, by1 in sorted(boxes):
        merged: list[tuple[float, float, float, float, int]] = []
        nx0, ny0, nx1, ny1, ncnt = bx0, by0, bx1, by1, 1
        for cx0, cy0, cx1, cy1, ccnt in clusters:
            if nx0 - gap <= cx1 and cx0 - gap <= nx1 and ny0 - gap <= cy1 and cy0 - gap <= ny1:
                nx0, ny0, nx1, ny1 = min(nx0, cx0), min(ny0, cy0), max(nx1, cx1), max(ny1, cy1)
                ncnt += ccnt
            else:
                merged.append((cx0, cy0, cx1, cy1, ccnt))
        merged.append((nx0, ny0, nx1, ny1, ncnt))
        clusters = merged
    out: list[pymupdf.Rect] = []
    page_rect = page.mediabox
    for cx0, cy0, cx1, cy1, ccnt in clusters:
        if ccnt < 15:
            continue
        cw, ch = cx1 - cx0, cy1 - cy0
        mn, mx = min(cw, ch), max(cw, ch)
        if mx < 12.0 or mn <= 0 or mx / mn > 2.5:
            continue
        if mx > 350.0 and ccnt < 100:
            continue
        pad = max(8.0, 0.15 * mx)
        rect = pymupdf.Rect(cx0 - pad, cy0 - pad, cx1 + pad, cy1 + pad) & page_rect
        if not rect.is_empty:
            out.append(rect)
    return bool(out), out


def page_image_placements_self_contained(
    page, decoded_xrefs: set[int], skipped_xrefs: dict[int, int]
) -> tuple[bool, list[dict]]:
    """True when every image placement on ``page`` is a decoded, upright, non-overlapping xref."""
    infos = page.get_image_info(xrefs=True)
    if not infos:
        return False, infos
    if page.rotation != 0:
        return False, infos
    rects: list[tuple[float, float, float, float, float]] = []
    for info in infos:
        xref = info.get("xref") or 0
        if xref <= 0 or xref in skipped_xrefs or xref not in decoded_xrefs:
            return False, infos
        a, b, c, d, _e, _f = info.get("transform", (1, 0, 0, 1, 0, 0))
        if abs(b) > 1e-4 or abs(c) > 1e-4 or a <= 0 or d <= 0:
            return False, infos
        bx0, by0, bx1, by1 = info["bbox"]
        area = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
        rects.append((float(bx0), float(by0), float(bx1), float(by1), area))
    for i in range(len(rects)):
        ax0, ay0, ax1, ay1, a_area = rects[i]
        for j in range(i + 1, len(rects)):
            bx0, by0, bx1, by1, b_area = rects[j]
            ix = min(ax1, bx1) - max(ax0, bx0)
            iy = min(ay1, by1) - max(ay0, by0)
            if ix > 0 and iy > 0:
                min_area = min(a_area, b_area)
                if min_area > 0 and ix * iy > 0.05 * min_area:
                    return False, infos
    return True, infos


def pixel_boxes_to_placement_rects(
    info: dict, img_size: tuple[int, int], boxes
) -> list[tuple[float, float, float, float]]:
    """Map embedded image pixel boxes (left, top, width, height) to redaction-space rects."""
    area = pymupdf.Rect(info["bbox"])
    img_w, img_h = img_size
    sx = area.width / max(1, img_w)
    sy = area.height / max(1, img_h)
    return [
        (
            float(area.x0 + left * sx),
            float(area.y0 + top * sy),
            float(area.x0 + (left + bw) * sx),
            float(area.y0 + (top + bh) * sy),
        )
        for left, top, bw, bh in boxes
    ]


def detect_qr_in_clips(page, clusters: list[pymupdf.Rect], dpi: float) -> list[tuple[float, float, float, float]]:
    """Render tight vector-QR cluster clips at ``dpi`` and return redaction-space QR rects."""
    from PIL import Image as _Image

    from doc_redactor.detectors import detect_qr_boxes
    from doc_redactor.geometry import preview_matrix

    rects: list[tuple[float, float, float, float]] = []
    scale = float(dpi) / 72.0
    mat = preview_matrix(dpi)
    derot = page.derotation_matrix
    rot = page.rotation_matrix
    page_rect = page.rect
    for cluster in clusters:
        visual_clip = (cluster * rot) & page_rect
        if visual_clip.is_empty or visual_clip.width <= 0 or visual_clip.height <= 0:
            continue
        pix = page.get_pixmap(matrix=mat, clip=visual_clip, alpha=False)
        if pix.width < 8 or pix.height < 8:
            continue
        clip_img = _Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        for left, top, bw, bh in detect_qr_boxes(clip_img):
            visual = pymupdf.Rect(
                visual_clip.x0 + left / scale,
                visual_clip.y0 + top / scale,
                visual_clip.x0 + (left + bw) / scale,
                visual_clip.y0 + (top + bh) / scale,
            )
            unrot = visual * derot
            rects.append((float(unrot.x0), float(unrot.y0), float(unrot.x1), float(unrot.y1)))
    return rects


def _redact_page_visuals(
    document, engine: RedactionEngine, image_cache: dict | None = None
) -> dict[str, int]:
    """Paint QR / ID-photo / page-OCR ID boxes using 3-case page classification."""
    from PIL import Image as _Image

    from doc_redactor.detectors import PHOTO_NAME, QR_NAME, detect_visual_boxes
    from doc_redactor.geometry import DETECT_DPI, pixmap_box_to_pdf_rect, render_page_pixmap
    from doc_redactor.idcard import ID18_NAME
    from doc_redactor.image_redactor import page_pixmap_id_entities, visual_entities

    detectors = getattr(engine, "detectors", set()) or set()
    want_qr = QR_NAME in detectors
    want_photo = PHOTO_NAME in detectors
    want_visual = want_qr or want_photo
    want_id = engine.category_enabled(ID18_NAME)
    if not want_visual and not want_id:
        return {}
    by_xref = (image_cache or {}).get("by_xref") or {}
    by_key = (image_cache or {}).get("by_key") or {}
    skipped_xrefs = (image_cache or {}).get("skipped_xrefs") or {}
    qr_checked_keys = (image_cache or {}).get("qr_checked_keys") or set()
    decoded_xrefs = set(by_xref)
    visual_cache: dict[tuple, list[tuple[str, tuple[int, int, int, int]]]] = {}
    counts: dict[str, int] = {}
    for page in document:
        images = page.get_images(full=True) or []
        infos = page.get_image_info(xrefs=True)
        # Case 1: zero images on page — skip full-page render, PHOTO, and ID OCR.
        if not images and not infos:
            if want_qr:
                has_vec, clusters = has_qr_like_drawings(page)
                if has_vec:
                    qr_rects = detect_qr_in_clips(page, clusters, DETECT_DPI)
                    if qr_rects:
                        for rect in qr_rects:
                            page.add_redact_annot(pymupdf.Rect(rect), fill=pdf_fill(), cross_out=False)
                        counts[QR_NAME] = counts.get(QR_NAME, 0) + len(qr_rects)
                        page.apply_redactions()
            continue
        # Case 2: all placements are decoded, upright, non-overlapping embedded xrefs.
        self_contained = False
        if image_cache is not None and infos:
            self_contained, infos = page_image_placements_self_contained(page, decoded_xrefs, skipped_xrefs)
        if self_contained:
            page_rects: list[tuple[str, tuple[float, float, float, float]]] = []
            if want_visual:
                for info in infos:
                    xref = info["xref"]
                    key, img_size = by_xref[xref]
                    if min(img_size) < 32:
                        continue
                    find_qr = want_qr and key not in qr_checked_keys
                    find_photo = want_photo
                    if not find_qr and not find_photo:
                        continue
                    cache_key = (key, find_qr, find_photo)
                    if cache_key not in visual_cache:
                        img = by_key[key]
                        found = detect_visual_boxes(img, find_qr=find_qr, find_photo=find_photo)
                        visual_cache[cache_key] = [(item.category, item.box) for item in found]
                    for category, box in visual_cache[cache_key]:
                        for rect in pixel_boxes_to_placement_rects(info, img_size, [box]):
                            page_rects.append((category, rect))
                if want_qr:
                    exclude = [pymupdf.Rect(info["bbox"]) for info in infos]
                    has_vec, clusters = has_qr_like_drawings(page, exclude_rects=exclude)
                    if has_vec:
                        for rect in detect_qr_in_clips(page, clusters, DETECT_DPI):
                            page_rects.append((QR_NAME, rect))
            if page_rects:
                for category, rect in page_rects:
                    page.add_redact_annot(pymupdf.Rect(rect), fill=pdf_fill(), cross_out=False)
                    counts[category] = counts.get(category, 0) + 1
                page.apply_redactions()
            continue
        # Case 3: complex / composited / inline / tiled / skewed / rotated / skipped-image page.
        needs_id_ocr = want_id and bool(infos)
        if not want_visual and not needs_id_ocr:
            continue
        pix = render_page_pixmap(page, DETECT_DPI)
        image = _Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        entities = visual_entities(image, engine, page=page.number + 1) if want_visual else []
        if needs_id_ocr:
            # Page render OCR catches ID numbers that embedded-xref OCR missed
            # (color space / scale). Skip boxes already painted from image replacement.
            entities = list(entities) + page_pixmap_id_entities(image, engine, skip_black=0.85)
        if not entities:
            continue
        for entity in entities:
            for box in entity["boxes"]:
                rect = pixmap_box_to_pdf_rect(page, box, DETECT_DPI)
                page.add_redact_annot(pymupdf.Rect(rect), fill=pdf_fill(), cross_out=False)
            counts[entity["category"]] = counts.get(entity["category"], 0) + 1
        page.apply_redactions()
    return counts


def _redact_images(document, engine: RedactionEngine, _cache: dict | None = None) -> RedactionCounts:
    from doc_redactor.detectors import QR_NAME

    counts: dict[str, int] = {}
    seen: set[int] = set()
    skipped: list[dict] = []
    skipped_xrefs: dict[int, int] = {}
    skipped_keys: dict[tuple, int] = {}
    ocr_cache: dict[tuple, list[dict]] = {}
    by_xref: dict[int, tuple[tuple, tuple[int, int]]] = {}
    by_key: dict[tuple, Image.Image] = {}
    qr_checked_keys: set[tuple] = set()
    want_qr = QR_NAME in (getattr(engine, "detectors", set()) or set())
    image_index = 0
    for page in document:
        images = page.get_images(full=True) or []
        masks = {item[1] for item in images if len(item) > 1 and item[1]}
        for item in images:
            xref = item[0]
            if xref in skipped_xrefs:
                location = skipped_pdf_image(page.number + 1, skipped_xrefs[xref], f"pdfimg:{xref}")
                if location not in skipped:
                    skipped.append(location)
            if not xref or xref in seen or xref in masks:
                continue
            seen.add(xref)
            image_index += 1
            smask = item[1] if len(item) > 1 else 0
            image = pdf_xref_image(document, xref, smask)
            key = image_content_key(image)
            by_xref[xref] = (key, image.size)
            if key not in by_key:
                by_key[key] = image
            if key in skipped_keys:
                skipped_xrefs[xref] = skipped_keys[key]
                location = skipped_pdf_image(page.number + 1, skipped_keys[key], f"pdfimg:{xref}")
                if location not in skipped:
                    skipped.append(location)
                continue
            if key in ocr_cache:
                entities = ocr_cache[key]
            else:
                try:
                    entities = checked_pdf_image_entities(
                        image, engine, page.number + 1, image_index, analyze=_analyze_pdf_image
                    )
                except PdfImageOcrFailed:
                    skipped.append(skipped_pdf_image(page.number + 1, image_index, f"pdfimg:{xref}"))
                    skipped_xrefs[xref] = image_index
                    skipped_keys[key] = image_index
                    continue
                ocr_cache[key] = entities
                if want_qr and min(image.size) <= 800:
                    qr_checked_keys.add(key)
            if not entities:
                continue
            # Painting/replacement errors still block the file.
            redacted = paint_image_boxes(image, [box for entity in entities for box in entity["boxes"]])
            replace_xref_image(page, xref, redacted, smask)
            for entity in entities:
                category = entity["category"]
                counts[category] = counts.get(category, 0) + 1
    inline_ocr_cache: dict[tuple, list[dict]] = {}
    inline_failed_keys: set[tuple] = set()
    for page in document:
        jobs = []
        for inline_index, (info, image) in enumerate(inline_images(page)):
            image_index += 1
            key = image_content_key(image)
            if key in inline_failed_keys:
                skipped.append(skipped_pdf_image(
                    page.number + 1, image_index, f"pdfinline:{page.number}:{inline_index}"
                ))
                continue
            if key in inline_ocr_cache:
                entities = inline_ocr_cache[key]
            else:
                try:
                    entities = checked_pdf_image_entities(
                        image, engine, page.number + 1, image_index, analyze=_analyze_pdf_image
                    )
                except PdfImageOcrFailed:
                    skipped.append(skipped_pdf_image(
                        page.number + 1, image_index, f"pdfinline:{page.number}:{inline_index}"
                    ))
                    inline_failed_keys.add(key)
                    continue
                inline_ocr_cache[key] = entities
            if not entities:
                continue
            boxes = [box for entity in entities for box in entity["boxes"]]
            jobs.append((info, image.size, boxes))
            for entity in entities:
                counts[entity["category"]] = counts.get(entity["category"], 0) + 1
        paint_inline_images(page, jobs, protected_rects=skipped_image_rects(page, skipped))
    if _cache is not None:
        _cache["by_xref"] = by_xref
        _cache["by_key"] = by_key
        _cache["skipped_xrefs"] = skipped_xrefs
        _cache["skipped_keys"] = skipped_keys
        _cache["qr_checked_keys"] = qr_checked_keys
    return RedactionCounts(counts, skipped_images=skipped)


def pdf_xref_image(document, xref: int, smask: int = 0) -> Image.Image:
    """The picture as it shows on the page: a soft mask is applied, not dropped.

    Glyphs drawn only in the mask (black text on a transparent ground) are
    invisible in the colour data alone. The mask becomes alpha, and OCR and
    painting composite it onto white. A picture that cannot be decoded
    raises WriteBlocked instead of going out unchecked.
    """
    try:
        pixmap = pymupdf.Pixmap(document, xref)
        if pixmap.colorspace is not None and pixmap.n - pixmap.alpha not in (1, 3):
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
        if pixmap.alpha:
            pixmap = pymupdf.Pixmap(pixmap, 0)
        if smask:
            mask = pymupdf.Pixmap(document, smask)
            if mask.alpha:
                mask = pymupdf.Pixmap(mask, 0)
            if mask.n != 1:
                mask = pymupdf.Pixmap(pymupdf.csGRAY, mask)
            if pixmap.n == 1:
                pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
            # The PDF scales both onto the same box, so a mask need not match
            # the colour data (a 2×2 indexed fill under a wide text mask is
            # common, and so is a small mask over a detailed picture). Work at
            # the larger width and height: only ever stretch, never shrink, so
            # neither the glyphs in the mask nor those in the colour data lose
            # resolution before OCR.
            width = max(pixmap.width, mask.width)
            height = max(pixmap.height, mask.height)
            if (pixmap.width, pixmap.height) != (width, height):
                pixmap = pymupdf.Pixmap(pixmap, width, height, None)
            if (mask.width, mask.height) != (width, height):
                mask = pymupdf.Pixmap(mask, width, height, None)
            if not any(mask.samples):
                # Fully transparent: nothing shows on the page, but the colour
                # data can still be pulled out of the file. Check (and paint)
                # the colour data itself.
                mask = None
            else:
                pixmap = pymupdf.Pixmap(pixmap, mask)
        data = pixmap.tobytes("png")
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise WriteBlocked(MSG_BAD_IMAGE.format(n=1)) from exc
    return image


def _inline_key(info: dict) -> tuple:
    return (tuple(pymupdf.Rect(info["bbox"])), info.get("_stack", 0))


def inline_images(page) -> list[tuple[dict, Image.Image]]:
    """Inline images (BI … ID … EI) on the page, with their decoded pixels.

    ``get_images`` does not list them. ``get_text("dict")`` gives the pixels
    of every image block; the ones whose box matches an inline entry of
    ``get_image_info`` are inline.
    """
    infos = [info for info in page.get_image_info(xrefs=True) if not info.get("xref")]
    if not infos:
        return []
    blocks = [b for b in page.get_text("dict")["blocks"] if b.get("type") == 1]
    # Several inline images can sit in the same box (one stacked on another).
    # Pair them in drawing order and use each block once, so every one is read.
    found = []
    used: set[int] = set()
    for info in infos:
        box = pymupdf.Rect(info["bbox"])
        index = next(
            (i for i, b in enumerate(blocks) if i not in used and pymupdf.Rect(b["bbox"]) == box and b.get("image")),
            None,
        )
        match = None if index is None else blocks[index]
        if index is not None:
            used.add(index)
        try:
            if match is None:
                raise ValueError("no pixels")
            image = Image.open(io.BytesIO(match["image"]))
            image.load()
        except Exception as exc:
            blocked = WriteBlocked(MSG_BAD_IMAGE.format(n=1))
            blocked.inline_position = len(found)  # inline images before it on this page
            raise blocked from exc
        info["_stack"] = sum(1 for prev, _img in found if pymupdf.Rect(prev["bbox"]) == box)
        found.append((info, image))
    return found


def inline_boxes_to_rects(info: dict, size: tuple[int, int], boxes) -> list[tuple[float, float, float, float]]:
    """Map pixel boxes of an upright inline image onto the page.

    A rotated, skewed or mirrored image cannot be mapped box by box; that
    raises WriteBlocked.
    """
    a, b, c, d, _e, _f = info.get("transform", (1, 0, 0, 1, 0, 0))
    if abs(b) > 1e-6 or abs(c) > 1e-6 or a <= 0 or d <= 0:
        raise WriteBlocked(MSG_INLINE_FAILED.format(n=1))
    area = pymupdf.Rect(info["bbox"])
    width, height = size
    sx = area.width / max(1, width)
    sy = area.height / max(1, height)
    pad = 2
    rects = []
    for left, top, w, h in boxes:
        rects.append(
            (
                area.x0 + (left - pad) * sx,
                area.y0 + (top - pad) * sy,
                area.x0 + (left + w + pad) * sx,
                area.y0 + (top + h + pad) * sy,
            )
        )
    return rects


def skipped_image_rects(page, skipped_images) -> list:
    """Locate skipped pictures that an inline pixel edit must not touch."""
    units = {item["unit"] for item in skipped_images if item["page"] == page.number + 1}
    if not units:
        return []
    protected = []
    inline_index = 0
    for info in page.get_image_info(xrefs=True):
        xref = info.get("xref", 0)
        unit = f"pdfimg:{xref}" if xref else f"pdfinline:{page.number}:{inline_index}"
        if not xref:
            inline_index += 1
        if unit in units:
            protected.append(pymupdf.Rect(info["bbox"]))
    return protected


def paint_inline_images(page, jobs, *, protected_rects=()) -> None:
    """Burn boxes into inline images and check the pixels really changed.

    ``jobs`` is (image info, pixel size, pixel boxes). MuPDF blanks the
    image samples under each redaction box (PDF_REDACT_IMAGE_PIXELS) and the
    box is filled with an opaque color. Text and vector art are left alone. Afterwards the
    inline images are decoded again: a box whose pixels are not uniform
    means the burn failed, and the file is not written.
    """
    if not jobs:
        return
    placed = []
    for info, size, boxes in jobs:
        rects = inline_boxes_to_rects(info, size, boxes)
        for rect in rects:
            if any(pymupdf.Rect(rect).intersects(area) for area in protected_rects):
                # MuPDF would also burn an overlapping skipped picture.
                raise WriteBlocked(MSG_INLINE_FAILED.format(n=1))
            page.add_redact_annot(pymupdf.Rect(rect), fill=pdf_fill(), cross_out=False)
        placed.append((_inline_key(info), size, boxes))
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_NONE,
    )
    after = {_inline_key(info): image for info, image in inline_images(page)}
    failed = 0
    for area, size, boxes in placed:
        image = after.get(tuple(area))
        if image is None:
            continue
        gray = image.convert("L")
        if gray.size != size:
            failed += 1
            continue
        for left, top, w, h in boxes:
            low, high = gray.crop((left, top, left + w, top + h)).getextrema()
            if high - low > 8:
                failed += 1
                break
    if failed:
        raise WriteBlocked(MSG_INLINE_FAILED.format(n=failed))


def pdf_image_block_reason(document) -> str | None:
    """Images need OCR; without Tesseract the file is not written."""
    if tesseract_cmd.find_tesseract() is not None:
        return None
    count = 0
    for page in document:
        count += sum(1 for info in page.get_image_info(xrefs=True))
    if count:
        return MSG_NO_OCR.format(n=count)
    return None


def _png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def soft_mask_fully_transparent(document, smask: int) -> bool:
    """True when the soft mask paints nothing (every sample is zero)."""
    if not smask:
        return False
    mask = pymupdf.Pixmap(document, smask)
    if mask.alpha:
        mask = pymupdf.Pixmap(mask, 0)
    if mask.n != 1:
        mask = pymupdf.Pixmap(pymupdf.csGRAY, mask)
    return not any(mask.samples)


def replace_xref_image(page, xref: int, image: Image.Image, smask: int = 0) -> None:
    """Write redacted colour pixels back, keeping a fully transparent soft mask.

    ``Page.replace_image`` installs a new XObject and drops ``/SMask``. For a
    fully transparent mask that is wrong: the painted colour data becomes an
    opaque white/black slab and covers body text that used to show through
    (#46). Keep the original all-zero mask and only replace the colour stream.
    """
    document = page.parent
    keep = soft_mask_fully_transparent(document, smask)
    page.replace_image(xref, stream=_png_bytes(image))
    if keep:
        document.xref_set_key(xref, "SMask", f"{smask} 0 R")
