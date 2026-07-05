"""Windows clipboard write via ctypes (PLAN gotcha #4).

Clipboard access from a non-GUI thread fails intermittently (another process may hold
the clipboard open). The robust pattern is: open -> set -> close as ONE short operation,
retried a few times, rather than holding the clipboard open. We set CF_UNICODETEXT.

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import time
from ctypes import wintypes

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL


def set_text(text, retries=5, delay_s=0.05):
    """Copy text to the clipboard as CF_UNICODETEXT. Returns True on success.

    Retries the whole open/set/close on transient failure instead of holding the
    clipboard open across the operation.
    """
    if text is None:
        text = ""
    last_err = None
    for _ in range(max(1, retries)):
        if _try_set_text(text):
            return True
        last_err = ctypes.get_last_error()
        time.sleep(delay_s)
    if last_err:
        # Non-fatal: the transcript is still printed to stdout for manual copy.
        pass
    return False


def _try_set_text(text):
    if not _user32.OpenClipboard(None):
        return False
    try:
        _user32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        h = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not h:
            return False
        locked = _kernel32.GlobalLock(h)
        if not locked:
            _kernel32.GlobalFree(h)
            return False
        try:
            ctypes.memmove(locked, data, len(data))
        finally:
            _kernel32.GlobalUnlock(h)
        if not _user32.SetClipboardData(_CF_UNICODETEXT, h):
            # Ownership not transferred to the clipboard; free our block.
            _kernel32.GlobalFree(h)
            return False
        # On success the OS owns the memory; do not free it.
        return True
    finally:
        _user32.CloseClipboard()
