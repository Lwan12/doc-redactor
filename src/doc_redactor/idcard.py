"""Mainland China ID number matching. Offline, no network.

18-digit numbers follow GB 11643-1999 checksum (X/x accepted). Interior
whitespace is ignored for the check so a scanned line break still matches.
15-digit legacy numbers have no checksum and are matched only when asked.

A valid 18-digit number may also sit inside a longer digit string (for
example a qualification or certificate code). Those are found by a
checksum-validated sliding window, not by loosening the standalone regex.
"""

from __future__ import annotations

import datetime

import regex as re

from doc_redactor.engine import Hit

ID18_NAME = "身份证号"
ID15_NAME = "15 位旧身份证号"
ID_PLACEHOLDER = "[ID NUMBER]"

# 17-digit body weights and the check-character table in GB 11643-1999.
_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CHECK = "10X98765432"

# Optional interior whitespace (space, tab, CR, LF) between digits.
ID18_PATTERN = r"(?<![\dXx])(?:[0-9][\t\n\r ]*){17}[0-9Xx](?![\dXx])"
ID15_PATTERN = r"(?<![\dXx])(?:[0-9][\t\n\r ]*){14}[0-9](?![\dXx])"

_ID18_RE = re.compile(ID18_PATTERN)
_ID15_RE = re.compile(ID15_PATTERN)

# Characters that may sit between digits of one number without starting a new run.
_RUN_SKIP = set(" \t\n\r-_.\u3000\u2013\u2014\uff0d\uff0e")
_RUN_CAND_RE = re.compile(
    r"[0-9\uff10-\uff19][0-9\uff10-\uff19Xx\uff38\uff58 \t\n\r\-_.\u3000\u2013\u2014\uff0d\uff0e]{16,}[0-9\uff10-\uff19Xx\uff38\uff58]"
)


def _normalize_digit(ch: str) -> str | None:
    if ch.isdigit() or ch in "Xx":
        return ch
    if "\uff10" <= ch <= "\uff19":
        return chr(ord(ch) - 0xFF10 + ord("0"))
    if ch in "\uff38\uff58":  # fullwidth X/x
        return "X"
    return None


def compact_id(text: str) -> str:
    """Drop interior whitespace; keep digits and a trailing X."""
    return "".join(ch for ch in (text or "") if not ch.isspace())


def checksum_char(body17: str) -> str:
    total = sum(int(ch) * weight for ch, weight in zip(body17, _WEIGHTS))
    return _CHECK[total % 11]


def is_valid_id18(text: str) -> bool:
    compact = compact_id(text)
    if len(compact) != 18:
        return False
    body, last = compact[:17], compact[17]
    if not body.isdigit():
        return False
    expected = checksum_char(body)
    return last.upper() == expected


def is_plausible_id18(text: str) -> bool:
    """Checksum plus a real calendar date in positions 7–14 (YYYYMMDD)."""
    if not is_valid_id18(text):
        return False
    compact = compact_id(text)
    try:
        year, month, day = int(compact[6:10]), int(compact[10:12]), int(compact[12:14])
        datetime.date(year, month, day)
    except ValueError:
        return False
    return 1900 <= year <= 2099


def is_id15(text: str) -> bool:
    compact = compact_id(text)
    return len(compact) == 15 and compact.isdigit()


