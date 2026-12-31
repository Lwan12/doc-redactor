"""Pytest configuration: keep macOS Tk test windows completely silent."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def pytest_configure(config) -> None:
    if sys.platform == "darwin" and os.environ.get("DOC_REDACTOR_SHOW_TEST_WINDOWS") != "1":
        repo_root = str(Path(__file__).resolve().parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from tests._silent_tk import install_silent_tk

        install_silent_tk()
