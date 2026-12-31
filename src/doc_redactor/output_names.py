"""Single naming formula for redacted files and automatic sidecars.

GUI and CLI both call these helpers. A custom prefix is optional; the
existing ``.redacted`` / ``.partial-redacted`` infixes stay in place.

Prefix length is clipped once against every name that will land on disk for
the same export: main file, report, warnings, and the temporary
``.writing`` / ``.tmp`` names used while writing.
"""

from __future__ import annotations

from pathlib import Path

# Windows reserved filename characters, plus SharePoint-hostile # and %.
# Brackets are kept so an example such as [已处理-非敏感] stays intact.
ILLEGAL_PREFIX_CHARS = frozenset('<>:"/\\|?*#%')
MAX_FILENAME_CHARS = 255
SENSITIVE = "已处理-敏感"
NO_MATCH = "已处理-非敏感"
REVIEW = "需复核"
EXAMPLE_PREFIX = f"【{NO_MATCH}】"
MSG_PREFIX_HINT = f"留空则保持现在的文件名主体；填写自定义前缀时仍会自动加分类，如 {EXAMPLE_PREFIX}自定义前缀"
MSG_PREFIX_CLEANED = "已去掉不能用于文件名的字符"

# Temporary / sidecar names derived from the main destination:
#   warnings: dest.with_suffix(".warnings.json")
#   writing:  Path(dest.parent / f".{dest.name}.writing")
#   tmp:      dest.with_suffix(dest.suffix + ".tmp")
_WRITING_OVERHEAD = 1 + len(".writing")  # ".{name}.writing"
_TMP_OVERHEAD = len(".tmp")
_WARNINGS_SUFFIX = ".warnings.json"


def classified_prefix(label: str, custom: str) -> str:
    """Replace manual status labels saved by earlier desktop versions."""
    for previous in (SENSITIVE, NO_MATCH, REVIEW):
        for marker in (f"[{previous}]", f"【{previous}】"):
            custom = custom.removeprefix(marker).lstrip()
    return f"【{label}】{custom}"


def sanitize_output_prefix(raw: str | None) -> tuple[str, bool]:
    """Strip, drop illegal characters, and trim trailing dots.

    Returns ``(cleaned, removed_illegal)``. An empty result means “no prefix”.
    ``removed_illegal`` is True only when a forbidden or control character was
    dropped, so the GUI can show a short notice without nagging about spaces.
    """
    text = "" if raw is None else str(raw)
    stripped = text.strip()
    kept: list[str] = []
    removed_illegal = False
    for char in stripped:
        if char in ILLEGAL_PREFIX_CHARS or ord(char) < 32 or char == "\x7f":
            removed_illegal = True
            continue
        kept.append(char)
    cleaned = "".join(kept).strip().rstrip(".")
    return cleaned, removed_illegal


def _main_reserved(stem: str, suffix: str, *, partial: bool) -> str:
    marker = "partial-redacted" if partial else "redacted"
    return f"{stem}.{marker}{suffix}"


def _report_reserved(stem: str, *, partial: bool) -> str:
    if partial:
        return f"{stem}.partial-redacted.report.json"
    return f"{stem}.report.json"


def _warnings_reserved(stem: str, suffix: str, *, partial: bool) -> str:
    """Same final name as ``Path(main).with_suffix('.warnings.json')``."""
    marker = "partial-redacted" if partial else "redacted"
    # with_suffix replaces only the last suffix (e.g. .pdf → .warnings.json).
    base = f"{stem}.{marker}"
    return f"{base}{_WARNINGS_SUFFIX}"


def longest_export_reserved_len(stem: str, suffix: str, *, partial: bool) -> int:
    """Longest un-prefixed name among main, report, warnings, .writing, .tmp."""
    main = _main_reserved(stem, suffix, partial=partial)
    lengths = [
        len(main),
        len(_report_reserved(stem, partial=partial)),
        len(main) + _WRITING_OVERHEAD,
        len(main) + _TMP_OVERHEAD,
    ]
    if partial:
        lengths.append(len(_warnings_reserved(stem, suffix, partial=partial)))
    return max(lengths)


