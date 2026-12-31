"""Zero-popup, zero-focus-steal macOS Tk silencing for tests and verification scripts.

Pure stdlib ``ctypes`` implementation against ``libobjc.dylib`` and ``AppKit.framework``.
Never imported by production code under ``src/``.
"""

from __future__ import annotations

import ctypes
import os
import sys
import tkinter as tk
from typing import Any

# Keep every CFUNCTYPE callback alive for the lifetime of the process so GC
# never invalidates an Objective-C IMP pointer.
_PINNED_IMPS: list[Any] = []

_INSTALLED = False
_ACTIVE_POLICY: int | None = None
_ORDER_STRATEGY: str | None = None

_NS_POLICY_ACCESSORY = 1
_NS_POLICY_PROHIBITED = 2

# Module-level state populated on install for test inspection helpers.
_RT: dict[str, Any] = {}
_IN_ORDER_HOOK: set[int] = set()
_KEY_SYMS = {
    "Return",
    "Escape",
    "space",
    "Tab",
    "BackSpace",
    "Delete",
    "Home",
    "End",
    "Left",
    "Right",
    "Up",
    "Down",
    "Prior",
    "Next",
}


def _bind_msg_send(addr: int, restype: Any, *argtypes: Any):
    # Use PYFUNCTYPE so the GIL and Python thread state remain intact across
    # objc_msgSend calls that may re-enter Objective-C callbacks (e.g. orderBack:).
    return ctypes.cast(addr, ctypes.PYFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes))


def _load_runtime() -> dict[str, Any]:
    if _RT:
        return _RT
    libobjc = ctypes.CDLL("/usr/lib/libobjc.dylib")
    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")

    libobjc.objc_getClass.argtypes = [ctypes.c_char_p]
    libobjc.objc_getClass.restype = ctypes.c_void_p

    libobjc.sel_registerName.argtypes = [ctypes.c_char_p]
    libobjc.sel_registerName.restype = ctypes.c_void_p

    libobjc.class_getInstanceMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libobjc.class_getInstanceMethod.restype = ctypes.c_void_p

    libobjc.method_getImplementation.argtypes = [ctypes.c_void_p]
    libobjc.method_getImplementation.restype = ctypes.c_void_p

    libobjc.method_setImplementation.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libobjc.method_setImplementation.restype = ctypes.c_void_p

    msg_addr = ctypes.cast(libobjc.objc_msgSend, ctypes.c_void_p).value
    assert msg_addr is not None

    _RT.update(
        {
            "libobjc": libobjc,
            "msg_id": _bind_msg_send(msg_addr, ctypes.c_void_p),
            "msg_bool": _bind_msg_send(msg_addr, ctypes.c_bool),
            "msg_long": _bind_msg_send(msg_addr, ctypes.c_long),
            "msg_ulong": _bind_msg_send(msg_addr, ctypes.c_ulong),
            "msg_double": _bind_msg_send(msg_addr, ctypes.c_double),
            "msg_set_long": _bind_msg_send(msg_addr, ctypes.c_bool, ctypes.c_long),
            "msg_set_double": _bind_msg_send(msg_addr, None, ctypes.c_double),
            "msg_set_bool": _bind_msg_send(msg_addr, None, ctypes.c_bool),
            "msg_id_ulong": _bind_msg_send(msg_addr, ctypes.c_void_p, ctypes.c_ulong),
            "msg_void_id": _bind_msg_send(msg_addr, None, ctypes.c_void_p),
            "msg_void": _bind_msg_send(msg_addr, None),
            "sel_shared": libobjc.sel_registerName(b"sharedApplication"),
            "sel_set_policy": libobjc.sel_registerName(b"setActivationPolicy:"),
            "sel_get_policy": libobjc.sel_registerName(b"activationPolicy"),
            "sel_is_active": libobjc.sel_registerName(b"isActive"),
            "sel_activate_ign": libobjc.sel_registerName(b"activateIgnoringOtherApps:"),
            "sel_activate": libobjc.sel_registerName(b"activate"),
            "sel_windows": libobjc.sel_registerName(b"windows"),
            "sel_count": libobjc.sel_registerName(b"count"),
            "sel_object_at": libobjc.sel_registerName(b"objectAtIndex:"),
            "sel_set_alpha": libobjc.sel_registerName(b"setAlphaValue:"),
            "sel_get_alpha": libobjc.sel_registerName(b"alphaValue"),
            "sel_set_ignore_mouse": libobjc.sel_registerName(b"setIgnoresMouseEvents:"),
            "sel_get_ignore_mouse": libobjc.sel_registerName(b"ignoresMouseEvents"),
            "sel_order_back": libobjc.sel_registerName(b"orderBack:"),
            "sel_make_key_front": libobjc.sel_registerName(b"makeKeyAndOrderFront:"),
            "sel_order_front": libobjc.sel_registerName(b"orderFront:"),
            "sel_order_front_reg": libobjc.sel_registerName(b"orderFrontRegardless"),
            "sel_is_visible": libobjc.sel_registerName(b"isVisible"),
            "sel_window_number": libobjc.sel_registerName(b"windowNumber"),
        }
    )
    return _RT


