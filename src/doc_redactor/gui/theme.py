"""ttk clam theme, colours, and fonts. No rounded corners, gradients, or shadows."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from doc_redactor.persist import MSG_OPEN_DIR, MSG_SAVE_FAIL

BG_PAGE = "#fafafb"
BG_SURFACE = "#ffffff"
BG_INSET = "#f7f8f9"
BG_HEAD = "#f1f2f3"
BG_HOVER = "#e7e9eb"
LINE = "#ecedef"
LINE2 = "#e0e2e5"
BD = "#c9ccd1"
INK = "#1f2124"
INK2 = "#62656b"
MUTED = "#6c6c6c"
PLACE = "#9a9da3"
PRIMARY = "#0070dd"
PRIMARY_HOVER = "#005fc0"
OK = "#008035"
OK_BG = "#e8f5ed"
WARN = "#c04700"
WARN_BG = "#fdf1e5"
BAD = "#cb2f39"
BAD_BG = "#fcecec"
HL = "#fff3b0"
HL2 = "#ffd84d"
BG_LOCKED = "#f3f4f6"
LOCKED_FG = "#52565e"
BADGE_BUILTIN_BG = "#eaf2fb"
BADGE_BUILTIN_FG = "#0b5394"
BADGE_WORDLIST_BG = "#eef6ee"
BADGE_WORDLIST_FG = "#1e6b3a"
BADGE_CUSTOM_BG = "#f3eefb"
BADGE_CUSTOM_FG = "#5a3299"
BADGE_WARN_BG = WARN_BG
BADGE_WARN_FG = WARN

SANS_CANDIDATES = (
    "Microsoft YaHei",
    "微软雅黑",
    "Noto Sans CJK SC",
    "Noto Sans CJK SC Regular",
    "WenQuanYi Micro Hei",
    "PingFang SC",
    "Noto Sans",
)
MONO_CANDIDATES = (
    "Consolas",
    "Noto Sans Mono CJK SC",
    "DejaVu Sans Mono",
    "Noto Sans Mono",
    "monospace",
)

MARKERS = "①②③④⑤⑥⑦⑧⑨⑩"


def action_footer(parent) -> tuple[tk.Frame, tk.Frame]:
    """Reserve the bottom-right corner before laying out variable-length hints."""
    foot = tk.Frame(parent, bg=BG_SURFACE, highlightthickness=1, highlightbackground=LINE2)
    foot.pack(side="bottom", fill="x")
    inner = tk.Frame(foot, bg=BG_SURFACE)
    inner.pack(fill="x", padx=12, pady=8)
    actions = tk.Frame(inner, bg=BG_SURFACE)
    actions.pack(side="right", anchor="s", padx=(12, 0))
    info = tk.Frame(inner, bg=BG_SURFACE)
    info.pack(side="left", fill="x", expand=True)
    return info, actions


def pick_family(available: set[str], candidates: tuple[str, ...]) -> str:
    lowered = {name.lower(): name for name in available}
    for name in candidates:
        if name in available:
            return name
        if name.lower() in lowered:
            return lowered[name.lower()]
    return candidates[-1]


def setup_style(root: tk.Tk) -> dict:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    families = set(tkfont.families(root))
    sans = pick_family(families, SANS_CANDIDATES)
    mono = pick_family(families, MONO_CANDIDATES)
    font_ui = tkfont.Font(root=root, family=sans, size=11)
    font_small = tkfont.Font(root=root, family=sans, size=10)
    font_bold = tkfont.Font(root=root, family=sans, size=11, weight="bold")
    font_title = tkfont.Font(root=root, family=sans, size=12, weight="bold")
    font_mono = tkfont.Font(root=root, family=mono, size=10)
    font_mono_big = tkfont.Font(root=root, family=mono, size=15, weight="bold")
    font_link = tkfont.Font(root=root, family=sans, size=10, underline=True)
    root.option_add("*Font", font_ui)
    root.configure(bg=BG_PAGE)

    style.configure("TFrame", background=BG_PAGE)
    style.configure("Surface.TFrame", background=BG_SURFACE)
    style.configure("Inset.TFrame", background=BG_INSET)
    style.configure("TLabel", background=BG_PAGE, foreground=INK, font=font_ui)
    style.configure("Surface.TLabel", background=BG_SURFACE, foreground=INK, font=font_ui)
    style.configure("Muted.TLabel", background=BG_PAGE, foreground=INK2, font=font_small)
    style.configure("Small.TLabel", background=BG_SURFACE, foreground=INK2, font=font_small)
    style.configure("Ok.TLabel", background=BG_PAGE, foreground=OK, font=font_small)
    style.configure("Bad.TLabel", background=BG_PAGE, foreground=BAD, font=font_small)
    style.configure("Warn.TLabel", background=BG_PAGE, foreground=WARN, font=font_small)
    style.configure("TCheckbutton", background=BG_SURFACE, foreground=INK, font=font_ui)
    style.configure("TRadiobutton", background=BG_SURFACE, foreground=INK, font=font_ui)
    style.configure(
        "Mode.TRadiobutton",
        background=BG_PAGE,
        foreground=INK,
        font=font_small,
    )
    style.map(
        "Mode.TRadiobutton",
        background=[("active", BG_PAGE), ("disabled", BG_PAGE)],
        foreground=[("disabled", MUTED)],
    )
    style.configure(
        "TButton",
        background=BG_HEAD,
        foreground=INK,
        font=font_small,
        padding=(10, 4),
        borderwidth=1,
        relief="raised",
    )
    style.map("TButton", background=[("disabled", BG_INSET), ("active", BG_HOVER)])
    style.configure(
        "Link.TButton",
        background=BG_SURFACE,
        foreground=PRIMARY,
        font=font_small,
        padding=(4, 1),
        borderwidth=0,
        relief="flat",
    )
    style.map(
        "Link.TButton",
        background=[("disabled", BG_SURFACE), ("active", BG_INSET)],
        foreground=[("disabled", MUTED), ("active", PRIMARY_HOVER)],
    )
    style.configure(
        "Primary.TButton",
        background=PRIMARY,
        foreground="#ffffff",
        font=font_small,
        padding=(12, 4),
        borderwidth=0,
    )
    style.map(
        "Primary.TButton",
        background=[("disabled", BG_HOVER), ("active", PRIMARY_HOVER)],
        foreground=[("disabled", MUTED), ("active", "#ffffff")],
    )
    style.configure(
        "Treeview",
        background=BG_SURFACE,
        fieldbackground=BG_SURFACE,
        foreground=INK,
        font=font_small,
        rowheight=26,
        borderwidth=0,
    )
    style.configure(
        "Treeview.Heading",
        background=BG_HEAD,
        foreground=INK2,
        font=font_small,
        relief="flat",
        borderwidth=0,
    )
    style.map(
        "Treeview",
        background=[("selected", BG_HOVER)],
        foreground=[("selected", INK)],
    )
    # Result file list: rows are coloured by status; a selected row keeps that
    # colour (only the background marks the selection), #34 次项.
    style.map("Files.Treeview", background=[("selected", BG_HOVER)], foreground=[])
    style.configure("TEntry", fieldbackground=BG_SURFACE, foreground=INK)
    style.configure("TCombobox", fieldbackground=BG_SURFACE, foreground=INK)
    style.configure(
        "Horizontal.TProgressbar",
        troughcolor=BG_HEAD,
        background=INK2,
        borderwidth=1,
        lightcolor=INK2,
        darkcolor=INK2,
    )
    style.configure("TPanedwindow", background=BG_PAGE)
    style.configure("TNotebook", background=BG_PAGE)
    style.configure("TNotebook.Tab", background=BG_HEAD, foreground=INK2, padding=(12, 4), font=font_small)
    style.map("TNotebook.Tab", background=[("selected", BG_SURFACE)], foreground=[("selected", INK)])
    return {
        "sans": sans,
        "mono": mono,
        "ui": font_ui,
        "small": font_small,
        "bold": font_bold,
        "title": font_title,
        "mono_font": font_mono,
        "mono_big": font_mono_big,
        "link": font_link,
    }


def status_style(kind: str) -> tuple[str, str, str]:
    """icon, text, color key."""
    mapping = {
        "pending": ("○", "待处理", INK2),
        "running": ("◔", "处理中", INK),
        "scanned": ("✓", "已扫描", OK),
        "hit": ("✓", "有命中", OK),
        "written": ("✓", "已写出", OK),
        "nohit": ("—", "无命中", MUTED),
        "unlocated": ("⚠", "无法定位", WARN),
        "blocked": ("⚠", "没法检查", WARN),
        "fail": ("✕", "失败", BAD),
        "cancelled": ("⊘", "已取消", WARN),
        "many": ("⚠", "命中偏多", WARN),
        "nowrite": ("✕", "没写出", BAD),
        "skipped": ("✓", "这个文件之前已写出，已跳过", OK),
        # 0 命中：写出时没写，原件也不是脱敏件，不能用「已写出」的绿色（M34-1）。
        # r2-1：不用 ⚠，免得和「没法检查」混；它是提示，不是警告。
        "nohit_unwritten": ("ⓘ", "无命中，未写出", MUTED),
        # 0 命中但删了页眉页脚：文件照样写出（#34 r3 M1）。
        "hf_written": ("✓", "无命中词，已删除页眉页脚并写出", OK),
        "hf_only": ("✓", "无命中词，将删除页眉页脚并写出", OK),
    }
    return mapping.get(kind, ("○", kind, INK2))


def marker_for(index: int) -> str:
    if 0 <= index < len(MARKERS):
        return MARKERS[index]
    return str(index + 1)


def fit_label(parent, text: str, *, bg: str, fg: str, font, justify: str = "left") -> tk.Frame:
    """Wrap text to the parent's width. Pack the returned frame with fill="x".

    ``tk.Message`` uses its width as the wrap width and grows in height to fit,
    so a hint is not cut off and is not broken on a fixed wraplength.
    """
    try:
        parent_w = int(parent.winfo_width())
    except (tk.TclError, ValueError, TypeError):
        parent_w = 0
    initial_w = max(40, parent_w - 4) if parent_w > 40 else 40

    frame = tk.Frame(parent, bg=bg)
    widget = tk.Message(
        frame,
        text=text,
        bg=bg,
        fg=fg,
        font=font,
        justify=justify,
        anchor="center" if justify == "center" else "nw",
        width=initial_w,
        padx=1,
        pady=0,
    )
    widget.pack(fill="x", anchor="center" if justify == "center" else "w")

    sync_job: list[str | None] = [None]
    idle_job: list[str | None] = [None]
    synced = [False]

    def _cancel_sync_job() -> None:
        job = sync_job[0]
        if job is not None:
            sync_job[0] = None
            try:
                frame.after_cancel(job)
            except tk.TclError:
                pass

    def sync(_event=None) -> None:
        try:
            if not frame.winfo_exists() or not widget.winfo_exists():
                return
            width = frame.winfo_width()
            if width <= 2:
                return
            synced[0] = True
            target = max(40, width - 2)
            cur = int(widget.cget("width"))
            if abs(target - cur) > 2:
                widget.configure(width=target)
        except (tk.TclError, ValueError):
            pass

    def _run_idle() -> None:
        idle_job[0] = None
        sync()

    def _run_debounced() -> None:
        sync_job[0] = None
        sync()

    def schedule_sync(_event=None) -> None:
        try:
            if not frame.winfo_exists():
                return
            if not synced[0] and frame.winfo_width() > 2:
                sync()
                return
            _cancel_sync_job()
            sync_job[0] = frame.after(40, _run_debounced)
        except tk.TclError:
            pass

    def on_destroy(event=None) -> None:
        if event is not None and event.widget is not frame:
            return
        _cancel_sync_job()
        job = idle_job[0]
        if job is not None:
            idle_job[0] = None
            try:
                frame.after_cancel(job)
            except tk.TclError:
                pass

    frame.bind("<Configure>", schedule_sync)
    frame.bind("<Destroy>", on_destroy, add="+")
    idle_job[0] = frame.after_idle(_run_idle)
    return frame


def save_failed_banner(parent, app) -> tk.Frame | None:
    """Amber warning strip shown when saving settings failed."""
    if not getattr(app, "save_failed", False):
        return None
    fonts = getattr(app, "fonts", None) or {}
    small_font = fonts.get("small")
    fail = tk.Frame(parent, bg=WARN_BG)
    fail.pack(fill="x")
    row = tk.Frame(fail, bg=WARN_BG)
    row.pack(fill="x", padx=12, pady=6)
    tk.Label(
        row,
        text="⚠ " + MSG_SAVE_FAIL,
        bg=WARN_BG,
        fg=WARN,
        font=small_font,
        anchor="w",
        wraplength=560,
        justify="left",
    ).pack(side="left", fill="x", expand=True)
    export_cmd = getattr(app, "export_rules_dialog", None)
    ttk.Button(
        row,
        text="导出…",
        command=export_cmd if callable(export_cmd) else None,
    ).pack(side="right")
    open_cmd = getattr(app, "open_settings_location", None)
    ttk.Button(
        row,
        text=MSG_OPEN_DIR,
        command=open_cmd if callable(open_cmd) else None,
    ).pack(side="right", padx=6)
    return fail
