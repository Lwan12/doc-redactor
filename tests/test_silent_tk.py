"""Verify silent macOS Tk hooks keep zero popups and zero focus theft."""

from __future__ import annotations

import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from doc_redactor.gui.app import create_root
from tests._silent_tk import get_ns_app_state, get_ns_windows_state, install_silent_tk


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("DOC_REDACTOR_SHOW_TEST_WINDOWS") == "1",
    reason="macOS silent Tk mode only",
)
def test_silent_tk_zero_popup_and_focus_compatibility():
    assert install_silent_tk() is True
    root, _dnd = create_root()
    top: tk.Toplevel | None = None
    try:
        root.geometry("1440x900+0+0")
        root.deiconify()
        entry = ttk.Entry(root)
        entry.pack()
        root.update_idletasks()
        root.update()

        top = tk.Toplevel(root)
        top.geometry("320x200+10+10")
        top.wait_visibility()
        top.update_idletasks()
        top.update()

        app_state = get_ns_app_state()
        assert app_state["activation_policy"] != 0, app_state
        assert app_state["is_active"] is False, app_state

        wins = get_ns_windows_state()
        assert wins, "expected at least one NSWindow"
        for win in wins:
            assert win["alpha"] == 0.0, win
            assert win["ignores_mouse"] is True, win

        assert root.winfo_ismapped() == 1
        assert root.winfo_width() == 1440

        entry.focus_set()
        root.update_idletasks()
        root.update()
        assert root.focus_get() is entry

        entry.focus_force()
        root.update_idletasks()
        root.update()
        assert get_ns_app_state()["is_active"] is False
    finally:
        if top is not None:
            try:
                top.destroy()
            except tk.TclError:
                pass
        try:
            root.destroy()
        except tk.TclError:
            pass
