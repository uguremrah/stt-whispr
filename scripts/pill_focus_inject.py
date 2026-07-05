"""Prove the overlay pill does NOT steal focus, so injection still succeeds (Phase 3, CRITICAL).

The product-breaking failure mode (Phase 3 brief): if the always-on-top pill ever took
activation, it would change the foreground window and the D10 focus guard would correctly
ABORT every injection. This script proves it does not, end-to-end:

  1. Launch Notepad and force it to the foreground (the app being dictated into).
  2. Show the Pill in RECORDING (WindowStaysOnTop, visible) -- the exact moment recording
     would start -- and pump the Qt event loop so it actually maps + paints.
  3. Assert the foreground window is STILL Notepad while the pill is visible (no theft).
  4. Run the REAL inject.py clipboard-paste path with focus_hwnd_at_start = Notepad and
     assert result.injected is True and the text round-trips via WM_GETTEXT.

If the pill stole focus, step 3 fails, or inject aborts with focus_changed in step 4.
This uses ctypes for the Notepad harness -- fine, it is a test SCRIPT, not ui/ or app_core
(the D17 boundary applies to the shipped ui/ + app_core, which stay Win32-free).

Run: `.venv\\Scripts\\python scripts\\pill_focus_inject.py`  (closes any open Notepad first).

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PySide6 import QtWidgets                    # noqa: E402

from sttwispr import inject                       # noqa: E402
from sttwispr.config import load_config           # noqa: E402
from sttwispr.ui import model                     # noqa: E402
from sttwispr.ui.pill import Pill                 # noqa: E402

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
SW_RESTORE = 9
_TARGET_CLASSES = ("RichEditD2DPT", "Edit")

_u = ctypes.WinDLL("user32", use_last_error=True)
_k = ctypes.WinDLL("kernel32", use_last_error=True)
_u.GetForegroundWindow.restype = wintypes.HWND
_u.SetForegroundWindow.argtypes = [wintypes.HWND]
_u.BringWindowToTop.argtypes = [wintypes.HWND]
_u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u.IsWindowVisible.argtypes = [wintypes.HWND]
_u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_u.SetFocus.argtypes = [wintypes.HWND]
_u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u.GetWindowThreadProcessId.restype = wintypes.DWORD
_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
_u.EnumChildWindows.argtypes = [wintypes.HWND, _ENUMPROC, wintypes.LPARAM]
_u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
_u.SendMessageW.restype = ctypes.c_ssize_t
_k.GetCurrentThreadId.restype = wintypes.DWORD


class _FakeConfig:
    inject_mode = "paste"
    inject_restore_delay_ms = 150
    inject_modifier_release_timeout_ms = 2000
    inject_per_app = {}


def _class_name(h):
    buf = ctypes.create_unicode_buffer(256)
    _u.GetClassNameW(h, buf, 256)
    return buf.value


def _pid_of(hwnd):
    pid = wintypes.DWORD(0)
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _edit_child(top):
    found = []

    def _cb(h, _l):
        if _class_name(h) in _TARGET_CLASSES:
            found.append(h)
        return True

    _u.EnumChildWindows(top, _ENUMPROC(_cb), 0)
    return found[0] if found else None


def _find_notepad_editor(timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        hit = []

        def _cb(h, _l):
            if _u.IsWindowVisible(h) and _class_name(h) == "Notepad":
                edit = _edit_child(h)
                if edit:
                    hit.append((h, edit))
            return True

        _u.EnumWindows(_ENUMPROC(_cb), 0)
        if hit:
            return hit[0]
        time.sleep(0.1)
    return None, None


def _force_foreground(hwnd, tries=5):
    my_tid = _k.GetCurrentThreadId()
    tgt_tid = _u.GetWindowThreadProcessId(hwnd, None)
    for _ in range(tries):
        if _u.GetForegroundWindow() == hwnd:
            return True
        fg = _u.GetForegroundWindow()
        fg_tid = _u.GetWindowThreadProcessId(fg, None) if fg else 0
        _u.AttachThreadInput(my_tid, tgt_tid, True)
        if fg_tid and fg_tid != tgt_tid:
            _u.AttachThreadInput(my_tid, fg_tid, True)
        _u.ShowWindow(hwnd, SW_RESTORE)
        _u.BringWindowToTop(hwnd)
        _u.SetForegroundWindow(hwnd)
        if fg_tid and fg_tid != tgt_tid:
            _u.AttachThreadInput(my_tid, fg_tid, False)
        _u.AttachThreadInput(my_tid, tgt_tid, False)
        time.sleep(0.15)
    return _u.GetForegroundWindow() == hwnd


def _focus_control(top, child):
    my_tid = _k.GetCurrentThreadId()
    tgt_tid = _u.GetWindowThreadProcessId(top, None)
    _u.AttachThreadInput(my_tid, tgt_tid, True)
    _u.SetFocus(child)
    _u.AttachThreadInput(my_tid, tgt_tid, False)


def _get_text(hchild):
    n = _u.SendMessageW(hchild, WM_GETTEXTLENGTH, 0, None)
    buf = ctypes.create_unicode_buffer(n + 1)
    _u.SendMessageW(hchild, WM_GETTEXT, n + 1, ctypes.cast(buf, ctypes.c_void_p))
    return buf.value


def _pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    config = load_config()
    pill = Pill(config)

    sample = "Focus guard holds while the pill is visible: stt-wispr 0123456789."
    subprocess.run(["taskkill", "/IM", "Notepad.exe", "/F"], capture_output=True)
    time.sleep(0.6)
    subprocess.Popen(["notepad.exe"])
    top, edit = _find_notepad_editor()
    real_pid = _pid_of(top) if top else 0
    ok = True

    def check(label, cond):
        nonlocal ok
        if not cond:
            ok = False
        print("  [%s] %s" % ("PASS" if cond else "FAIL", label), flush=True)

    try:
        if top is None:
            print("ABORT: no Notepad editor window appeared", file=sys.stderr)
            return 2

        assert _force_foreground(top), "could not bring Notepad to the foreground"
        _pump(app, 0.2)
        fg_before_pill = _u.GetForegroundWindow()
        check("Notepad is foreground before the pill shows", fg_before_pill == top)

        # THE moment recording starts: show the always-on-top pill and let it map + paint.
        pill.set_mode(model.RECORDING)
        for i in range(30):
            pill.submit_level(0.08 + 0.05 * (i % 5))
        _pump(app, 0.6)
        check("pill is visible", pill.isVisible())

        # The critical assertion: the visible topmost pill did NOT take activation.
        fg_after_pill = _u.GetForegroundWindow()
        check("Notepad is STILL foreground after the pill is visible (pill stole no focus)",
              fg_after_pill == top)

        # And the real injection path succeeds (D10 focus guard passes with the pill up).
        _focus_control(top, edit)
        _pump(app, 0.2)
        result = None
        got = ""
        for _attempt in range(4):
            _force_foreground(top)
            _focus_control(top, edit)
            _pump(app, 0.2)
            result = inject.inject(sample, top, _FakeConfig())
            if result.injected:
                end = time.time() + 1.5
                while time.time() < end:
                    got = _get_text(_edit_child(top) or edit)
                    if got == sample:
                        break
                    time.sleep(0.1)
            if got == sample:
                break
            _u.SendMessageW(edit, WM_SETTEXT, 0,
                            ctypes.cast(ctypes.create_unicode_buffer(""), ctypes.c_void_p))
            _pump(app, 0.2)
        check("injection succeeded with the pill visible (result.injected)",
              result is not None and result.injected)
        check("injected via paste (not a degraded clipboard-only path)",
              result is not None and result.mode == "paste")
        check("text round-tripped through Notepad", got == sample)

        _u.SendMessageW(edit, WM_SETTEXT, 0,
                        ctypes.cast(ctypes.create_unicode_buffer(""), ctypes.c_void_p))
    finally:
        pill.set_mode(model.HIDDEN)
        if real_pid:
            subprocess.run(["taskkill", "/PID", str(real_pid), "/F", "/T"], capture_output=True)

    print("\n--- FOCUS/INJECT RESULT ---", flush=True)
    print("FOCUS/INJECT %s" % ("PASS" if ok else "FAIL"), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
