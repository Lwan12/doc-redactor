"""Scan files for hits, then write only the hits still checked. No tkinter."""

from __future__ import annotations

import errno
import inspect
import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Callable, Literal

import pymupdf
from PIL import Image
from docx import Document

from doc_redactor.docx_redactor import (
    apply_hits_to_paragraph,
    count_docx_comments,
    docx_media_block_reason,
    finish_document,
    iter_document_paragraphs,
    scrub_docx_hidden,
)
from doc_redactor import header_footer as hf
from doc_redactor.engine import Hit, RedactionEngine, counts_from_categories, merge_counts, redaction_label
from doc_redactor.leak_check import MSG_NO_HITS, LeakedText, gate_output
from doc_redactor.output_names import (
    NO_MATCH, REVIEW, SENSITIVE, classified_prefix, destination_for, report_for, sanitize_output_prefix,
)
from doc_redactor.export_style import pdf_fill
from doc_redactor.image_redactor import (
    WriteBlocked,
    _format_for_suffix,
    analyze_image_entities,
    is_embedded_raster_suffix,
    paint_image_boxes,
    PdfImageOcrFailed,
    checked_pdf_image_entities,
    skipped_pdf_image,
    write_partial_warning,
)
from doc_redactor.pdf_redactor import (
    MSG_UNLOCATED,
    RedactionCounts,
    UnlocatedText,
    append_legend,
    clear_pdf_hidden,
    detect_qr_in_clips,
    find_page_hits,
    has_qr_like_drawings,
    image_content_key,
    inline_boxes_to_rects,
    inline_images,
    locate_text_hits,
    legend_lines,
    page_image_placements_self_contained,
    page_textpage,
    paint_inline_images,
    pixel_boxes_to_placement_rects,
    replace_xref_image,
    skipped_image_rects,
    pdf_image_block_reason,
    pdf_xref_image,
    prepare_pdf,
    redact_text_placeholders,
)
from doc_redactor.image_redactor import (
    MSG_BAD_IMAGE,
    MSG_BAD_IMAGE_AT,
    MSG_INLINE_FAILED,
    blocked_message,
)
from doc_redactor.tesseract_cmd import require_tesseract
from doc_redactor.verify_output import check_written, count_leftovers

FILE_HIT_WARN = 500
KIND_WORD = "word"
KIND_PDF = "pdf"
KIND_IMAGE = "image"
KIND_SHEET = "sheet"

KIND_BY_SUFFIX = {
    ".docx": KIND_WORD,
    ".pdf": KIND_PDF,
    ".png": KIND_IMAGE,
    ".jpg": KIND_IMAGE,
    ".jpeg": KIND_IMAGE,
    ".xlsx": KIND_SHEET,
    ".xls": KIND_SHEET,
    ".csv": KIND_SHEET,
}
SUPPORTED = frozenset(KIND_BY_SUFFIX)

MSG_ENCRYPTED_PDF = (
    "这个 PDF 设了打开密码，工具打不开它。请先在 PDF 阅读器里另存一份没有密码的，再拖进来。"
)
MSG_UNSUPPORTED = "不支持这个文件类型。请用 Word（.docx）、PDF、图片（.png .jpg .jpeg）或表格（.xlsx .xls .csv）。"
MSG_MISSING = "找不到这个文件。"
MSG_OPEN_FAIL = "打不开这个文件。请确认文件没有损坏，再试一次。"
MSG_ALREADY_WRITTEN = "这个文件之前已写出，已跳过"


MSG_FILENAME_TOO_LONG = "文件名太长，没法写出。请缩短输出前缀后再试。"


def is_filename_too_long(exc: BaseException) -> bool:
    err = getattr(exc, "errno", None)
    return err in {errno.ENAMETOOLONG, getattr(errno, "ENAMETOOLONG", 36)}


def write_os_error_message(exc: OSError) -> str:
    """Safe message for a failed write. Filename-too-long is not a folder problem."""
    if is_filename_too_long(exc):
        return MSG_FILENAME_TOO_LONG
    return output_dir_unwritable(exc)


def output_dir_unwritable(exc: OSError) -> str:
    """Friendly write-folder reason. No exception text, path, or source text."""
    err = getattr(exc, "errno", None)
    if is_filename_too_long(exc):
        return MSG_FILENAME_TOO_LONG
    if isinstance(exc, PermissionError) or err in {errno.EACCES, errno.EPERM}:
        why = "没有权限"
    elif err in {errno.ENOSPC, errno.EDQUOT}:
        why = "磁盘已满"
    elif err == errno.EROFS:
        why = "只读"
    else:
        why = "无法创建"
    return f"输出文件夹不能写入：{why}"


def mkdir_output(path: Path) -> None:
    """Create an output directory. OSError becomes ValueError with a safe message."""
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(output_dir_unwritable(exc)) from exc


def blocked_write_results(scans: list[FileScan], message: str) -> list[WriteResult]:
    """Nothing was written. Writable files carry the folder reason; others stay skipped."""
    results: list[WriteResult] = []
    for scan in scans:
        if scan.status == "fail" or not scan.can_export(classify=True):
            results.append(
                WriteResult(
                    path=scan.path,
                    dest=None,
                    report=None,
                    counts={},
                    skipped=True,
                    error=scan.error if scan.status == "fail" else None,
                )
            )
        else:
            results.append(
                WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, error=message)
            )
    return results


def too_many_file_hits(count: int) -> bool:
    return count > FILE_HIT_WARN


@dataclass
class LocatedHit:
    hit_id: int
    category: str
    text: str
    location: str
    enabled: bool = True
    unit: str = ""
    start: int = 0
    end: int = 0
    boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    rects: list[tuple[float, float, float, float]] = field(default_factory=list)
    page: int = 0
    # OCR hit that only matched with one misread character (shown as 近似).
    approx: bool = False
    # Set when the hit lies in a header/footer block that 「去掉页眉页脚」 finds.
    hf_role: str = ""
    # Which way that block was found (tag / sign / repeat / word).
    hf_source: str = ""
    place: SheetPlace | None = None


@dataclass(frozen=True)
class CellPlace:
    sheet: int
    column: int
    row: int
    hidden_row: bool = False
    hidden_col: bool = False


@dataclass(frozen=True)
class CommentPlace:
    sheet: int
    column: int
    row: int
    part: Literal["text", "author"]


@dataclass(frozen=True)
class HeaderFooterPlace:
    sheet: int
    slot: str
    literal: int = 0


@dataclass(frozen=True)
class SheetNamePlace:
    sheet: int


SheetPlace = CellPlace | CommentPlace | HeaderFooterPlace | SheetNamePlace


@dataclass(frozen=True)
class SheetCellView:
    column: int
    row: int
    text: str
    formula: bool
    hidden_row: bool
    hidden_col: bool
    hit_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class SheetView:
    title: str
    index: int
    cells: tuple[SheetCellView, ...] = ()


