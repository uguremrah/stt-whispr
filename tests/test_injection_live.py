"""Live injection integration test (PLAN D9) -- drives the REAL inject.py into Notepad.

Opt-in: set STTWISPR_LIVE_INJECT=1 to run. It launches notepad.exe, injects a fixed
string through the real clipboard-paste path in inject.py, reads the text back out of the
edit control with WM_GETTEXT, asserts equality, then force-closes Notepad without saving.
Skipped by default so the normal `pytest tests -q` never spawns a window or steals focus.

Robustness: Windows 11 Notepad is a packaged app -- `notepad.exe` is a stub launcher that
exits immediately and the real window lives in a DIFFERENT process, so the Popen pid is
useless and foreground timing is racy. We locate the editor by CLASS ("Notepad") filtered
to the window that actually owns a text child (RichEditD2DPT on Win11, "Edit" on classic),
then force it to the foreground with AttachThreadInput (defeating the foreground lock) so
the D10 focus guard matches, and clean up by that window's real pid. Both edit classes
answer WM_GETTEXT.

Because Win11 Notepad is one process hosting multiple tabs, this opt-in test kills any
pre-existing Notepad first so it works against exactly one clean instance (documented side
effect: it closes your open Notepad windows without saving).
"""
import ctypes
import os
import subprocess
import time
from ctypes import wintypes

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("STTWISPR_LIVE_INJECT") != "1",
    reason="live injection test is opt-in; set STTWISPR_LIVE_INJECT=1 to run",
)

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
SW_RESTORE = 9

_u = ctypes.WinDLL("user32", use_last_error=True)
_k = ctypes.WinDLL("kernel32", use_last_error=True)
_u.GetForegroundWindow.restype = wintypes.HWND
_u.SetForegroundWindow.argtypes = [wintypes.HWND]
_u.BringWindowToTop.argtypes = [wintypes.HWND]
_u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u.IsWindowVisible.argtypes = [wintypes.HWND]
_u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_u.SetFocus.argtypes = [wintypes.HWND]
_u.SetFocus.restype = wintypes.HWND
_u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u.GetWindowThreadProcessId.restype = wintypes.DWORD
_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
_u.EnumChildWindows.argtypes = [wintypes.HWND, _ENUMPROC, wintypes.LPARAM]
_u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
_u.SendMessageW.restype = ctypes.c_ssize_t
_k.GetCurrentThreadId.restype = wintypes.DWORD

_TARGET_CLASSES = ("RichEditD2DPT", "Edit")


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
    """Return (top, edit) for the class-'Notepad' window that owns a text child."""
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
    """Beat the foreground lock via AttachThreadInput until hwnd is foreground."""
    my_tid = _k.GetCurrentThreadId()
    tgt_tid = _u.GetWindowThreadProcessId(hwnd, None)
    for _ in range(tries):
        fg = _u.GetForegroundWindow()
        if fg == hwnd:
            return True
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
    """Give the edit CHILD real keyboard focus (Ctrl+V follows focus, not just foreground)."""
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


def test_paste_into_notepad_roundtrips():
    from sttwispr import inject

    sample = "The quick brown fox jumps: stt-wispr live paste 0123456789."
    # Start from a clean slate: one process, one tab, no stale controls to read by mistake.
    subprocess.run(["taskkill", "/IM", "Notepad.exe", "/F"], capture_output=True)
    time.sleep(0.6)
    subprocess.Popen(["notepad.exe"])  # stub launcher; real window is a different process
    top, edit = _find_notepad_editor()
    real_pid = _pid_of(top) if top else 0
    try:
        assert top is not None, "no class-'Notepad' window with a text child appeared"

        # Run the REAL inject path, then read back. Retry the whole path a few times: a
        # freshly launched Win11 Notepad occasionally eats the first Ctrl+V while it is
        # still initializing (a UI-timing artifact, not an inject.py defect). Each attempt
        # re-asserts foreground + edit focus and re-runs the real clipboard-paste path.
        result = None
        got = ""
        for _attempt in range(4):
            assert _force_foreground(top), "could not bring Notepad to the foreground"
            _focus_control(top, edit)   # Ctrl+V follows keyboard focus, not the window
            time.sleep(0.25)
            result = inject.inject(sample, top, _FakeConfig())
            assert result.injected is True, "inject aborted: %r" % (result,)
            assert result.mode == "paste"
            assert result.process_name == "notepad.exe"
            end = time.time() + 1.5
            while time.time() < end:
                got = _get_text(_edit_child(top) or edit)
                if got == sample:
                    break
                time.sleep(0.1)
            if got == sample:
                break
            # Clear and retry.
            _u.SendMessageW(edit, WM_SETTEXT, 0, ctypes.cast(ctypes.create_unicode_buffer(""), ctypes.c_void_p))
            time.sleep(0.2)
        assert got == sample, "read-back mismatch after retries: %r" % got

        # Clear the control so a force-kill leaves nothing for Notepad to restore.
        _u.SendMessageW(edit, WM_SETTEXT, 0, ctypes.cast(ctypes.create_unicode_buffer(""), ctypes.c_void_p))
    finally:
        # Close the REAL Notepad process (the Popen stub already exited). /F = no save prompt.
        if real_pid:
            subprocess.run(["taskkill", "/PID", str(real_pid), "/F", "/T"],
                           capture_output=True)