def _get_ns_app() -> int:
    rt = _load_runtime()
    cls = rt["libobjc"].objc_getClass(b"NSApplication")
    return int(rt["msg_id"](cls, rt["sel_shared"]) or 0)


def _iter_ns_windows() -> list[int]:
    rt = _load_runtime()
    ns_app = _get_ns_app()
    if not ns_app:
        return []
    wins = rt["msg_id"](ns_app, rt["sel_windows"])
    if not wins:
        return []
    count = int(rt["msg_ulong"](wins, rt["sel_count"]) or 0)
    out: list[int] = []
    for i in range(count):
        win = rt["msg_id_ulong"](wins, rt["sel_object_at"], i)
        if win:
            out.append(int(win))
    return out


def _silence_one_ns_window(win: int) -> None:
    if not win:
        return
    rt = _load_runtime()
    rt["msg_set_double"](win, rt["sel_set_alpha"], 0.0)
    rt["msg_set_bool"](win, rt["sel_set_ignore_mouse"], True)


def _silence_ns_windows() -> None:
    if sys.platform != "darwin":
        return
    for win in _iter_ns_windows():
        _silence_one_ns_window(win)


def get_ns_app_state() -> dict[str, Any]:
    """Return current NSApplication policy and active flag for tests."""
    rt = _load_runtime()
    ns_app = _get_ns_app()
    return {
        "activation_policy": int(rt["msg_long"](ns_app, rt["sel_get_policy"])),
        "is_active": bool(rt["msg_bool"](ns_app, rt["sel_is_active"])),
        "installed_policy": _ACTIVE_POLICY,
        "order_strategy": _ORDER_STRATEGY,
    }


def get_ns_windows_state() -> list[dict[str, Any]]:
    """Return alpha/click-through/visibility state for every NSWindow."""
    rt = _load_runtime()
    rows: list[dict[str, Any]] = []
    for win in _iter_ns_windows():
        rows.append(
            {
                "ptr": win,
                "alpha": float(rt["msg_double"](win, rt["sel_get_alpha"])),
                "ignores_mouse": bool(rt["msg_bool"](win, rt["sel_get_ignore_mouse"])),
                "is_visible": bool(rt["msg_bool"](win, rt["sel_is_visible"])),
            }
        )
    return rows


