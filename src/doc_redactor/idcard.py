"""Mainland China ID number matching. Offline, no network.

18-digit numbers follow GB 11643-1999 checksum (X/x accepted). Interior
whitespace is ignored for the check so a scanned line break still matches.
15-digit legacy numbers have no checksum and are matched only when asked.
"""

from __future__ import annotations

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


def is_id15(text: str) -> bool:
    compact = compact_id(text)
    return len(compact) == 15 and compact.isdigit()


def valid_id18_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _ID18_RE.finditer(text or ""):
        if is_valid_id18(match.group(0)):
            spans.append((match.start(), match.end()))
    return spans


def _inside_valid_18(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start >= left and end <= right for left, right in spans)


def filter_id_hits(hits: list[Hit], text: str) -> list[Hit]:
    """Keep 18-digit hits with a valid checksum; drop 15-digit spans inside a valid 18."""
    spans = valid_id18_spans(text)
    kept: list[Hit] = []
    for hit in hits:
        if hit.category == ID18_NAME:
            if is_valid_id18(hit.text):
                kept.append(hit)
            continue
        if hit.category == ID15_NAME:
            if is_id15(hit.text) and not _inside_valid_18(hit.start, hit.end, spans):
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