@dataclass
class FileScan:
    path: Path
    kind: str
    status: str = "ok"  # ok, fail, nohit, cancelled, pending, running
    error: str | None = None
    hits: list[LocatedHit] = field(default_factory=list)
    paragraphs: list[str] = field(default_factory=list)
    pages: list[list[str]] = field(default_factory=list)
    image: Image.Image | None = None
    too_many: bool = False
    size_label: str = ""
    # Hits found in text whose rectangles could not be placed. The text itself
    # is not stored. A positive count blocks the write of this file.
    unlocated_count: int = 0
    # Why this file must not be written (an image that cannot be checked).
    # Counts only, never source text. Set at scan time; blocks the write.
    blocked_reason: str | None = None
    # Decoded PDF pictures whose OCR failed, retained unchanged in a partial export.
    skipped_images: list[dict] = field(default_factory=list)
    # Word comments found in the file. The write deletes them all.
    comment_count: int = 0
    # 「去掉页眉页脚」. Empty route: the option was off at scan time (or image).
    hf_route: str = ""
    hf_plan: object = field(default=None, repr=False)
    hf_keep: bool = False
    # Per file, not remembered: the user confirmed the blocks found by
    # repetition. The default lives in header_footer.REPEAT_CONFIRMED_BY_DEFAULT.
    hf_confirmed: bool = hf.REPEAT_CONFIRMED_BY_DEFAULT
    hf_watermark: bool = False
    hf_watermark_text: str = field(default="", repr=False)
    # Word: paragraph unit -> role. PDF: (page, line) -> role, and
    # (page, line) -> source. Preview only.
    hf_units: dict = field(default_factory=dict, repr=False)
    hf_lines: dict = field(default_factory=dict, repr=False)
    hf_line_sources: dict = field(default_factory=dict, repr=False)
    sheets: tuple[SheetView, ...] = ()
    # PDF pages that should default to the page-canvas preview (scan-like or visual hits).
    visual_pages: tuple[int, ...] = ()

    # Capture the completed scan before the reviewer edits any hits.
    screened_sensitive: bool | None = None
    # Set from the completed write result, never from the preview plan.
    hf_warning: hf.HeaderFooterWarning | None = None

    def hf_has(self, source: str) -> bool:
        return hf.has_source(self.hf_plan, source)

    @property
    def hf_has_sign(self) -> bool:
        return self.hf_has(hf.SOURCE_SIGN)

    @property
    def hf_has_repeat(self) -> bool:
        return self.hf_has(hf.SOURCE_REPEAT)

    @property
    def hf_found(self) -> bool:
        """Something to remove was found (a signing line alone counts)."""
        return self.hf_route in (hf.ROUTE_TAG, hf.ROUTE_REPEAT, hf.ROUTE_WORD) or self.hf_has_sign

    def hf_source_active(self, source: str) -> bool:
        """Blocks of this source are deleted on write."""
        if not self.hf_found or self.hf_keep or self.status == "fail":
            return False
        if source == hf.SOURCE_REPEAT:
            return bool(self.hf_confirmed)
        return True

    @property
    def hf_active(self) -> bool:
        """Something of this file's headers/footers is deleted on write."""
        if self.hf_plan is None:
            return False
        return any(self.hf_source_active(c.source) for c in self.hf_plan.candidates)

    @property
    def hf_pending(self) -> bool:
        """Blocks found by repetition, not confirmed: kept in the output."""
        return self.hf_has_repeat and not self.hf_keep and self.status != "fail" and not self.hf_confirmed

    def hf_write_plan(self):
        return hf.plan_for_write(self.hf_plan, self.hf_source_active(hf.SOURCE_REPEAT))

    @property
    def hf_delete_pages(self) -> int:
        """PDF pages where something is deleted. Word has no fixed pages: 0."""
        if self.kind != KIND_PDF or self.hf_plan is None:
            return 0
        sources = [s for s in (hf.SOURCE_TAG, hf.SOURCE_SIGN, hf.SOURCE_REPEAT) if self.hf_source_active(s)]
        return len(hf.pages_of(self.hf_plan, sources))

    @property
    def hf_pending_pages(self) -> int:
        """Pages with blocks waiting for confirmation. A page can be in both
        this count and ``hf_delete_pages``; the two are never added up."""
        if not self.hf_pending:
            return 0
        return len(hf.pages_of(self.hf_plan, (hf.SOURCE_REPEAT,)))

    @property
    def hf_sign_pages(self) -> int:
        if self.hf_plan is None or not self.hf_source_active(hf.SOURCE_SIGN):
            return 0
        return len(hf.pages_of(self.hf_plan, (hf.SOURCE_SIGN,)))

    def hf_hidden(self, hit: LocatedHit) -> bool:
        return bool(hit.hf_role) and self.hf_source_active(hit.hf_source or hf.SOURCE_TAG)

    @property
    def visible_hits(self) -> list[LocatedHit]:
        """Hits shown and counted. Those inside a block to be deleted are not."""
        return [hit for hit in self.hits if not self.hf_hidden(hit)]

    @property
    def enabled_hits(self) -> list[LocatedHit]:
        return [hit for hit in self.visible_hits if hit.enabled]

    def can_export(self, *, classify: bool) -> bool:
        if self.status not in ("ok", "nohit") or self.blocked_reason or self.unlocated_count:
            return False
        return self.will_write() or (
            classify and self.screened_sensitive is False and not self.hits and not self.skipped_images
        )

    def result_label(self) -> str:
        if self.hf_warning or self.skipped_images or any(not hit.enabled for hit in self.visible_hits):
            return REVIEW
        return SENSITIVE if self.screened_sensitive or self.hits else NO_MATCH

    def will_write(self) -> bool:
        return bool(self.enabled_hits) or self.hf_active

    def enabled_count(self) -> int:
        return len(self.enabled_hits)

    def category_counts(self, *, enabled_only: bool = True) -> dict[str, int]:
        chosen = self.enabled_hits if enabled_only else self.hits
        return counts_from_categories([hit.category for hit in chosen])


@dataclass
class WriteResult:
    path: Path
    dest: Path | None
    report: Path | None
    counts: dict[str, int]
    skipped: bool = False
    error: str | None = None
    note: str | None = None
    short_count: int = 0
    blank_count: int = 0
    hf_removed: bool = False
    skipped_images: list[dict] = field(default_factory=list)
    hf_warning: hf.HeaderFooterWarning | None = None


def set_file_hf_confirmed(scan: FileScan, value: bool, *, written: bool = False) -> bool:
    """Confirm (or undo) one file's header/footer blocks found by repetition.

    Per file only; there is no "confirm all". Returns True when the flag
    changed. Ignored after writing, for failed files, files kept by the user,
    and files with nothing found by repetition.
    """
    if written or scan.status == "fail" or scan.hf_keep or not scan.hf_has_repeat:
        return False
    value = bool(value)
    if scan.hf_confirmed == value:
        return False
    scan.hf_confirmed = value
    return True


class IdGen:
    def __init__(self, start: int = 1) -> None:
        self._n = start - 1

    def next(self) -> int:
        self._n += 1
        return self._n


def file_kind(path: Path) -> str | None:
    return KIND_BY_SUFFIX.get(path.suffix.lower())


def dialog_filetypes() -> list[tuple[str, str]]:
    patterns = " ".join(f"*{suffix}" for suffix in KIND_BY_SUFFIX)
    return [("支持的文件", patterns), ("所有文件", "*.*")]


def size_label(path: Path) -> str:
    try:
        n = path.stat().st_size
    except OSError:
        return ""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        kb = n / 1024
        return f"{kb:.0f} KB" if kb >= 10 else f"{kb:.1f} KB"
    mb = n / (1024 * 1024)
    return f"{mb:.1f} MB"


def _cancelled(cancel: Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _mark_cancelled(scan: FileScan) -> FileScan:
    scan.status = "cancelled"
    scan.error = None
    scan.hits.clear()
    scan.skipped_images.clear()
    return scan


def scan_path(
    path: Path,
    engine: RedactionEngine,
    ids: IdGen | None = None,
    *,
    remove_hf: bool = False,
    cancel: Event | None = None,
    detail=None,
) -> FileScan:
    ids = ids or IdGen()
    target = Path(path)
    kind = file_kind(target)
    base = FileScan(path=target, kind=kind or "", size_label=size_label(target) if target.exists() else "")
    if _cancelled(cancel):
        return _mark_cancelled(base)
    if not target.is_file():
        base.status = "fail"
        base.error = MSG_MISSING
        return base
    if kind is None:
        base.status = "fail"
        base.error = MSG_UNSUPPORTED
        return base
    try:
        if kind == KIND_WORD:
            return _scan_docx(target, engine, ids, base, remove_hf, cancel=cancel, detail=detail)
        if kind == KIND_PDF:
            return _scan_pdf(target, engine, ids, base, remove_hf, cancel=cancel, detail=detail)
        if kind == KIND_SHEET:
            from doc_redactor.sheet import SheetRefused, fill_scan

            try:
                return fill_scan(target, engine, ids, base)
            except SheetRefused as exc:
                base.hits.clear()
                base.sheets = ()
                base.status = "fail"
                base.error = exc.sentence
                return base
        return _scan_image_file(target, engine, ids, base)
    except ValueError as exc:
        message = str(exc)
        if kind == KIND_PDF and ("加密" in message or "password" in message.lower()):
            base.error = MSG_ENCRYPTED_PDF
        else:
            base.error = message
        base.status = "fail"
        return base
    except Exception:
        base.status = "fail"
        base.error = MSG_OPEN_FAIL
        return base


def scan_paths(
    paths: list[Path],
    engine: RedactionEngine,
    *,
    cancel: Event | None = None,
    progress=None,
    remove_hf: bool = False,
    detail=None,
) -> list[FileScan]:
    ids = IdGen()
    targets = [Path(path) for path in paths]
    if len(targets) <= 1 or _cancelled(cancel):
        results: list[FileScan] = []
        for index, target in enumerate(targets):
            if cancel is not None and cancel.is_set():
                leftover = FileScan(
                    path=target,
                    kind=file_kind(target) or "",
                    status="cancelled",
                    size_label=size_label(target) if target.exists() else "",
                )
                results.append(leftover)
                continue
            if progress is not None:
                progress(index, target, "running")
            file_detail = (lambda text, _i=index, _p=target: detail(_i, _p, text)) if detail is not None else None
            results.append(scan_path(target, engine, ids, remove_hf=remove_hf, cancel=cancel, detail=file_detail))
            if progress is not None:
                progress(index, target, results[-1].status)
        return results

    def _run_one(target: Path) -> tuple[FileScan, list[str]]:
        msgs: list[str] = []
        collector = msgs.append if detail is not None else None
        scanned = scan_path(target, engine, IdGen(), remove_hf=remove_hf, cancel=cancel, detail=collector)
        return scanned, msgs

    results = []
    workers = min(os.cpu_count() or 4, 4, len(targets))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_one, target) for target in targets]
        for index, (target, future) in enumerate(zip(targets, futures)):
            if _cancelled(cancel):
                for pending in futures[index:]:
                    pending.cancel()
                results.append(
                    FileScan(
                        path=target,
                        kind=file_kind(target) or "",
                        status="cancelled",
                        size_label=size_label(target) if target.exists() else "",
                    )
                )
                continue
            if progress is not None:
                progress(index, target, "running")
            scanned, msgs = future.result()
            if detail is not None:
                for msg in msgs:
                    detail(index, target, msg)
            for hit in scanned.hits:
                hit.hit_id = ids.next()
            results.append(scanned)
            if progress is not None:
                progress(index, target, scanned.status)
    return results


def sequenced_path(path: Path, reserved: set[Path] | None = None) -> Path:
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not candidate.exists() and (reserved is None or candidate not in reserved):
            return candidate
        n += 1