def _install_objc_swizzles(*, use_orig_then_back: bool) -> None:
    global _ACTIVE_POLICY, _ORDER_STRATEGY
    rt = _load_runtime()
    libobjc = rt["libobjc"]
    msg_addr = ctypes.cast(libobjc.objc_msgSend, ctypes.c_void_p).value
    assert msg_addr is not None

    ns_app_cls = libobjc.objc_getClass(b"NSApplication")
    ns_win_cls = libobjc.objc_getClass(b"NSWindow")
    # IMPORTANT: Do NOT call [NSApplication sharedApplication] before Tk creates
    # its TKApplication subclass, or TKApplication-only selectors like
    # -[NSApplication macOSVersion] will be missing and Tk 9.1 will abort.
    # Instead, swizzle on the NSApplication/NSWindow base classes directly so
    # TKApplication inherits every hook automatically.

    # Clamp any activation policy change (including Tk's Regular=0) to Prohibited (2),
    # falling back to Accessory (1) if AppKit rejects Prohibited.
    policy_cb_type = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)
    m_policy = libobjc.class_getInstanceMethod(ns_app_cls, rt["sel_set_policy"])
    orig_policy_addr = libobjc.method_getImplementation(m_policy) if m_policy else None
    orig_set_policy = ctypes.cast(orig_policy_addr, policy_cb_type) if orig_policy_addr else None

    def _clamped_set_policy(self_ptr, cmd_ptr, _policy):
        global _ACTIVE_POLICY
        if orig_set_policy is None:
            return True
        if orig_set_policy(self_ptr, cmd_ptr, _NS_POLICY_PROHIBITED):
            _ACTIVE_POLICY = _NS_POLICY_PROHIBITED
            return True
        ok = bool(orig_set_policy(self_ptr, cmd_ptr, _NS_POLICY_ACCESSORY))
        _ACTIVE_POLICY = _NS_POLICY_ACCESSORY
        return ok

    policy_imp = policy_cb_type(_clamped_set_policy)
    _PINNED_IMPS.append(policy_imp)
    if m_policy:
        libobjc.method_setImplementation(m_policy, ctypes.cast(policy_imp, ctypes.c_void_p))

    # Also ensure the policy is clamped even if Tk relies on default Regular (0)
    # without calling setActivationPolicy: explicitly during finishLaunching.
    m_finish = libobjc.class_getInstanceMethod(ns_app_cls, libobjc.sel_registerName(b"finishLaunching"))
    if m_finish:
        finish_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
        orig_finish_addr = libobjc.method_getImplementation(m_finish)
        orig_finish = ctypes.cast(orig_finish_addr, finish_cb_type) if orig_finish_addr else None

        def _silent_finish_launching(self_ptr, cmd_ptr):
            rt["msg_set_long"](int(self_ptr), rt["sel_set_policy"], _NS_POLICY_PROHIBITED)
            if orig_finish is not None:
                orig_finish(self_ptr, cmd_ptr)
            rt["msg_set_long"](int(self_ptr), rt["sel_set_policy"], _NS_POLICY_PROHIBITED)

        finish_imp = finish_cb_type(_silent_finish_launching)
        _PINNED_IMPS.append(finish_imp)
        libobjc.method_setImplementation(m_finish, ctypes.cast(finish_imp, ctypes.c_void_p))

    # Block foreground app activation.
    act_ign_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)

    def _noop_activate_ign(_self, _cmd, _flag):
        return None

    act_ign_imp = act_ign_cb_type(_noop_activate_ign)
    _PINNED_IMPS.append(act_ign_imp)
    m_act_ign = libobjc.class_getInstanceMethod(ns_app_cls, rt["sel_activate_ign"])
    if m_act_ign:
        libobjc.method_setImplementation(m_act_ign, ctypes.cast(act_ign_imp, ctypes.c_void_p))

    m_act = libobjc.class_getInstanceMethod(ns_app_cls, rt["sel_activate"])
    if m_act:
        act_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

        def _noop_activate(_self, _cmd):
            return None

        act_imp = act_cb_type(_noop_activate)
        _PINNED_IMPS.append(act_imp)
        libobjc.method_setImplementation(m_act, ctypes.cast(act_imp, ctypes.c_void_p))

    # Swizzle NSWindow ordering methods so windows stay alpha=0, click-through, and never
    # order front. Calling orderBack: inside AppKit ordering or Toplevel init triggers
    # Tk 9.1 / macOS GIL and reentrancy crashes, so we suppress front-ordering directly.
    _ORDER_STRATEGY = "orig+suppress" if use_orig_then_back else "suppressOrderFront"

    win_id_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    win_void_cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

    for sel_key in ("sel_make_key_front", "sel_order_front"):
        method = libobjc.class_getInstanceMethod(ns_win_cls, rt[sel_key])
        if not method:
            continue
        orig_addr = libobjc.method_getImplementation(method)
        orig_fn = ctypes.cast(orig_addr, win_id_cb_type) if (use_orig_then_back and orig_addr) else None

        def _make_id_hook(orig=orig_fn):
            def _hook(self_ptr, cmd_ptr, sender_ptr):
                ptr = int(self_ptr or 0)
                if not ptr or ptr in _IN_ORDER_HOOK:
                    return
                _IN_ORDER_HOOK.add(ptr)
                try:
                    _silence_one_ns_window(ptr)
                    if orig is not None:
                        orig(self_ptr, cmd_ptr, sender_ptr)
                finally:
                    _IN_ORDER_HOOK.discard(ptr)

            return _hook

        imp = win_id_cb_type(_make_id_hook())
        _PINNED_IMPS.append(imp)
        libobjc.method_setImplementation(method, ctypes.cast(imp, ctypes.c_void_p))

    m_reg = libobjc.class_getInstanceMethod(ns_win_cls, rt["sel_order_front_reg"])
    if m_reg:
        orig_addr = libobjc.method_getImplementation(m_reg)
        orig_reg = ctypes.cast(orig_addr, win_void_cb_type) if (use_orig_then_back and orig_addr) else None

        def _hook_reg(self_ptr, cmd_ptr):
            ptr = int(self_ptr or 0)
            if not ptr or ptr in _IN_ORDER_HOOK:
                return
            _IN_ORDER_HOOK.add(ptr)
            try:
                _silence_one_ns_window(ptr)
                if orig_reg is not None:
                    orig_reg(self_ptr, cmd_ptr)
            finally:
                _IN_ORDER_HOOK.discard(ptr)

        imp_reg = win_void_cb_type(_hook_reg)
        _PINNED_IMPS.append(imp_reg)
        libobjc.method_setImplementation(m_reg, ctypes.cast(imp_reg, ctypes.c_void_p))


