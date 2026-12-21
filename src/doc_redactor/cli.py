"""Command line entry: python -m doc_redactor <files> -r rules.yaml -o outdir."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from doc_redactor.config import load_rules
from doc_redactor.docx_redactor import redact_docx
from doc_redactor.engine import RedactionEngine
from doc_redactor.image_redactor import is_raster_suffix, redact_image_file
from doc_redactor.image_redactor import (
    MSG_NO_OCR_FIX, WriteBlocked, blocked_advice, partial_image_notice, write_partial_warning,
)
from doc_redactor.leak_check import LeakedText, NoHits, gate_output
from doc_redactor.pdf_redactor import UnlocatedText, redact_pdf
from doc_redactor.export_style import certificate_export
from doc_redactor.output_names import MSG_PREFIX_CLEANED, destination_for, report_for, sanitize_output_prefix
from doc_redactor.scan import KIND_SHEET, MSG_OPEN_FAIL, MSG_UNSUPPORTED, file_kind, scan_path, write_scans
from doc_redactor.verify_output import (
    LeftoverText,
    check_written,
    count_leftovers,
    is_final_failure,
    original_hit_texts,
)


def redact_paths(
    inputs: list[str | Path],
    rules_path: str | Path,
    outdir: str | Path,
    *,
    add_watermark: bool = False,
    prefix: str | None = None,
) -> tuple[list[tuple[str, dict[str, int]]], list[str]]:
    """Redact each file. A file with unlocatable text is skipped, not written.

    A file with no hit at all is not written. A file whose output still
    shows a hit after writing (the rescan, then the other-reader check) is
    deleted and skipped the same way. Other errors still propagate. The second
    list is ``name: reason`` lines for files that were not written.
    """
    engine = load_rules(rules_path)
    destination = Path(outdir)
    destination.mkdir(parents=True, exist_ok=True)
    summaries: list[tuple[str, dict[str, int]]] = []
    blocked: list[str] = []
    for raw in inputs:
        src = Path(raw)
        try:
            counts = redact_path(src, destination, engine, add_watermark=add_watermark, prefix=prefix)
        except OSError as exc:
            from doc_redactor.scan import write_os_error_message

            blocked.append(f"{src.name}: {write_os_error_message(exc)}")
            continue
        except (UnlocatedText, LeftoverText, LeakedText, NoHits, WriteBlocked) as exc:
            line = f"{src.name}: {exc}"
            if isinstance(exc, WriteBlocked) and blocked_advice(str(exc)) == MSG_NO_OCR_FIX:
                line += f"。{MSG_NO_OCR_FIX}"
            blocked.append(line)
            continue
        summaries.append((src.name, counts))
    return summaries, blocked


def redact_path(src: Path, outdir: Path, engine: RedactionEngine, *, add_watermark: bool = False, prefix: str | None = None) -> dict[str, int]:
    if not src.is_file():
        raise FileNotFoundError(f"输入文件不存在: {src}")
    kind = file_kind(src)
    if kind is None:
        raise ValueError(MSG_UNSUPPORTED)
    cleaned, _ = sanitize_output_prefix(prefix)
    if kind == KIND_SHEET:
        return _redact_sheet(src, outdir, engine, prefix=cleaned)
    suffix = src.suffix.lower()
    redacted = destination_for(src, outdir, prefix=cleaned)
    report = report_for(src, outdir, prefix=cleaned)
    if suffix == ".docx":
        counts = redact_docx(src, redacted, engine)
    elif suffix == ".pdf":
        counts = redact_pdf(src, redacted, engine, add_watermark=add_watermark)
    elif is_raster_suffix(suffix):
        counts = redact_image_file(src, redacted, engine, add_watermark=add_watermark)
    else:
        raise ValueError(MSG_UNSUPPORTED)
    if not counts:
        # Writing it would hand back the original under a ".redacted" name.
        redacted.unlink(missing_ok=True)
        raise NoHits()
    if suffix in (".docx", ".pdf"):
        # Unlocated hits never reach here: redact_pdf raises before saving.
        labels = {engine.label(category) for category in counts}
        short = int(getattr(counts, "short_count", 0) or 0) > 0
        known = original_hit_texts(src, engine)
        check = dict(engine=engine, labels=labels, short_codes=short, known=known)
        problem = check_written(
            redacted,
            lambda: count_leftovers(redacted, **check),
            tagged=lambda: suffix == ".pdf" and count_leftovers(redacted, ignore_tagged=True, **check) == 0,
        )
        if problem is not None:
            raise LeftoverText(*problem)
        # Then read it the other ways an AI tool would (leak_check).
        gate_output(redacted, engine, labels=[engine.label(category) for category in counts], source=src)
    skipped_images = getattr(counts, "skipped_images", [])
    try:
        if skipped_images:
            partial = destination_for(src, outdir, partial=True, prefix=cleaned)
            redacted.replace(partial)
            redacted = partial
            report = report_for(src, outdir, partial=True, prefix=cleaned)
        report.write_text(
            json.dumps(counts, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        write_partial_warning(redacted, skipped_images)
    except OSError:
        redacted.unlink(missing_ok=True)
        report.unlink(missing_ok=True)
        raise
    return counts


def _redact_sheet(src: Path, outdir: Path, engine: RedactionEngine, *, prefix: str = "") -> dict[str, int]:
    scan = scan_path(src, engine)
    if scan.status == "fail":
        raise WriteBlocked(scan.error or MSG_OPEN_FAIL)
    result = write_scans(
        [scan], outdir, replacements=engine.replacements, engine=engine, overwrite=True, prefix=prefix
    )[0]
    if result.error:
        # Same head-match as the GUI (#45 S2): do not treat a path substring as final.
        if is_final_failure(result.error):
            raise LeftoverText(0, result.error)
        raise WriteBlocked(result.error)
    if result.dest is None or not result.counts:
        raise NoHits()
    return result.counts


def format_summary(name: str, counts: dict[str, int]) -> str:
    lines = [name]
    if getattr(counts, "skipped_images", []):
        lines.append(f"  ⚠ {partial_image_notice(counts.skipped_images, written=True)}")
        lines.append("  输出文件名含 .partial-redacted；详情见同目录 .warnings.json")
    if not counts:
        lines.append("  （无命中）")
    else:
        for key in sorted(counts):
            lines.append(f"  {key}: {counts[key]}")
    return "\n".join(lines)


def _utf8_stdio() -> None:
    """Chinese help and messages must not crash on an English Windows pipe (cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doc-redactor",
        description="按规则离线脱敏 docx、pdf、png/jpg/jpeg 和 xlsx/xls/csv。不覆盖原文件。",
    )
    parser.add_argument("inputs", nargs="+", help="输入文件")
    parser.add_argument("-r", "--rules", required=True, help="规则文件 rules.yaml")
    parser.add_argument("-o", "--output", required=True, help="输出目录")
    parser.add_argument(
        "--prefix",
        default=None,
        help="给写出的脱敏件和自动旁路文件加上文件名前缀，便于筛选。不传或留空则保持现在的文件名",
    )
    water = parser.add_mutually_exclusive_group()
    water.add_argument(
        "--watermark",
        action="store_true",
        dest="add_watermark",
        help="在写出的 PDF 和图片页顶添加英文筛查说明和处理时间（默认关闭）",
    )
    water.add_argument(
        "--no-watermark",
        action="store_false",
        dest="add_watermark",
        help="不在页顶添加英文筛查说明和处理时间（默认）",
    )
    parser.set_defaults(add_watermark=False)
    return parser


@certificate_export()
def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    cleaned_prefix, removed = sanitize_output_prefix(args.prefix)
    if removed:
        print(MSG_PREFIX_CLEANED, file=sys.stderr)
    try:
        summaries, blocked = redact_paths(
            args.inputs,
            args.rules,
            args.output,
            add_watermark=args.add_watermark,
            prefix=cleaned_prefix,
        )
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    for name, counts in summaries:
        print(format_summary(name, counts))
    for line in blocked:
        print(line, file=sys.stderr)
    if blocked:
        return 1
    # A file exists, but this is deliberately not an all-clear success.
    return 2 if any(getattr(counts, "skipped_images", []) for _name, counts in summaries) else 0


if __name__ == "__main__":
    raise SystemExit(main())