def _execute_write_job(
    scan: FileScan,
    dest: Path,
    standard: Path,
    file_prefix: str,
    destination: Path,
    mapping: dict[str, str],
    engine: RedactionEngine | None,
    add_watermark: bool,
    partial_dest: Path | None,
    cancel: Event | None = None,
) -> tuple[WriteResult, str]:
    if _cancelled(cancel):
        return (
            WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True),
            "cancelled",
        )
    hf_warning = None

    def use_partial_output(warning: hf.HeaderFooterWarning) -> Path:
        nonlocal dest, hf_warning
        if partial_dest is None:
            raise FileExistsError("同名的部分脱敏文件已存在，请换一个输出文件夹")
        dest = partial_dest
        hf_warning = warning
        return dest

    try:
        counts = write_scan(
            scan, dest, replacements=mapping, engine=engine, add_watermark=add_watermark,
            on_hf_left=use_partial_output,
        )
    except Exception as exc:
        # A failed write must not leave a half file that a retry would
        # mistake for "already written".
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        return (
            WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, error=str(exc)),
            "fail",
        )
    problem = check_written(
        dest,
        lambda: _leftovers_after_write(scan, dest, mapping, engine, counts),
        tagged=lambda: dest.suffix.lower() == ".pdf"
        and _leftovers_after_write(scan, dest, mapping, engine, counts, ignore_tagged=True) == 0,
    )
    if problem is not None:
        return (
            WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, error=problem[1]),
            "fail",
        )
    if engine is not None and scan.kind in (KIND_WORD, KIND_PDF):
        labels = set(mapping.values()) | {engine.label(hit.category) for hit in scan.hits}
        labels |= {redaction_label(hit.category) for hit in scan.hits}
        try:
            gate_output(
                dest,
                engine,
                kept=[hit.text for hit in scan.hits if not hit.enabled],
                labels=sorted(labels),
                source=scan.path,
            )
        except LeakedText as exc:
            return (
                WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, error=str(exc)),
                "fail",
            )
    if dest == standard and not hf_warning:
        report_path = report_for(
            scan.path, destination, partial=bool(scan.skipped_images), prefix=file_prefix
        )
    else:
        report_path = dest.with_name(f"{dest.stem}.report.json")
    try:
        write_report(report_path, counts)
        write_partial_warning(dest, scan.skipped_images, hf_warning=hf_warning)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)
        return (
            WriteResult(
                path=scan.path,
                dest=None,
                report=None,
                counts={},
                skipped=True,
                error=write_os_error_message(exc),
            ),
            "fail",
        )
    return (
        WriteResult(
            path=scan.path,
            dest=dest,
            report=report_path,
            counts=counts,
            short_count=int(getattr(counts, "short_count", 0) or 0),
            blank_count=int(getattr(counts, "blank_count", 0) or 0),
            hf_removed=scan.hf_active and not hf_warning,
            hf_warning=hf_warning,
            skipped_images=list(scan.skipped_images),
        ),
        "done",
    )


def write_scans(
    scans: list[FileScan],
    outdir: Path | str,
    *,
    replacements: dict[str, str] | None = None,
    overwrite: bool = False,
    sequence: bool = False,
    engine: RedactionEngine | None = None,
    add_watermark: bool = False,
    prefix: str | None = None,
    classify: bool = False,
    cancel: Event | None = None,
    progress=None,
) -> list[WriteResult]:
    destination = Path(outdir)
    cleaned_prefix, _ = sanitize_output_prefix(prefix)
    try:
        mkdir_output(destination)
    except ValueError as exc:
        return blocked_write_results(scans, str(exc))
    mapping = replacements or {}

    # Plan each scan on the main thread so reserved sequenced names never collide.
    planned: list[tuple[int, FileScan, WriteResult | None, str, tuple[Path, Path, str] | None]] = []
    reserved: set[Path] = set()
    writable_dests: list[Path] = []
    for index, scan in enumerate(scans):
        if scan.status == "fail":
            result = WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, error=scan.error)
            planned.append((index, scan, result, "fail" if result.error else "done", None))
            continue
        if scan.blocked_reason:
            result = WriteResult(
                path=scan.path, dest=None, report=None, counts={}, skipped=True, error=scan.blocked_reason
            )
            planned.append((index, scan, result, "fail", None))
            continue
        if scan.unlocated_count > 0:
            result = WriteResult(
                path=scan.path,
                dest=None,
                report=None,
                counts={},
                skipped=True,
                error=MSG_UNLOCATED.format(n=scan.unlocated_count),
            )
            planned.append((index, scan, result, "fail", None))
            continue
        if not scan.can_export(classify=classify):
            note = MSG_NO_HITS if not scan.hits else None
            result = WriteResult(path=scan.path, dest=None, report=None, counts={}, skipped=True, note=note)
            planned.append((index, scan, result, "done", None))
            continue
        file_prefix = cleaned_prefix
        if classify and scan.screened_sensitive is not None:
            file_prefix = classified_prefix(scan.result_label(), cleaned_prefix)
        standard = destination_for(
            scan.path, destination, partial=bool(scan.skipped_images), prefix=file_prefix
        )
        dest = standard
        if (dest.exists() or dest in reserved) and not overwrite:
            if sequence:
                dest = sequenced_path(dest, reserved)
            else:
                report_path = report_for(
                    scan.path, destination, partial=bool(scan.skipped_images), prefix=file_prefix
                )
                result = WriteResult(
                    path=scan.path,
                    dest=dest,
                    report=report_path if report_path.is_file() else None,
                    counts={},
                    skipped=True,
                    note=MSG_ALREADY_WRITTEN,
                )
                planned.append((index, scan, result, "done", None))
                continue
        reserved.add(dest)
        writable_dests.append(dest)
        planned.append((index, scan, None, "", (dest, standard, file_prefix)))

    # Reserve possible partial names after all regular jobs, before workers
    # start. A PDF must never appear under a clean name, even temporarily.
    partial_dests: dict[int, Path] = {}
    for index, scan, _, _, job in planned:
        if job is None or scan.kind != KIND_PDF or not scan.hf_active:
            continue
        if scan.skipped_images:
            partial_dests[index] = job[0]
            continue
        review_prefix = classified_prefix(REVIEW, cleaned_prefix) if classify else cleaned_prefix
        partial = destination_for(scan.path, destination, partial=True, prefix=review_prefix)
        if partial in reserved or (partial.exists() and not overwrite):
            if not sequence:
                continue
            partial = sequenced_path(partial, reserved)
        reserved.add(partial)
        partial_dests[index] = partial

    use_parallel = len(writable_dests) >= 2 and len(set(writable_dests)) == len(writable_dests) and not _cancelled(cancel)
    written: list[WriteResult] = []
    if not use_parallel:
        for index, scan, immediate, state, job in planned:
            if _cancelled(cancel):
                break
            if immediate is not None:
                written.append(immediate)
                if progress is not None:
                    progress(index, scan.path, state)
                continue
            dest, standard, file_prefix = job
            if progress is not None:
                progress(index, scan.path, "writing")
            result, state = _execute_write_job(
                scan, dest, standard, file_prefix, destination, mapping, engine, add_watermark,
                partial_dests.get(index), cancel=cancel,
            )
            written.append(result)
            if progress is not None:
                progress(index, scan.path, state)
        return written

    workers = min(os.cpu_count() or 4, 4, len(writable_dests))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures: dict[int, object] = {}
        for index, scan, immediate, _state, job in planned:
            if immediate is not None:
                continue
            dest, standard, file_prefix = job
            futures[index] = pool.submit(
                _execute_write_job,
                scan,
                dest,
                standard,
                file_prefix,
                destination,
                mapping,
                engine,
                add_watermark,
                partial_dests.get(index),
                cancel,
            )
        for index, scan, immediate, state, _job in planned:
            if _cancelled(cancel):
                for idx, fut in futures.items():
                    if idx >= index:
                        fut.cancel()
                break
            if immediate is not None:
                written.append(immediate)
                if progress is not None:
                    progress(index, scan.path, state)
                continue
            if progress is not None:
                progress(index, scan.path, "writing")
            result, state = futures[index].result()
            written.append(result)
            if progress is not None:
                progress(index, scan.path, state)
    return written


def _leftovers_after_write(
    scan: FileScan, dest: Path, mapping: dict[str, str], engine, counts=None, ignore_tagged: bool = False
) -> int:
    if scan.kind == KIND_SHEET:
        from doc_redactor.sheet import sheet_leftover_count

        return sheet_leftover_count(
            dest,
            [hit.text for hit in scan.enabled_hits],
            [hit.text for hit in scan.hits if not hit.enabled],
        )
    if scan.kind not in (KIND_WORD, KIND_PDF):
        return 0
    labels = set(mapping.values()) | {redaction_label(hit.category) for hit in scan.hits}
    if engine is not None:
        labels |= {engine.label(hit.category) for hit in scan.hits}
    return count_leftovers(
        dest,
        engine=engine,
        # Header hits hidden by the removal plan also have to be gone,
        # including when the caller did not supply a rule engine.
        targets=[hit.text for hit in scan.hits if hit.enabled],
        kept=[hit.text for hit in scan.hits if not hit.enabled],
        labels=labels,
        short_codes=int(getattr(counts, "short_count", 0) or 0) > 0,
        known=[hit.text for hit in scan.hits],
        ignore_tagged=ignore_tagged,
    )