def _set_tk_alpha(win: tk.Misc) -> None:
    try:
        win.attributes("-alpha", 0.0)
    except Exception:
        pass


_KEY_MODIFIERS = frozenset({"Shift", "Control", "Alt", "Meta", "Command", "Option", "Mod1", "Mod2", "Lock"})


def _parse_key_event(sequence: str) -> tuple[str, str] | None:
    if not sequence or sequence.startswith("<<") or not (sequence.startswith("<") and sequence.endswith(">")):
        return None
    inner = sequence[1:-1].strip()
    parts = inner.split("-")
    if not parts:
        return None
    # Reject mouse/window events like <Button-1>, <Double-Button-1>, <B1-Motion>.
    mods = parts[:-1]
    tail = parts[-1]
    if "KeyRelease" in mods or tail == "KeyRelease":
        return sequence, ("" if tail == "KeyRelease" else tail)
    if "KeyPress" in mods or "Key" in mods or tail in {"KeyPress", "Key"}:
        return sequence, ("" if tail in {"KeyPress", "Key"} else tail)
    if mods and not all(m in _KEY_MODIFIERS for m in mods):
        return None
    if tail in _KEY_SYMS or (len(tail) == 1 and tail.isalpha()):
        return sequence, tail
    return None


def _dispatch_key_bindings(widget: tk.Misc, sequence: str, keysym: str, kw: dict[str, Any]) -> None:
    """Invoke matching Tk bindings directly when macOS drops synthetic key events on inactive windows."""
    candidates = [sequence]
    if not sequence.startswith("<KeyPress") and not sequence.startswith("<KeyRelease"):
        candidates.append(f"<KeyPress-{keysym}>")
        candidates.append("<KeyPress>")
    elif sequence.startswith("<KeyPress-"):
        candidates.append("<KeyPress>")
    elif sequence.startswith("<KeyRelease-"):
        candidates.append("<KeyRelease>")

    if keysym == "space":
        char_tok = "{ }"
    elif keysym == "Return":
        char_tok = "\\r"
    elif keysym == "Escape":
        char_tok = "\\x1b"
    elif len(keysym) == 1:
        char_tok = keysym
    else:
        char_tok = "{}"

    subs = {
        "%#": "0",
        "%b": "0",
        "%f": "0",
        "%h": "0",
        "%k": "0",
        "%s": str(kw.get("state", 0)),
        "%t": "0",
        "%w": "0",
        "%x": str(kw.get("x", 0)),
        "%y": str(kw.get("y", 0)),
        "%A": char_tok,
        "%E": "1",
        "%K": keysym or "??",
        "%N": "0",
        "%W": str(widget),
        "%T": "3" if "KeyRelease" in sequence else "2",
        "%X": str(kw.get("rootx", 0)),
        "%Y": str(kw.get("rooty", 0)),
        "%D": "0",
    }
    try:
        tags = list(widget.bindtags())
    except tk.TclError:
        return
    for tag in tags:
        script = ""
        for cand in candidates:
            try:
                script = widget.tk.call("bind", tag, cand)
            except tk.TclError:
                continue
            if script:
                break
        if not script:
            continue
        rendered = str(script)
        for token, val in subs.items():
            rendered = rendered.replace(token, val)
        try:
            res = widget.tk.eval(rendered)
        except tk.TclError:
            return
        if res == "break":
            return


