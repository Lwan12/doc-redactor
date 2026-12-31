"""Wizard step bar. Visited steps are Labels with a click binding."""

from __future__ import annotations

import tkinter as tk

from doc_redactor.backpath import STEP_NAMES, step_clickable, step_tip
from doc_redactor.gui.theme import BG_SURFACE, INK, INK2, PLACE

HOVER_INTENT_MS = 240


class StepBar:
    def __init__(self, parent, app) -> None:
        self.app = app
        self.frame = tk.Frame(parent, bg=BG_SURFACE)
        self._labels: list[tk.Label] = []
        self._tip_job: str | None = None
        self._tip_owner: tk.Misc | None = None
        self.frame.bind("<Destroy>", lambda _event: self._cancel_tip_job(), add="+")
        self.build()

    def _cancel_tip_job(self) -> None:
        job = self._tip_job
        owner = self._tip_owner
        self._tip_job = None
        self._tip_owner = None
        if job is None:
            return
        for target in (owner, self.frame, getattr(self.app, "root", None)):
            if target is None:
                continue
            try:
                target.after_cancel(job)
                return
            except tk.TclError:
                continue

    def build(self) -> None:
        self.hide_tip(force=True)
        for child in self.frame.winfo_children():
            child.destroy()
        self._labels = []
        self._tips: list[str] = []
        app = self.app
        current = app.current_step()
        reached = app.reached
        running = app.running
        fonts = app.fonts
        on_result = app.screen == "result"
        written = app.written
        for index, name in enumerate(STEP_NAMES):
            clickable = step_clickable(target=index, current=current, reached=reached, running=running)
            tip = step_tip(on_result=on_result, written=written, target=index)
            if index == current:
                font = fonts["bold"]
                color = INK
                text = f"● {index + 1} {name}"
            elif index < current and clickable:
                font = fonts["link"]
                color = INK
                text = f"✓ {index + 1} {name}"
            else:
                font = fonts["small"]
                color = INK2
                text = f"{index + 1} {name}"
            label = tk.Label(
                self.frame,
                text=text,
                bg=BG_SURFACE,
                fg=color,
                font=font,
                cursor="hand2" if clickable else "",
            )
            label.pack(side="left")
            self._labels.append(label)
            self._tips.append(tip)
            if clickable:
                label.bind("<Button-1>", lambda _event, step=index: app.on_step(step))
                label.bind("<Enter>", lambda _event, widget=label, text=tip: self.show_tip(widget, text))
                label.bind("<Leave>", lambda _event: self.hide_tip())
            if index < len(STEP_NAMES) - 1:
                tk.Label(self.frame, text=" › ", bg=BG_SURFACE, fg=PLACE, font=fonts["small"]).pack(side="left")
        pinned = getattr(app, "pin_step_tip", None)
        if pinned is not None and 0 <= pinned < len(self._labels):
            self.show_tip(self._labels[pinned], self._tips[pinned], pinned=True)

    def show_tip(self, widget, text: str, *, pinned: bool = False) -> None:
        self._cancel_tip_job()
        if not getattr(self.app, "shoot", False) and not pinned:
            try:
                if not widget.winfo_exists():
                    return
                self._tip_owner = widget
                self._tip_job = widget.after(
                    HOVER_INTENT_MS,
                    lambda w=widget, t=text: self._open_tip(w, t, pinned=False),
                )
            except tk.TclError:
                self._tip_job = None
                self._tip_owner = None
            return
        self._open_tip(widget, text, pinned=pinned)

    def _open_tip(self, widget, text: str, *, pinned: bool = False) -> None:
        self._tip_job = None
        self._tip_owner = None
        self.hide_tip(force=True)
        try:
            if not widget.winfo_exists():
                return
            tip = tk.Toplevel(widget)
            tip.withdraw()
        except tk.TclError:
            return
        tip.overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(
            tip,
            text=text,
            bg="#1f2124",
            fg="#ffffff",
            font=self.app.fonts["small"],
            padx=8,
            pady=4,
        ).pack()

        def place() -> None:
            try:
                if not tip.winfo_exists() or not widget.winfo_exists():
                    return
                tip.update_idletasks()
                tip_w = tip.winfo_reqwidth()
                tip_h = tip.winfo_reqheight()
                screen_w = max(1, widget.winfo_screenwidth())
                screen_h = max(1, widget.winfo_screenheight())
                x = widget.winfo_rootx()
                y = widget.winfo_rooty() + widget.winfo_height() + 2
                if y + tip_h > screen_h - 4:
                    y = widget.winfo_rooty() - tip_h - 2
                x = max(4, min(x, max(4, screen_w - tip_w - 4)))
                y = max(4, min(y, max(4, screen_h - tip_h - 4)))
                tip.geometry(f"+{x}+{y}")
                tip.deiconify()
            except tk.TclError:
                return

        place()
        tip.after_idle(place)
        self.app._step_tip = tip
        self.app._step_tip_pinned = pinned

    def hide_tip(self, *, force: bool = False) -> None:
        self._cancel_tip_job()
        if (
            not force
            and getattr(self.app, "_step_tip_pinned", False)
            and getattr(self.app, "pin_step_tip", None) is not None
        ):
            return
        tip = getattr(self.app, "_step_tip", None)
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass
            self.app._step_tip = None
        if force:
            self.app._step_tip_pinned = False
