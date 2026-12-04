"""Single naming formula for redacted files and automatic sidecars.

GUI and CLI both call these helpers. A custom prefix is optional; the
existing ``.redacted`` / ``.partial-redacted`` infixes stay in place.
"""

from __future__ import annotations

from pathlib import Path

# Windows reserved filename characters, plus SharePoint-hostile # and %.
# Brackets are kept so an example such as [已处理-非敏感] stays intact.
ILLEGAL_PREFIX_CHARS = frozenset('<>:"/\\|?*#%')
MAX_FILENAME_CHARS = 255
EXAMPLE_PREFIX = "[已处理-非敏感]"
MSG_PREFIX_HINT = "留空则保持现在的文件名。例如：[已处理-非敏感]"
MSG_PREFIX_CLEANED = "已去掉不能用于文件名的字符"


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


def compose_output_name(stem: str, reserved_tail: str, prefix: str = "") -> str:
    """Build a filename: optional prefix + space + stem + infix/suffix.

    ``reserved_tail`` starts with a dot, e.g. ``.redacted.pdf`` or ``.report.json``.
    If the stem already begins with the prefix (or prefix plus a space), the
    prefix is not added again. When the full name would exceed 255 characters,
    only the prefix is shortened; the stem, infix, and suffix stay intact. If
    even a one-character prefix cannot fit, the name is left unprefixed.
    """
    reserved = f"{stem}{reserved_tail}"
    cleaned, _ = sanitize_output_prefix(prefix)
    if not cleaned:
        return reserved
    if stem == cleaned or stem.startswith(cleaned + " ") or stem.startswith(cleaned):
        return reserved
    budget = MAX_FILENAME_CHARS - 1 - len(reserved)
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
    marker = "partial-redacted" if partial else "redacted"
    name = compose_output_name(path.stem, f".{marker}{path.suffix}", prefix)
    try:
        return _safe_join(Path(outdir), name)
    except ValueError:
        return _safe_join(Path(outdir), f"{path.stem}.{marker}{path.suffix}")


def report_for(path: Path, outdir: Path, *, partial: bool = False, prefix: str = "") -> Path:
    tail = ".partial-redacted.report.json" if partial else ".report.json"
    name = compose_output_name(path.stem, tail, prefix)
    try:
        return _safe_join(Path(outdir), name)
    except ValueError:
        return Path(outdir) / f"{path.stem}{tail}"
