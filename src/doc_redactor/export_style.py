"""Scope the desktop and CLI export style to the current write operation."""

from contextlib import contextmanager
from contextvars import ContextVar

_certificate = ContextVar("certificate_export", default=False)


@contextmanager
def certificate_export():
    """Keep direct library calls compatible with their original output format."""
    token = _certificate.set(True)
    try:
        yield
    finally:
        _certificate.reset(token)


def is_certificate_export() -> bool:
    return _certificate.get()


def pdf_fill() -> tuple[int, int, int]:
    return (1, 1, 1) if is_certificate_export() else (0, 0, 0)