def _install_tk_wrappers() -> None:
    orig_tk_init = tk.Tk.__init__
    orig_toplevel_init = tk.Toplevel.__init__
    orig_wm_deiconify = tk.Wm.wm_deiconify
    orig_focus_force = tk.Misc.focus_force
    orig_focus_get = tk.Misc.focus_get
    orig_event_generate = tk.Misc.event_generate

    def _silent_tk_init(self, *args, **kwargs):
        orig_tk_init(self, *args, **kwargs)
        rt = _load_runtime()
        ns_app = _get_ns_app()
        if ns_app:
            rt["msg_set_long"](ns_app, rt["sel_set_policy"], _NS_POLICY_PROHIBITED)
        _set_tk_alpha(self)
        _silence_ns_windows()

    def _silent_toplevel_init(self, *args, **kwargs):
        orig_toplevel_init(self, *args, **kwargs)
        _set_tk_alpha(self)
        _silence_ns_windows()

    def _silent_wm_deiconify(self):
        _set_tk_alpha(self)
        res = orig_wm_deiconify(self)
        _set_tk_alpha(self)
        _silence_ns_windows()
        return res

    def _silent_focus_force(self):
        return self.focus_set()

    def _silent_focus_get(self):
        cur = orig_focus_get(self)
        if cur is not None:
            return cur
        try:
            last = self.focus_lastfor()
        except (tk.TclError, KeyError):
            return None
        if last is None:
            return None
        try:
            return last if last.winfo_exists() else None
        except (tk.TclError, KeyError):
            return None

    def _silent_event_generate(self, sequence, **kw):
        res = orig_event_generate(self, sequence, **kw)
        parsed = _parse_key_event(sequence) if isinstance(sequence, str) else None
        if parsed is not None:
            # On macOS Tk 9.1, synthetic key events are silently dropped while
            # [NSApp isActive] is False; dispatch matching Tk bindings directly.
            try:
                if orig_focus_get(self) is None:
                    _dispatch_key_bindings(self, parsed[0], parsed[1], kw)
            except tk.TclError:
                pass
        return res

    tk.Tk.__init__ = _silent_tk_init  # type: ignore[method-assign]
    tk.Toplevel.__init__ = _silent_toplevel_init  # type: ignore[method-assign]
    tk.Wm.wm_deiconify = _silent_wm_deiconify  # type: ignore[method-assign]
    tk.Wm.deiconify = _silent_wm_deiconify  # type: ignore[method-assign]
    tk.Misc.focus_force = _silent_focus_force  # type: ignore[method-assign]
    tk.Misc.focus_get = _silent_focus_get  # type: ignore[method-assign]
    tk.Misc.event_generate = _silent_event_generate  # type: ignore[method-assign]


def install_silent_tk(*, use_orig_then_back: bool = False) -> bool:
    """Install macOS silent Tk hooks before any ``tk.Tk()`` is constructed.

    Idempotent. Returns ``False`` on non-macOS platforms or when
    ``DOC_REDACTOR_SHOW_TEST_WINDOWS=1`` is set.
    """
    global _INSTALLED
    if sys.platform != "darwin":
        return False
    if os.environ.get("DOC_REDACTOR_SHOW_TEST_WINDOWS") == "1":
        return False
    if _INSTALLED:
        return True
    _install_objc_swizzles(use_orig_then_back=use_orig_then_back)
    _install_tk_wrappers()
    _INSTALLED = True
    return True
