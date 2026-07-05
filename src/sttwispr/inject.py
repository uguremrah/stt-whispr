"""Text injection into the focused app (PLAN D9/D10, gotchas #3/#4).

The injection sequence, in order, each step guarding the next:

  1. WAIT for physical modifier release (gotcha #3). In push-to-talk the user is still
     holding Ctrl+Shift when recording stops; SendInput does NOT reset keyboard state, so a
     synthesized Ctrl+V would combine with the held Ctrl+Shift into Ctrl+Shift+V (or worse).
     We poll GetAsyncKeyState until every modifier is up, with a timeout. On timeout we skip
     injection and leave the transcript on the clipboard only.

  2. FOCUS GUARD (D10). Capture the foreground window at recording START (passed in here);
     if focus moved by injection time, ABORT -- do not type into the wrong window (the exact
     WhisperWriter defect). The transcript stays on the clipboard for a manual paste.

  3. Elevated-target guard (gotcha #4 / UIPI). Injection into a higher-integrity (admin)
     window fails SILENTLY -- no return code, no GetLastError. We can't type into it, so we
     detect the likely case (the target process refuses a limited-info open) and degrade to
     clipboard-only rather than pretending success.

  4. PASTE: save clipboard -> set transcript -> SendInput Ctrl+V -> restore clipboard after a
     short delay. A per-app override (matched on the foreground process name) can switch to
     SendInput KEYEVENTF_UNICODE character typing for apps where paste misbehaves.

In EVERY degraded path the transcript is left on the clipboard (gotcha #4): clipboard-only
is the graceful failure, never a silent drop.

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

from . import clipboard
from .hotkey import INPUT, KEYBDINPUT, INPUT_KEYBOARD, KEYEVENTF_KEYUP, ULONG_PTR

KEYEVENTF_UNICODE = 0x0004

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12   # Alt
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_V = 0x56

# Modifiers we wait to be released before injecting (gotcha #3).
_MODIFIER_VKS = (
    ("ctrl", VK_CONTROL),
    ("shift", VK_SHIFT),
    ("alt", VK_MENU),
    ("lwin", VK_LWIN),
    ("rwin", VK_RWIN),
)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


@dataclass
class InjectResult:
    injected: bool          # True only if characters were actually delivered to the app
    mode: str               # "paste" | "type" | "clipboard_only"
    reason: str             # why a degraded path was taken ("" on the happy path)
    process_name: str       # foreground process at injection time, lowercased basename
    chars: int              # length of the transcript


# ---- primitives ------------------------------------------------------------
def _send(inputs):
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    return _user32.SendInput(n, arr, ctypes.sizeof(INPUT))


def _key(vk, up=False):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
    return inp


def _unicode_unit(code_unit, up=False):
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def send_ctrl_v():
    """Synthesize Ctrl+V as one SendInput batch."""
    _send([_key(VK_CONTROL), _key(VK_V), _key(VK_V, up=True), _key(VK_CONTROL, up=True)])


def send_unicode_text(text):
    """Type text as UTF-16 KEYEVENTF_UNICODE events (no clipboard, no layout dependence)."""
    seq = []
    utf16 = text.encode("utf-16-le")
    for i in range(0, len(utf16), 2):
        unit = utf16[i] | (utf16[i + 1] << 8)
        seq.append(_unicode_unit(unit))
        seq.append(_unicode_unit(unit, up=True))
    if seq:
        _send(seq)


# ---- guards ----------------------------------------------------------------
def modifiers_down():
    """Return the list of modifier names currently physically held (high bit set)."""
    held = []
    for name, vk in _MODIFIER_VKS:
        if _user32.GetAsyncKeyState(vk) & 0x8000:
            held.append(name)
    return held


def wait_for_modifiers_released(timeout_ms=2000, poll_ms=10):
    """Block until no modifier is held, or timeout. Returns True if all released."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        if not modifiers_down():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_ms / 1000.0)


def foreground_window():
    return _user32.GetForegroundWindow()


def foreground_process_name(hwnd=None):
    """Lowercased executable basename of the process owning hwnd (or the foreground)."""
    if hwnd is None:
        hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            full = buf.value
            return full.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        _kernel32.CloseHandle(h)


def is_probably_elevated_target(hwnd=None):
    """Best-effort UIPI check: True if the target likely runs at higher integrity.

    A standard-integrity process can open most same-user processes with
    PROCESS_QUERY_LIMITED_INFORMATION; an elevated (admin) process denies it with
    ERROR_ACCESS_DENIED. That denial is our signal. This is a heuristic, not a proof --
    the guaranteed fallback for any missed case is that the transcript is always left on
    the clipboard, so the user can paste manually (gotcha #4).
    """
    if hwnd is None:
        hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if h:
        _kernel32.CloseHandle(h)
        return False
    return ctypes.get_last_error() == _ERROR_ACCESS_DENIED


# ---- orchestration ---------------------------------------------------------
def inject(text, focus_hwnd_at_start, config, clip=clipboard):
    """Run the full injection sequence for `text`. Returns an InjectResult.

    focus_hwnd_at_start is GetForegroundWindow() captured when recording started (D10).
    `clip` is injectable for tests (defaults to the real clipboard module).
    """
    chars = len(text)
    proc = foreground_process_name(focus_hwnd_at_start) or foreground_process_name()

    # 1. Wait for the held hotkey modifiers to clear (gotcha #3).
    if not wait_for_modifiers_released(config.inject_modifier_release_timeout_ms):
        clip.set_text(text)
        return InjectResult(False, "clipboard_only", "modifiers_held", proc, chars)

    # 2. Focus guard (D10): abort if focus moved since recording started.
    current = foreground_window()
    if focus_hwnd_at_start and current != focus_hwnd_at_start:
        clip.set_text(text)
        moved_to = foreground_process_name(current)
        return InjectResult(False, "clipboard_only", "focus_changed:%s" % moved_to, proc, chars)

    # Re-read process name from the (verified-same) current window for the override match.
    proc = foreground_process_name(current) or proc

    # 3. Elevated-target guard (gotcha #4 / UIPI): degrade instead of silently failing.
    if is_probably_elevated_target(current):
        clip.set_text(text)
        return InjectResult(False, "clipboard_only", "elevated_target", proc, chars)

    # 4. Mode: per-app override wins over the global default.
    mode = config.inject_per_app.get(proc, config.inject_mode)

    if mode == "type":
        send_unicode_text(text)
        return InjectResult(True, "type", "", proc, chars)

    # Paste path: save -> set -> Ctrl+V -> restore.
    saved = clip.get_text()
    if not clip.set_text(text):
        # Clipboard write failed; fall back to character typing so text still lands.
        send_unicode_text(text)
        return InjectResult(True, "type", "clipboard_set_failed", proc, chars)
    send_ctrl_v()
    time.sleep(max(0, config.inject_restore_delay_ms) / 1000.0)
    if saved is not None:
        clip.set_text(saved)
    # If saved is None the clipboard held no text before; leave the transcript on it.
    return InjectResult(True, "paste", "", proc, chars)