def write_report(path: Path, counts: dict[str, int]) -> None:
    path.write_text(
        json.dumps(counts, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_scan(
    scan: FileScan,
    dest: Path,
    *,
    replacements: dict[str, str] | None = None,
    engine: RedactionEngine | None = None,
    add_watermark: bool = False,
    on_hf_left: Callable[[hf.HeaderFooterWarning], Path] | None = None,
) -> dict[str, int]:
    if scan.unlocated_count > 0:
        raise UnlocatedText(scan.unlocated_count)
    if scan.blocked_reason:
        raise WriteBlocked(scan.blocked_reason)
    if Path(dest).resolve() == Path(scan.path).resolve():
        raise ValueError("输出路径与原文件相同，已拒绝覆盖原文件")
    mapping = replacements or {}

    def label(category: str) -> str:
        return mapping.get(category) or redaction_label(category)

    mkdir_output(dest.parent)
    if scan.kind == KIND_WORD:
        return _write_docx(scan, dest, label, engine)
    if scan.kind == KIND_PDF:
        return _write_pdf(scan, dest, label, engine, add_watermark=add_watermark, on_hf_left=on_hf_left)
    if scan.kind == KIND_IMAGE:
        return _write_image(scan, dest, add_watermark=add_watermark)
    if scan.kind == KIND_SHEET:
        from doc_redactor.sheet import write_sheet

        return write_sheet(scan, dest, label)
    raise ValueError(MSG_UNSUPPORTED)


def session_totals(scans: list[FileScan], *, enabled_only: bool = True) -> tuple[int, dict[str, int]]:
    total = 0
    counts: dict[str, int] = {}
    for scan in scans:
        if scan.status == "fail":
            continue
        hits = scan.enabled_hits if enabled_only else scan.hits
        total += len(hits)
        merge_counts(counts, counts_from_categories([hit.category for hit in hits]))
    return total, counts


def _finish(scan: FileScan) -> FileScan:
    if scan.status == "fail":
        return scan
    if not scan.hits and scan.unlocated_count <= 0 and not scan.blocked_reason and not scan.hf_found and not scan.skipped_images:
        scan.status = "nohit"
    scan.screened_sensitive = bool(scan.hits)
    scan.too_many = too_many_file_hits(len(scan.hits))
    return scan


def _scan_docx(
    path: Path,
    engine: RedactionEngine,
    ids: IdGen,
    scan: FileScan,
    remove_hf: bool = False,
    *,
    cancel: Event | None = None,
    detail=None,
) -> FileScan:
    document = Document(str(path))
    roles: dict[str, str] = {}
    if remove_hf:
        plan = hf.identify_docx(document)
        scan.hf_plan = plan
        scan.hf_route = plan.route
        scan.hf_watermark = plan.has_watermark
        scan.hf_watermark_text = plan.watermark_text
        if plan.candidates:
            roles = _docx_unit_roles(document, {c.part for c in plan.candidates})
        scan.hf_units = dict(roles)
    paragraphs: list[str] = []
    # Body and header/footer paragraphs are numbered together; every other
    # corner (footnotes, alt text, link targets...) counts on its own.
    numbers: dict[str, int] = {}
    for index, paragraph in enumerate(iter_document_paragraphs(document)):
        if _cancelled(cancel):
            return _mark_cancelled(scan)
        text = paragraph.text or ""
        paragraphs.append(text)
        # A tracked deletion comes just before its paragraph and is reported
        # under that paragraph's number.
        deleted = paragraph.is_deletion
        where = paragraph.where
        number = numbers.get(where, 0)
        unit_name = "段" if not where or where in ("脚注", "尾注", "批注") else "处"
        location = f"第 {number + 1} {unit_name}"
        if where:
            location = f"{where} {location}"
        if deleted:
            location += " · 修订删除"
        else:
            numbers[where] = number + 1
        for hit in paragraph.find_hits(engine):
            scan.hits.append(
                LocatedHit(
                    hit_id=ids.next(),
                    category=hit.category,
                    text=hit.text,
                    location=location,
                    unit=f"p:{index}",
                    start=hit.start,
                    end=hit.end,
                    hf_role=roles.get(f"p:{index}", ""),
                    hf_source=hf.SOURCE_WORD if f"p:{index}" in roles else "",
                )
            )
    scan.paragraphs = paragraphs
    scan.comment_count = count_docx_comments(document)
    scan.blocked_reason = docx_media_block_reason(path)
    if not scan.blocked_reason:
        _scan_docx_media(path, engine, ids, scan, cancel=cancel, detail=detail)
        if _cancelled(cancel):
            return _mark_cancelled(scan)
    return _finish(scan)


def _docx_unit_roles(document, parts: set[str]) -> dict[str, str]:
    """Text units of header/footer parts that will be removed.

    Same walk as ``iter_document_paragraphs``: body units first, then each
    section's own headers and footers (text boxes, content controls and
    tracked changes inside them included).
    """
    from doc_redactor.docx_redactor import _owned_headers_footers, iter_text_units

    index = sum(1 for _ in iter_text_units(document._element))
    roles: dict[str, str] = {}
    for section in document.sections:
        for part in _owned_headers_footers(section):
            role = hf.ROLE_HEADER if type(part).__name__ == "_Header" else hf.ROLE_FOOTER
            name = str(part.part.partname)
            for _unit in iter_text_units(part._element):
                if name in parts:
                    roles[f"p:{index}"] = role
                index += 1
    return roles


def _scan_docx_media(
    path: Path,
    engine: RedactionEngine,
    ids: IdGen,
    scan: FileScan,
    *,
    cancel: Event | None = None,
    detail=None,
) -> None:
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names = [info.filename for info in archive.infolist() if _is_media(info.filename)]
            payloads = {name: archive.read(name) for name in names}
    except (OSError, zipfile.BadZipFile):
        return
    if not payloads:
        return
    # docx_media_block_reason already refused files with pictures that do not
    # decode, or no Tesseract. Anything failing here still blocks the write.
    total_media = len(payloads)
    refs: list[tuple[int, str, tuple]] = []
    unique_jobs: list[tuple[tuple, Image.Image]] = []
    seen_keys: set[tuple] = set()
    for media_index, (name, payload) in enumerate(payloads.items(), start=1):
        if _cancelled(cancel):
            _mark_cancelled(scan)
            return
        if detail is not None:
            detail(f"识别第 {media_index} / {total_media} 张图片")
        try:
            with Image.open(io.BytesIO(payload)) as opened:
                opened.load()
                loaded = opened.copy()
        except Exception:
            scan.blocked_reason = MSG_BAD_IMAGE.format(n=1)
            scan.hits = [hit for hit in scan.hits if not hit.unit.startswith("media:")]
            return
        key = image_content_key(loaded)
        refs.append((media_index, name, key))
        if key not in seen_keys:
            seen_keys.add(key)
            unique_jobs.append((key, loaded))

    def _run_media(img: Image.Image):
        if _cancelled(cancel):
            return None, None
        try:
            return analyze_image_entities(img, engine), None
        except Exception as exc:
            return None, exc

    results_by_key: dict[tuple, list[dict]] = {}
    errors_by_key: dict[tuple, Exception] = {}
    if len(unique_jobs) <= 1:
        for key, img in unique_jobs:
            entities, exc = _run_media(img)
            if _cancelled(cancel):
                _mark_cancelled(scan)
                return
            if exc is not None:
                errors_by_key[key] = exc
                break
            results_by_key[key] = entities
    else:
        workers = min(os.cpu_count() or 4, 6, len(unique_jobs))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [(key, pool.submit(_run_media, img)) for key, img in unique_jobs]
            for key, fut in futs:
                entities, exc = fut.result()
                if exc is not None:
                    errors_by_key[key] = exc
                elif entities is not None:
                    results_by_key[key] = entities
    if _cancelled(cancel):
        _mark_cancelled(scan)
        return
    for _media_index, _name, key in refs:
        if key in errors_by_key:
            scan.blocked_reason = blocked_message(errors_by_key[key], ocr=True)
            scan.hits = [hit for hit in scan.hits if not hit.unit.startswith("media:")]
            return
    for media_index, name, key in refs:
        for entity in results_by_key[key]:
            top = min(box[1] for box in entity["boxes"]) if entity["boxes"] else 0
            scan.hits.append(
                LocatedHit(
                    hit_id=ids.next(),
                    category=entity["category"],
                    text=entity["text"],
                    approx=bool(entity.get("approx")),
                    location=f"内嵌图 {media_index} · 图内 第 {_row_of(top)} 行",
                    unit=f"media:{name}",
                    boxes=list(entity["boxes"]),
                )
            )


def _scan_pdf(
    path: Path,
    engine: RedactionEngine,
    ids: IdGen,
    scan: FileScan,
    remove_hf: bool = False,
    *,
    cancel: Event | None = None,
    detail=None,
) -> FileScan:
    document = pymupdf.open(path)
    try:
        if document.is_encrypted:
            raise ValueError(MSG_ENCRYPTED_PDF)
        if _cancelled(cancel):
            return _mark_cancelled(scan)
        plan = None
        if remove_hf:
            # Before prepare_pdf: it drops the /Pagination artifact tags.
            plan = hf.identify_pdf(document)
            scan.hf_plan = plan
            scan.hf_route = plan.route
        prepare_pdf(document)
        pages: list[list[str]] = []
        total_pages = len(document)
        for page_index, page in enumerate(document):
            if _cancelled(cancel):
                return _mark_cancelled(scan)
            if detail is not None:
                detail(f"第 {page_index + 1} / {total_pages} 页")
            textpage = page_textpage(page)
            text = page.get_text("text", textpage=textpage)
            lines = text.splitlines()
            pages.append(lines)
            if plan is not None and plan.candidates:
                for line_index, (role, source) in hf.pdf_line_blocks(
                    page, plan, lines, textpage=textpage
                ).items():
                    scan.hf_lines[(page_index, line_index)] = role
                    scan.hf_line_sources[(page_index, line_index)] = source
            found = find_page_hits(engine, text)
            located = locate_text_hits(page, found, textpage)
            for hit, rects in zip(found, located):
                block = hf.block_at(plan, page_index, _union(rects))
                if not rects:
                    # Count only. The hit text is not kept on the scan.
                    scan.unlocated_count += 1
                    continue
                line_no = text[: hit.start].count("\n") + 1
                scan.hits.append(
                    LocatedHit(
                        hit_id=ids.next(),
                        category=hit.category,
                        text=hit.text,
                        location=f"第 {page_index + 1} 页 · 第 {line_no} 行",
                        unit=f"page:{page_index}",
                        start=hit.start,
                        end=hit.end,
                        rects=rects,
                        page=page_index,
                        hf_role=block[0],
                        hf_source=block[1],
                    )
                )
        scan.pages = pages
        scan.blocked_reason = pdf_image_block_reason(document)
        if not scan.blocked_reason:
            img_ctx: dict = {}
            try:
                _scan_pdf_images(document, engine, ids, scan, cancel=cancel, detail=detail, _ctx_out=img_ctx)
            except Exception as exc:
                scan.blocked_reason = _blocked_message(exc)
                scan.hits = [hit for hit in scan.hits if not hit.unit.startswith(("pdfimg:", "pdfinline:", "pdfpage:"))]
            else:
                if _cancelled(cancel):
                    return _mark_cancelled(scan)
                try:
                    _scan_pdf_visual_pages(
                        document, engine, ids, scan, cancel=cancel, detail=detail, _img_ctx=img_ctx
                    )
                except Exception:
                    scan.blocked_reason = "页面图片检查未完成，请重试或人工检查。"
                if _cancelled(cancel):
                    return _mark_cancelled(scan)
    finally:
        document.close()
    return _finish(scan)


def _union(rects):
    if not rects:
        return None
    return (
        min(r[0] for r in rects),
        min(r[1] for r in rects),
        max(r[2] for r in rects),
        max(r[3] for r in rects),
    )


def _supports_param(fn, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _scan_pdf_images(
    document,
    engine: RedactionEngine,
    ids: IdGen,
    scan: FileScan,
    *,
    cancel: Event | None = None,
    detail=None,
    _ctx_out: dict | None = None,
) -> None:
    seen: set[int] = set()
    skipped_xrefs: dict[int, int] = {}
    skipped_keys: dict[tuple, int] = {}
    by_xref: dict[int, tuple[tuple, tuple[int, int]]] = {}
    by_key: dict[tuple, Image.Image] = {}
    # Phase 1: sequential decode on the main thread (PyMuPDF Document is not thread-safe).
    page_items: list[tuple[int, int, int, tuple]] = []  # (page_no, image_index, xref, key)
    page_xref_order: list[tuple[int, int]] = []  # every non-mask (page_no, xref) occurrence
    unique_jobs: list[tuple[tuple, Image.Image, int, int]] = []
    seen_keys: set[tuple] = set()
    image_index = 0
    total_pages = len(document)
    for page in document:
        if _cancelled(cancel):
            _mark_cancelled(scan)
            return
        page_no = page.number + 1
        images = page.get_images(full=True) or []
        masks = {item[1] for item in images if len(item) > 1 and item[1]}
        for item in images:
            if _cancelled(cancel):
                _mark_cancelled(scan)
                return
            xref = item[0]
            if xref and xref not in masks:
                page_xref_order.append((page_no, xref))
            if not xref or xref in seen or xref in masks:
                continue
            seen.add(xref)
            image_index += 1
            if detail is not None:
                detail(f"第 {page_no} / {total_pages} 页")
            smask = item[1] if len(item) > 1 else 0
            try:
                image = pdf_xref_image(document, xref, smask)
            except Exception as exc:
                raise WriteBlocked(MSG_BAD_IMAGE_AT.format(page=page_no, index=image_index)) from exc
            key = image_content_key(image)
            by_xref[xref] = (key, image.size)
            page_items.append((page_no, image_index, xref, key))
            if key not in seen_keys:
                seen_keys.add(key)
                by_key[key] = image
                unique_jobs.append((key, image, page_no, image_index))

    # Identify Case 2 visual keys on the main thread (PyMuPDF Document is not thread-safe).
    want_qr = False
    want_photo = False
    want_visual = False
    detect_visual_boxes = None
    is_upright_ocr = None
    detect_supports_orientations = False
    analyze_supports_ocr_out = False
    visual_needed_keys: set[tuple] = set()
    if _ctx_out is not None and unique_jobs:
        detectors = getattr(engine, "detectors", set()) or set()
        if detectors:
            from doc_redactor.detectors import PHOTO_NAME, QR_NAME, detect_visual_boxes as _detect_visual_boxes
            from doc_redactor.image_redactor import _is_upright_ocr as _is_upright

            want_qr = QR_NAME in detectors
            want_photo = PHOTO_NAME in detectors
            want_visual = want_qr or want_photo
            if want_visual:
                detect_visual_boxes = _detect_visual_boxes
                is_upright_ocr = _is_upright
                detect_supports_orientations = _supports_param(detect_visual_boxes, "orientations")
                analyze_supports_ocr_out = _supports_param(analyze_image_entities, "_ocr_out")
                decoded_xrefs = set(by_xref)
                for page in document:
                    if _cancelled(cancel):
                        _mark_cancelled(scan)
                        return
                    infos = page.get_image_info(xrefs=True)
                    if not infos:
                        continue
                    self_contained, infos = page_image_placements_self_contained(page, decoded_xrefs, {})
                    if not self_contained:
                        continue
                    for info in infos:
                        key, img_size = by_xref[info["xref"]]
                        if min(img_size) >= 32:
                            visual_needed_keys.add(key)

    # Phase 2: single bounded wave fusing OCR + Case 2 visual detection per unique pixel hash.
    def _run_job(image: Image.Image, page_no: int, idx: int, need_visual: bool):
        if _cancelled(cancel):
            return None, None, None, None
        entities = None
        ocr_err = None
        ocr_box: dict | None = None
        try:
            if analyze_supports_ocr_out:
                ocr_box = {}
                entities = _ocr_entities(image, engine, page_no, idx, _ocr_out=ocr_box)
            else:
                entities = _ocr_entities(image, engine, page_no, idx)
        except PdfImageOcrFailed:
            ocr_err = "ocr_failed"
        except Exception as exc:
            ocr_err = exc
        if _cancelled(cancel):
            return entities, ocr_err, None, None
        visual_items = None
        visual_err = None
        if need_visual and ocr_err is None and detect_visual_boxes is not None:
            try:
                is_upright = False
                if ocr_box is not None:
                    if "upright" in ocr_box:
                        is_upright = bool(ocr_box["upright"])
                    elif ocr_box.get("ocr_dict") is not None:
                        is_upright = is_upright_ocr(ocr_box["ocr_dict"])
                if detect_supports_orientations and is_upright:
                    found = detect_visual_boxes(
                        image, find_qr=want_qr, find_photo=want_photo, orientations=(0,)
                    )
                else:
                    found = detect_visual_boxes(image, find_qr=want_qr, find_photo=want_photo)
                visual_items = [(item.category, item.box) for item in found]
            except Exception as exc:
                visual_err = exc
        return entities, ocr_err, visual_items, visual_err

    ocr_by_key: dict[tuple, list[dict]] = {}
    failed_keys: set[tuple] = set()
    fatal_by_key: dict[tuple, Exception] = {}
    visual_by_key: dict[tuple, list[tuple[str, tuple[int, int, int, int]]]] = {}
    visual_err_by_key: dict[tuple, Exception] = {}
    if len(unique_jobs) <= 1:
        for key, img, page_no, idx in unique_jobs:
            entities, err, visual_items, visual_err = _run_job(
                img, page_no, idx, key in visual_needed_keys
            )
            if _cancelled(cancel):
                _mark_cancelled(scan)
                return
            if err == "ocr_failed":
                failed_keys.add(key)
            elif err is not None:
                raise err
            else:
                ocr_by_key[key] = entities
                if visual_err is not None:
                    visual_err_by_key[key] = visual_err
                elif visual_items is not None:
                    visual_by_key[key] = visual_items
    else:
        workers = min(os.cpu_count() or 4, 6, len(unique_jobs))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                (key, pool.submit(_run_job, img, page_no, idx, key in visual_needed_keys))
                for key, img, page_no, idx in unique_jobs
            ]
            for key, fut in futs:
                entities, err, visual_items, visual_err = fut.result()
                if err == "ocr_failed":
                    failed_keys.add(key)
                elif err is not None:
                    fatal_by_key[key] = err
                elif entities is not None:
                    ocr_by_key[key] = entities
                    if visual_err is not None:
                        visual_err_by_key[key] = visual_err
                    elif visual_items is not None:
                        visual_by_key[key] = visual_items
    if _cancelled(cancel):
        _mark_cancelled(scan)
        return
    for key, _img, _p, _idx in unique_jobs:
        if key in fatal_by_key:
            raise fatal_by_key[key]

    # Phase 3: emit hits and skipped_images deterministically in original page/xref order.
    item_by_xref = {xref: (page_no, idx, key) for page_no, idx, xref, key in page_items}
    emitted_xrefs: set[int] = set()
    for page_no, xref in page_xref_order:
        if xref in skipped_xrefs:
            location = skipped_pdf_image(page_no, skipped_xrefs[xref], f"pdfimg:{xref}")
            if location not in scan.skipped_images:
                scan.skipped_images.append(location)
        if xref in emitted_xrefs:
            continue
        emitted_xrefs.add(xref)
        first_page_no, idx, key = item_by_xref[xref]
        if key in failed_keys:
            skip_idx = skipped_keys.setdefault(key, idx)
            skipped_xrefs[xref] = skip_idx
            location = skipped_pdf_image(first_page_no, skip_idx, f"pdfimg:{xref}")
            if location not in scan.skipped_images:
                scan.skipped_images.append(location)
            continue
        for entity in ocr_by_key[key]:
            top = min(box[1] for box in entity["boxes"]) if entity["boxes"] else 0
            scan.hits.append(
                LocatedHit(
                    hit_id=ids.next(),
                    category=entity["category"],
                    text=entity["text"],
                    approx=bool(entity.get("approx")),
                    location=f"第 {first_page_no} 页图 {idx} · 图内 第 {_row_of(top)} 行",
                    unit=f"pdfimg:{xref}",
                    boxes=list(entity["boxes"]),
                    page=first_page_no - 1,
                )
            )

    # Inline images: decode sequentially, dedup by content hash, parallelize OCR if >= 2 unique.
    inline_items: list[tuple[int, int, int, dict, tuple[int, int], tuple]] = []
    inline_unique: list[tuple[tuple, Image.Image, int, int]] = []
    inline_seen_keys: set[tuple] = set()
    for page in document:
        if _cancelled(cancel):
            _mark_cancelled(scan)
            return
        try:
            found = inline_images(page)
        except WriteBlocked as exc:
            index = image_index + getattr(exc, "inline_position", 0) + 1
            raise WriteBlocked(MSG_BAD_IMAGE_AT.format(page=page.number + 1, index=index)) from exc
        for inline_index, (info, image) in enumerate(found):
            if _cancelled(cancel):
                _mark_cancelled(scan)
                return
            image_index += 1
            if detail is not None:
                detail(f"第 {page.number + 1} / {total_pages} 页")
            key = image_content_key(image)
            inline_items.append((page.number, inline_index, image_index, info, image.size, key))
            if key not in inline_seen_keys:
                inline_seen_keys.add(key)
                inline_unique.append((key, image, page.number + 1, image_index))

    def _run_inline_ocr(image: Image.Image, page_no: int, idx: int):
        if _cancelled(cancel):
            return None, None
        try:
            return _ocr_entities(image, engine, page_no, idx), None
        except PdfImageOcrFailed:
            return None, "ocr_failed"
        except Exception as exc:
            return None, exc

    inline_ocr_by_key: dict[tuple, list[dict]] = {}
    inline_failed_keys: set[tuple] = set()
    inline_fatal_by_key: dict[tuple, Exception] = {}
    if len(inline_unique) <= 1:
        for key, img, page_no, idx in inline_unique:
            entities, err = _run_inline_ocr(img, page_no, idx)
            if _cancelled(cancel):
                _mark_cancelled(scan)
                return
            if err == "ocr_failed":
                inline_failed_keys.add(key)
            elif err is not None:
                raise err
            else:
                inline_ocr_by_key[key] = entities
    else:
        workers = min(os.cpu_count() or 4, 6, len(inline_unique))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                (key, pool.submit(_run_inline_ocr, img, page_no, idx))
                for key, img, page_no, idx in inline_unique
            ]
            for key, fut in futs:
                entities, err = fut.result()
                if err == "ocr_failed":
                    inline_failed_keys.add(key)
                elif err is not None:
                    inline_fatal_by_key[key] = err
                elif entities is not None:
                    inline_ocr_by_key[key] = entities
    if _cancelled(cancel):
        _mark_cancelled(scan)
        return
    for key, _img, _p, _idx in inline_unique:
        if key in inline_fatal_by_key:
            raise inline_fatal_by_key[key]
    for page_index, inline_index, idx, info, img_size, key in inline_items:
        if key in inline_failed_keys:
            scan.skipped_images.append(
                skipped_pdf_image(page_index + 1, idx, f"pdfinline:{page_index}:{inline_index}")
            )
            continue
        for entity in inline_ocr_by_key[key]:
            top = min(box[1] for box in entity["boxes"]) if entity["boxes"] else 0
            scan.hits.append(
                LocatedHit(
                    hit_id=ids.next(),
                    category=entity["category"],
                    text=entity["text"],
                    approx=bool(entity.get("approx")),
                    location=f"第 {page_index + 1} 页图 {idx} · 图内 第 {_row_of(top)} 行",
                    unit=f"pdfinline:{page_index}:{inline_index}",
                    boxes=list(entity["boxes"]),
                    rects=inline_boxes_to_rects(info, img_size, entity["boxes"]),
                    page=page_index,
                )
            )
    if _ctx_out is not None:
        _ctx_out["by_xref"] = by_xref
        _ctx_out["by_key"] = by_key
        _ctx_out["skipped_xrefs"] = skipped_xrefs
        _ctx_out["skipped_keys"] = skipped_keys
        _ctx_out["visual_by_key"] = visual_by_key
        _ctx_out["visual_err_by_key"] = visual_err_by_key


def _scan_pdf_visual_pages(
    document,
    engine: RedactionEngine,
    ids: IdGen,
    scan: FileScan,
    *,
    cancel: Event | None = None,
    detail=None,
    _img_ctx: dict | None = None,
) -> None:
    """Find QR codes, ID photos, and page-OCR ID numbers using 3-case page classification."""
    from PIL import Image as _Image

    from doc_redactor.detectors import (
        PHOTO_NAME,
        QR_NAME,
        detect_visual_boxes,
        photo_location_text,
        qr_location_text,
    )
    from doc_redactor.geometry import DETECT_DPI, pixmap_box_to_pdf_rect, render_page_pixmap
    from doc_redactor.idcard import ID15_NAME, ID18_NAME
    from doc_redactor.image_redactor import page_pixmap_id_entities, visual_entities

    visual_pages: list[int] = []
    detectors = getattr(engine, "detectors", set()) or set()
    want_qr = QR_NAME in detectors
    want_photo = PHOTO_NAME in detectors
    want_visual = want_qr or want_photo
    want_id = engine.category_enabled(ID18_NAME)
    total_pages = len(document)
    by_xref = (_img_ctx or {}).get("by_xref") or {}
    by_key = (_img_ctx or {}).get("by_key") or {}
    skipped_xrefs = (_img_ctx or {}).get("skipped_xrefs") or {}
    decoded_xrefs = set(by_xref)

    # First pass: classify each page on the main thread and collect unique visual jobs for Case 2.
    page_plans: list[tuple[int, int, list[dict] | None, list[pymupdf.Rect]]] = []
    # mode: 1 = zero-image, 2 = self-contained xrefs, 3 = full-page render fallback
    visual_needed_keys: list[tuple] = []
    seen_visual_keys: set[tuple] = set()
    for page in document:
        if _cancelled(cancel):
            _mark_cancelled(scan)
            return
        page_index = page.number
        text = "\n".join(scan.pages[page_index]) if page_index < len(scan.pages) else ""
        images = page.get_images(full=True) or []
        infos = page.get_image_info(xrefs=True)
        scan_like = bool(images) and len(text.strip()) < 80
        if scan_like:
            visual_pages.append(page_index)
        # Case 1: zero images on page.
        if not images and not infos:
            clusters: list[pymupdf.Rect] = []
            if want_qr:
                has_vec, clusters = has_qr_like_drawings(page)
                if not has_vec:
                    clusters = []
            page_plans.append((page_index, 1, None, clusters))
            continue
        # Case 2: all placements are decoded, upright, non-overlapping embedded xrefs.
        self_contained = False
        if _img_ctx is not None and infos:
            self_contained, infos = page_image_placements_self_contained(page, decoded_xrefs, skipped_xrefs)
        if self_contained:
            if want_visual:
                for info in infos:
                    key, img_size = by_xref[info["xref"]]
                    if min(img_size) >= 32 and key not in seen_visual_keys:
                        seen_visual_keys.add(key)
                        visual_needed_keys.append(key)
            clusters = []
            if want_qr:
                exclude = [pymupdf.Rect(info["bbox"]) for info in infos]
                has_vec, clusters = has_qr_like_drawings(page, exclude_rects=exclude)
                if not has_vec:
                    clusters = []
            page_plans.append((page_index, 2, infos, clusters))
            continue
        # Case 3: fallback.
        page_plans.append((page_index, 3, infos, []))

    # Reuse visual results computed in the fused _scan_pdf_images wave; only run missing keys.
    visual_by_key = (_img_ctx or {}).get("visual_by_key")
    visual_err_by_key = (_img_ctx or {}).get("visual_err_by_key") or {}
    visual_cache: dict[tuple, list[tuple[str, tuple[int, int, int, int]]]] = {}
    if want_visual and visual_needed_keys:
        missing_keys: list[tuple] = []
        if visual_by_key is not None:
            for key in visual_needed_keys:
                if key in visual_err_by_key:
                    raise visual_err_by_key[key]
                if key in visual_by_key:
                    visual_cache[key] = visual_by_key[key]
                else:
                    missing_keys.append(key)
        else:
            missing_keys = visual_needed_keys
        if missing_keys:
            def _detect_key(key: tuple):
                if _cancelled(cancel):
                    return []
                found = detect_visual_boxes(by_key[key], find_qr=want_qr, find_photo=want_photo)
                return [(item.category, item.box) for item in found]

            if len(missing_keys) == 1:
                key = missing_keys[0]
                visual_cache[key] = _detect_key(key)
            else:
                workers = min(os.cpu_count() or 4, 6, len(missing_keys))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = [(key, pool.submit(_detect_key, key)) for key in missing_keys]
                    for key, fut in futs:
                        visual_cache[key] = fut.result()

    # Emit hits in strict page order on the main thread.
    for page_index, mode, infos, clusters in page_plans:
        if _cancelled(cancel):
            _mark_cancelled(scan)
            return
        page = document[page_index]
        if mode == 1:
            if not clusters:
                continue
            if detail is not None:
                detail(f"第 {page_index + 1} / {total_pages} 页")
            qr_rects = detect_qr_in_clips(page, clusters, DETECT_DPI)
            if qr_rects:
                if page_index not in visual_pages:
                    visual_pages.append(page_index)
                for qr_i, rect in enumerate(qr_rects, start=1):
                    label = qr_location_text(page_index + 1, qr_i)
                    scan.hits.append(
                        LocatedHit(
                            hit_id=ids.next(),
                            category=QR_NAME,
                            text=label,
                            location=label,
                            unit=f"pdfpage:{page_index}",
                            boxes=[],
                            rects=[rect],
                            page=page_index,
                        )
                    )
            continue
        if mode == 2:
            if not want_visual:
                continue
            qr_i = 0
            photo_i = 0
            found_any = False
            for info in infos:
                key, img_size = by_xref[info["xref"]]
                for category, box in visual_cache.get(key, ()):
                    found_any = True
                    if category == QR_NAME:
                        qr_i += 1
                        label = qr_location_text(page_index + 1, qr_i)
                    else:
                        photo_i += 1
                        label = photo_location_text(page_index + 1, photo_i)
                    rects = pixel_boxes_to_placement_rects(info, img_size, [box])
                    scan.hits.append(
                        LocatedHit(
                            hit_id=ids.next(),
                            category=category,
                            text=label,
                            location=label,
                            unit=f"pdfpage:{page_index}",
                            boxes=[],
                            rects=rects,
                            page=page_index,
                        )
                    )
            if clusters:
                for rect in detect_qr_in_clips(page, clusters, DETECT_DPI):
                    found_any = True
                    qr_i += 1
                    label = qr_location_text(page_index + 1, qr_i)
                    scan.hits.append(
                        LocatedHit(
                            hit_id=ids.next(),
                            category=QR_NAME,
                            text=label,
                            location=label,
                            unit=f"pdfpage:{page_index}",
                            boxes=[],
                            rects=[rect],
                            page=page_index,
                        )
                    )
            if found_any and page_index not in visual_pages:
                visual_pages.append(page_index)
            continue
        # Case 3: full-page render fallback.
        needs_id_ocr = want_id and bool(infos)
        if not want_visual and not needs_id_ocr:
            continue
        if detail is not None:
            detail(f"第 {page_index + 1} / {total_pages} 页")
        pix = render_page_pixmap(page, DETECT_DPI)
        image = _Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        entities = visual_entities(image, engine, page=page_index + 1) if want_visual else []
        if needs_id_ocr:
            have_id = any(
                hit.page == page_index and hit.category in (ID18_NAME, ID15_NAME) for hit in scan.hits
            )
            if not have_id:
                entities = list(entities) + page_pixmap_id_entities(image, engine, skip_black=None)
        if entities and page_index not in visual_pages:
            visual_pages.append(page_index)
        for entity in entities:
            boxes = list(entity["boxes"])
            rects = [pixmap_box_to_pdf_rect(page, box, DETECT_DPI) for box in boxes]
            scan.hits.append(
                LocatedHit(
                    hit_id=ids.next(),
                    category=entity["category"],
                    text=entity["text"],
                    location=entity["text"],
                    unit=f"pdfpage:{page_index}",
                    boxes=boxes,
                    rects=rects,
                    page=page_index,
                )
            )
    scan.visual_pages = tuple(visual_pages)


def _ocr_entities(
    image, engine: RedactionEngine, page_no: int, index: int, *, _ocr_out: dict | None = None
) -> list[dict]:
    """OCR one PDF image. An OCR error names the image instead of calling it unopenable."""
    def _analyze(img, eng):
        if _ocr_out is not None:
            try:
                return analyze_image_entities(img, eng, visual=False, _ocr_out=_ocr_out)
            except TypeError:
                pass
        try:
            return analyze_image_entities(img, eng, visual=False)
        except TypeError:
            return analyze_image_entities(img, eng)

    return checked_pdf_image_entities(image, engine, page_no, index, analyze=_analyze)


def _blocked_message(exc: Exception) -> str:
    return blocked_message(exc)


def _scan_image_file(path: Path, engine: RedactionEngine, ids: IdGen, scan: FileScan) -> FileScan:
    require_tesseract()
    with Image.open(path) as opened:
        opened.load()
        image = opened.convert("RGB")
        entities = analyze_image_entities(image, engine)
        scan.image = image.copy()
    for entity in entities:
        top = min(box[1] for box in entity["boxes"]) if entity["boxes"] else 0
        scan.hits.append(
            LocatedHit(
                hit_id=ids.next(),
                category=entity["category"],
                text=entity["text"],
                approx=bool(entity.get("approx")),
                location=f"图内 第 {_row_of(top)} 行",
                unit="image",
                boxes=list(entity["boxes"]),
            )
        )
    return _finish(scan)


def _write_docx(scan: FileScan, dest: Path, label, engine: RedactionEngine | None) -> dict[str, int]:
    document = Document(str(scan.path))
    # Unit numbers are those of the scan, so take the units before any
    # header/footer part is emptied (emptying would renumber what follows).
    units = list(iter_document_paragraphs(document))
    if scan.hf_active:
        # Headers/footers first, then the rules (header-footer-flow.md 5).
        # Hits inside removed parts are hidden, so none of them is applied.
        hf.apply_docx(document, scan.hf_write_plan())
    by_unit: dict[str, list[LocatedHit]] = {}
    for hit in scan.enabled_hits:
        by_unit.setdefault(hit.unit, []).append(hit)
    categories: list[str] = []
    for index, paragraph in enumerate(units):
        unit_hits = by_unit.get(f"p:{index}", [])
        if not unit_hits:
            continue
        engine_hits = [
            Hit(start=hit.start, end=hit.end, category=hit.category, text=hit.text) for hit in unit_hits
        ]
        categories.extend(apply_hits_to_paragraph(paragraph, engine_hits, label))
    finish_document(document)
    scrub_docx_hidden(document)
    mkdir_output(dest.parent)
    document.save(str(dest))
    if scan.hf_active and hf.verify_docx_output(dest):
        raise hf.HeaderFooterLeft(hf.verify_docx_output(dest), 0)
    media_counts = _write_docx_media(dest, by_unit)
    counts = counts_from_categories(categories)
    merge_counts(counts, media_counts)
    expected = scan.category_counts(enabled_only=True)
    # Prefer the scan-side enabled counts so uncheck stays consistent even if a
    # paragraph apply skipped a stale span. Image/media still merged from work.
    if expected:
        return expected
    return counts


def _write_docx_media(dest: Path, by_unit: dict[str, list[LocatedHit]]) -> dict[str, int]:
    media_units = {key: hits for key, hits in by_unit.items() if key.startswith("media:")}
    if not media_units:
        return {}
    with zipfile.ZipFile(dest, "r") as archive:
        names = [info.filename for info in archive.infolist() if _is_media(info.filename)]
        payloads = {name: archive.read(name) for name in names}
        infos = archive.infolist()
    replaced: dict[str, bytes] = {}
    counts: dict[str, int] = {}
    for name, payload in payloads.items():
        hits = media_units.get(f"media:{name}", [])
        if not hits:
            continue
        boxes: list[tuple[int, int, int, int]] = []
        for hit in hits:
            boxes.extend(hit.boxes)
            counts[hit.category] = counts.get(hit.category, 0) + 1
        with Image.open(io.BytesIO(payload)) as opened:
            opened.load()
            painted = paint_image_boxes(opened, boxes)
        buf = io.BytesIO()
        fmt = _format_for_suffix(Path(name).suffix)
        if fmt == "JPEG":
            painted.save(buf, format=fmt, quality=95)
        else:
            painted.save(buf, format=fmt)
        replaced[name] = buf.getvalue()
    if not replaced:
        return {}
    buffer_path = dest.with_suffix(dest.suffix + ".tmp")
    with zipfile.ZipFile(dest, "r") as source, zipfile.ZipFile(buffer_path, "w") as target:
        for info in infos:
            data = replaced.get(info.filename, source.read(info.filename))
            cloned = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            cloned.compress_type = info.compress_type
            cloned.external_attr = info.external_attr
            cloned.flag_bits = info.flag_bits
            cloned.create_system = info.create_system
            target.writestr(cloned, data)
    buffer_path.replace(dest)
    return counts


def _write_pdf(
    scan: FileScan, dest: Path, label, engine: RedactionEngine | None, *, add_watermark: bool = False,
    on_hf_left: Callable[[hf.HeaderFooterWarning], Path] | None = None,
) -> RedactionCounts:
    document = pymupdf.open(scan.path)
    try:
        if document.is_encrypted:
            raise ValueError(MSG_ENCRYPTED_PDF)
        review = False
        if scan.hf_active:
            # Tags and the signing line always; blocks found by repetition
            # only after the user confirmed this file (产品 10-19, 选 b).
            # Before prepare_pdf, which drops the /Pagination artifact tags.
            try:
                hf.apply_pdf(document, scan.hf_write_plan())
            except hf.HeaderFooterLeft as exc:
                # Keep successful deletions. Only the batch writer has the
                # partial filename, warning sidecar and final leak checks.
                if exc.lost or not exc.left or on_hf_left is None:
                    raise
                dest = on_hf_left(exc.warning)
                if dest.resolve() == scan.path.resolve():
                    raise ValueError("输出路径与原文件相同，已拒绝覆盖原文件")
                review = True
        prepare_pdf(document)
        order = list(getattr(engine, "category_order", []) or [])
        items = []
        for hit in scan.enabled_hits:
            # Image hits are pixel boxes. They have no text rectangle.
            if not hit.rects or hit.unit.startswith(("pdfimg:", "pdfinline:", "pdfpage:")):
                continue
            items.append((hit.page, list(hit.rects), hit.category, hit.text))
        stats = redact_text_placeholders(document, items, label, order)
        image_units = [hit for hit in scan.enabled_hits if hit.unit.startswith("pdfimg:")]
        if image_units:
            by_xref: dict[int, list[LocatedHit]] = {}
            for hit in image_units:
                xref = int(hit.unit.split(":", 1)[1])
                by_xref.setdefault(xref, []).append(hit)
            for page in document:
                images = page.get_images(full=True) or []
                for item in images:
                    xref = item[0]
                    if xref not in by_xref:
                        continue
                    smask = item[1] if len(item) > 1 else 0
                    image = pdf_xref_image(document, xref, smask)
                    boxes: list[tuple[int, int, int, int]] = []
                    for hit in by_xref[xref]:
                        boxes.extend(hit.boxes)
                    painted = paint_image_boxes(image, boxes)
                    replace_xref_image(page, xref, painted, smask)
        inline_units = [hit for hit in scan.enabled_hits if hit.unit.startswith("pdfinline:")]
        if inline_units:
            by_page: dict[int, dict[int, list[LocatedHit]]] = {}
            for hit in inline_units:
                _tag, page_no, index = hit.unit.split(":")
                by_page.setdefault(int(page_no), {}).setdefault(int(index), []).append(hit)
            for page_no, by_index in by_page.items():
                page = document[page_no]
                found = inline_images(page)
                jobs = []
                for index, hits in by_index.items():
                    if index >= len(found):
                        raise WriteBlocked(MSG_INLINE_FAILED.format(n=len(by_index)))
                    info, image = found[index]
                    jobs.append((info, image.size, [box for hit in hits for box in hit.boxes]))
                paint_inline_images(page, jobs, protected_rects=skipped_image_rects(page, scan.skipped_images))
        _paint_pdf_page_hits(document, scan)
        if stats.used:
            append_legend(document, legend_lines(stats.used))
        clear_pdf_hidden(document)
        if add_watermark:
            from doc_redactor.watermark import apply_pdf_watermark

            apply_pdf_watermark(document, REVIEW if review else scan.result_label())
        mkdir_output(dest.parent)
        document.save(dest, garbage=4, clean=True)
    finally:
        document.close()
    return RedactionCounts(
        scan.category_counts(enabled_only=True),
        short_count=stats.short_count,
        blank_count=stats.blank_count,
        skipped_images=scan.skipped_images,
    )


def _paint_pdf_page_hits(document, scan: FileScan) -> None:
    """Mask page-level hits (QR, photo, manual) in redaction space."""
    import pymupdf

    from doc_redactor.detectors import PHOTO_NAME, QR_NAME
    from doc_redactor.ruleset import MANUAL_NAME

    paint_cats = {QR_NAME, PHOTO_NAME, MANUAL_NAME}
    by_page: dict[int, list[tuple[float, float, float, float]]] = {}
    for hit in scan.enabled_hits:
        if not hit.rects:
            continue
        if hit.unit.startswith("pdfpage:") or hit.category in paint_cats:
            by_page.setdefault(hit.page, []).extend(hit.rects)
    for page_index, rects in by_page.items():
        if page_index < 0 or page_index >= document.page_count:
            continue
        page = document[page_index]
        for rect in rects:
            page.add_redact_annot(pymupdf.Rect(rect), fill=pdf_fill(), cross_out=False)
        page.apply_redactions()


def _write_image(scan: FileScan, dest: Path, *, add_watermark: bool = False) -> dict[str, int]:
    boxes: list[tuple[int, int, int, int]] = []
    for hit in scan.enabled_hits:
        boxes.extend(hit.boxes)
    with Image.open(scan.path) as opened:
        opened.load()
        painted = paint_image_boxes(opened, boxes)
    if add_watermark:
        from doc_redactor.watermark import apply_image_watermark

        painted = apply_image_watermark(painted, scan.result_label())
    suffix = dest.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        painted.save(dest, format="JPEG", quality=95)
    else:
        painted.save(dest, format="PNG")
    return scan.category_counts(enabled_only=True)


def _is_media(name: str) -> bool:
    lowered = name.lower()
    if not lowered.startswith("word/media/"):
        return False
    return is_embedded_raster_suffix(Path(lowered).suffix)


def _row_of(top: int, row_height: int = 36) -> int:
    return max(1, int(top) // row_height + 1)


def column_letter(index: int) -> str:
    n = index + 1
    letters = []
    while n:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _cell_hits(scan: FileScan, sheet: int, column: int) -> list[LocatedHit]:
    found = []
    for hit in scan.hits:
        place = hit.place
        if isinstance(place, CellPlace) and place.sheet == sheet and place.column == column:
            found.append(hit)
    return found


def column_state(scan: FileScan, sheet: int, column: int) -> str:
    group = _cell_hits(scan, sheet, column)
    if not group:
        return "off"
    enabled = [hit.enabled for hit in group]
    if all(enabled):
        return "on"
    if any(enabled):
        return "mixed"
    return "off"


def column_mark(state: str) -> str:
    return {"on": "☑", "mixed": "▣", "off": "☐"}.get(state, "☐")


def cycle_column(scan: FileScan, sheet: int, column: int) -> None:
    group = _cell_hits(scan, sheet, column)
    enable = column_state(scan, sheet, column) != "on"
    for hit in group:
        hit.enabled = enable


def disable_cell(scan: FileScan, sheet: int, column: int, row: int) -> bool:
    if column_state(scan, sheet, column) == "off":
        return False
    found = False
    for hit in scan.hits:
        place = hit.place
        if (
            isinstance(place, CellPlace)
            and place.sheet == sheet
            and place.column == column
            and place.row == row
        ):
            found = True
            hit.enabled = False
    return found


def toggle_cell(scan: FileScan, sheet: int, column: int, row: int) -> bool:
    """Toggle all hits in one sheet cell: disable if any is enabled, else re-enable."""
    matches = [
        hit
        for hit in scan.hits
        if isinstance(hit.place, CellPlace)
        and hit.place.sheet == sheet
        and hit.place.column == column
        and hit.place.row == row
    ]
    if not matches:
        return False
    target_enabled = not any(hit.enabled for hit in matches)
    for hit in matches:
        hit.enabled = target_enabled
    return True


@dataclass(frozen=True)
class LocationRow:
    iid: str
    parent: str
    mark: str
    location: str
    category: str
    text: str
    jump_id: int | None
    action: str


def sheet_rows(scan: FileScan, sheet_index: int, category: str | None = None) -> list[LocationRow]:
    columns = sorted(
        {
            hit.place.column
            for hit in scan.hits
            if isinstance(hit.place, CellPlace) and hit.place.sheet == sheet_index
        }
    )
    rows: list[LocationRow] = []
    for column in columns:
        group = _cell_hits(scan, sheet_index, column)
        if category and not any(hit.category == category for hit in group):
            continue
        state = column_state(scan, sheet_index, column)
        extras = []
        if any(hit.place.hidden_row for hit in group if isinstance(hit.place, CellPlace)):
            extras.append("含隐藏行")
        if any(hit.place.hidden_col for hit in group if isinstance(hit.place, CellPlace)):
            extras.append("隐藏列")
        extra = ("，" + "，".join(extras)) if extras else ""
        letter = column_letter(column)
        iid = f"col:{sheet_index}:{column}"
        rows.append(
            LocationRow(
                iid=iid,
                parent="",
                mark=column_mark(state),
                location=f"{letter} 整列 {len(group)} 处{extra}",
                category="",
                text="",
                jump_id=None,
                action="column",
            )
        )
        if state != "mixed":
            continue
        disabled_rows = sorted({hit.place.row for hit in group if isinstance(hit.place, CellPlace) and not hit.enabled})
        for row in disabled_rows:
            cell_hits = [hit for hit in group if isinstance(hit.place, CellPlace) and hit.place.row == row]
            if category and not any(hit.category == category for hit in cell_hits):
                continue
            rows.append(
                LocationRow(
                    iid=f"cell:{sheet_index}:{column}:{row}",
                    parent=iid,
                    mark="",
                    location=f"  {letter}{row + 1}",
                    category=cell_hits[0].category,
                    text=" ".join(hit.text for hit in cell_hits),
                    jump_id=cell_hits[0].hit_id,
                    action="child",
                )
            )
    for hit in scan.hits:
        place = hit.place
        if isinstance(place, CellPlace) or place is None or place.sheet != sheet_index:
            continue
        if category and hit.category != category:
            continue
        rows.append(
            LocationRow(
                iid=f"hit:{hit.hit_id}",
                parent="",
                mark="☑" if hit.enabled else "☐",
                location=hit.location,
                category=hit.category,
                text=hit.text,
                jump_id=hit.hit_id,
                action="hit",
            )
        )
    return rows