def _digit_runs(text: str) -> list[list[tuple[int, str]]]:
    """Runs of digits/X, allowing hyphens and spaces inside a run."""
    runs: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    for index, raw in enumerate(text or ""):
        if raw in _RUN_SKIP:
            continue
        digit = _normalize_digit(raw)
        if digit is not None:
            current.append((index, digit))
            continue
        if current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def _sliding_id18_spans(text: str) -> list[tuple[int, int]]:
    """Checksum-valid 18-digit windows inside longer digit runs."""
    if not text or len(text) < 18:
        return []
    spans: list[tuple[int, int]] = []
    for match in _RUN_CAND_RE.finditer(text):
        base = match.start()
        run: list[tuple[int, str]] = []
        for offset, raw in enumerate(match.group(0)):
            if raw in _RUN_SKIP:
                continue
            digit = _normalize_digit(raw)
            if digit is not None:
                run.append((base + offset, digit))
        if len(run) < 18:
            continue
        chars = "".join(ch for _i, ch in run)
        index = 0
        while index + 18 <= len(run):
            window = chars[index : index + 18]
            if is_plausible_id18(window):
                start = run[index][0]
                end = run[index + 17][0] + 1
                spans.append((start, end))
                index += 18
            else:
                index += 1
    return spans


def valid_id18_spans(text: str) -> list[tuple[int, int]]:
    if not text or len(text) < 18 or not _RUN_CAND_RE.search(text):
        return []
    spans = []
    seen: set[tuple[int, int]] = set()
    for match in _ID18_RE.finditer(text):
        if is_valid_id18(match.group(0)):
            item = (match.start(), match.end())
            if item not in seen:
                seen.add(item)
                spans.append(item)
    for start, end in _sliding_id18_spans(text):
        if any(start >= left and end <= right for left, right in spans):
            continue
        # Prefer the tighter 18-digit window when it sits inside a looser regex span
        # already recorded; otherwise add it (embedded in a longer code).
        if (start, end) not in seen:
            seen.add((start, end))
            spans.append((start, end))
    spans.sort()
    return spans


def _inside_valid_18(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start >= left and end <= right for left, right in spans)


def merge_missing_id18(
    hits: list[Hit], text: str, spans: list[tuple[int, int]] | None = None
) -> list[Hit]:
    """Add missed ID spans while keeping longer matches from other rules."""
    if spans is None:
        spans = valid_id18_spans(text)
    if not spans:
        return sorted(hits, key=lambda item: item.start)
    kept = list(hits)
    for start, end in spans:
        overlapping = [hit for hit in kept if hit.start < end and start < hit.end]
        if any(hit.category == ID18_NAME or hit.end - hit.start >= end - start for hit in overlapping):
            continue
        kept = [hit for hit in kept if hit not in overlapping]
        kept.append(Hit(start=start, end=end, category=ID18_NAME, text=text[start:end]))
    kept.sort(key=lambda item: item.start)
    return kept


def filter_id_hits(
    hits: list[Hit], text: str, spans: list[tuple[int, int]] | None = None
) -> list[Hit]:
    """Keep 18-digit hits with a valid checksum; drop 15-digit spans inside a valid 18."""
    if not hits:
        return []
    if spans is None and any(hit.category == ID15_NAME for hit in hits):
        spans = valid_id18_spans(text)
    valid_spans = spans or []
    kept: list[Hit] = []
    for hit in hits:
        if hit.category == ID18_NAME:
            if is_valid_id18(hit.text):
                kept.append(hit)
            continue
        if hit.category == ID15_NAME:
            if is_id15(hit.text) and not _inside_valid_18(hit.start, hit.end, valid_spans):
                kept.append(hit)
            continue
        kept.append(hit)
    return kept


def find_id_hits(text: str, *, include_18: bool = True, include_15: bool = False) -> list[Hit]:
    """Direct finder used by tests; the engine path uses pattern + filter_id_hits."""
    if not text:
        return []
    found: list[Hit] = []
    spans = valid_id18_spans(text) if include_18 or include_15 else []
    if include_18:
        for start, end in spans:
            found.append(Hit(start=start, end=end, category=ID18_NAME, text=text[start:end]))
    if include_15:
        for match in _ID15_RE.finditer(text):
            start, end = match.start(), match.end()
            if is_id15(match.group(0)) and not _inside_valid_18(start, end, spans):
                found.append(Hit(start=start, end=end, category=ID15_NAME, text=match.group(0)))
    found.sort(key=lambda item: item.start)
    return found