def clip_prefix_for_export(stem: str, suffix: str, prefix: str, *, partial: bool = False) -> str:
    """Clip ``prefix`` so every related export name stays ≤ 255 characters."""
    cleaned, _ = sanitize_output_prefix(prefix)
    if not cleaned:
        return ""
    if stem == cleaned or stem.startswith(cleaned + " ") or stem.startswith(cleaned):
        return ""
    longest = longest_export_reserved_len(stem, suffix, partial=partial)
    budget = MAX_FILENAME_CHARS - 1 - longest
    if budget <= 0:
        return ""
    clipped = cleaned[:budget].rstrip(".").strip()
    return clipped


def compose_output_name(
    stem: str,
    reserved_tail: str,
    prefix: str = "",
    *,
    peer_reserved_len: int | None = None,
) -> str:
    """Build a filename: optional prefix + space + stem + infix/suffix.

    ``reserved_tail`` starts with a dot, e.g. ``.redacted.pdf`` or ``.report.json``.
    If the stem already begins with the prefix (or prefix plus a space), the
    prefix is not added again. When the full name would exceed 255 characters,
    only the prefix is shortened; the stem, infix, and suffix stay intact. If
    even a one-character prefix cannot fit, the name is left unprefixed.

    ``peer_reserved_len`` is the longest related name (report / warnings /
    ``.writing`` / ``.tmp``) so one shared prefix budget covers them all.
    """
    reserved = f"{stem}{reserved_tail}"
    cleaned, _ = sanitize_output_prefix(prefix)
    if not cleaned:
        return reserved
    if stem == cleaned or stem.startswith(cleaned + " ") or stem.startswith(cleaned):
        return reserved
    longest = len(reserved) if peer_reserved_len is None else max(len(reserved), peer_reserved_len)
    budget = MAX_FILENAME_CHARS - 1 - longest
    if budget <= 0:
        return reserved
    clipped = cleaned[:budget].rstrip(".").strip()
    if not clipped:
        return reserved
    return f"{clipped} {reserved}"


def _safe_join(outdir: Path, name: str) -> Path:
    """Refuse a name that would escape the output directory; drop the prefix instead."""
    destination = Path(outdir)
    if not name or name != Path(name).name or "/" in name or "\\" in name:
        raise ValueError("output name would leave the output directory")
    dest = destination / name
    if dest.parent != destination:
        raise ValueError("output name would leave the output directory")
    return dest


def destination_for(path: Path, outdir: Path, *, partial: bool = False, prefix: str = "") -> Path:
    stem = path.stem
    suffix = path.suffix
    marker = "partial-redacted" if partial else "redacted"
    peer = longest_export_reserved_len(stem, suffix, partial=partial)
    name = compose_output_name(stem, f".{marker}{suffix}", prefix, peer_reserved_len=peer)
    try:
        return _safe_join(Path(outdir), name)
    except ValueError:
        return _safe_join(Path(outdir), f"{stem}.{marker}{suffix}")


def report_for(path: Path, outdir: Path, *, partial: bool = False, prefix: str = "") -> Path:
    stem = path.stem
    suffix = path.suffix
    tail = ".partial-redacted.report.json" if partial else ".report.json"
    peer = longest_export_reserved_len(stem, suffix, partial=partial)
    name = compose_output_name(stem, tail, prefix, peer_reserved_len=peer)
    try:
        return _safe_join(Path(outdir), name)
    except ValueError:
        return Path(outdir) / f"{stem}{tail}"


def warnings_for(path: Path, outdir: Path, *, partial: bool = True, prefix: str = "") -> Path:
    """Sidecar warnings name; same prefix budget as the main destination."""
    dest = destination_for(path, outdir, partial=partial, prefix=prefix)
    return dest.with_suffix(_WARNINGS_SUFFIX)


def preview_output_name(
    prefix: str,
    *,
    sample_name: str = "示例文件.docx",
    label: str = NO_MATCH,
) -> tuple[str, bool]:
    """Preview the classified export filename and whether the prefix was clipped."""
    sample = Path(sample_name)
    stem = sample.stem
    suffix = sample.suffix
    cleaned, _ = sanitize_output_prefix(prefix)
    full_prefix = classified_prefix(label, cleaned) if cleaned else f"【{label}】"
    clipped = clip_prefix_for_export(stem, suffix, full_prefix)
    was_clipped = bool(full_prefix) and len(clipped) < len(full_prefix)
    peer = longest_export_reserved_len(stem, suffix, partial=False)
    name = compose_output_name(stem, f".redacted{suffix}", full_prefix, peer_reserved_len=peer)
    return name, was_clipped
