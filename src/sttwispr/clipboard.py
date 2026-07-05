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
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL
_kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalSize.restype = ctypes.c_size_t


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


_SENTINEL = object()


def get_text(retries=5, delay_s=0.05):
    """Return the clipboard's CF_UNICODETEXT as str, or None if unavailable.

    Used by inject.py to SAVE the clipboard before overwriting it with the
    transcript and RESTORE it afterwards (PLAN D9). Only text is saved/restored;
    non-text clipboard content (images, files) cannot be round-tripped through
    CF_UNICODETEXT and is not preserved -- documented limitation. None means the
    clipboard held no text (nothing to restore) or could not be read.
    """
    for _ in range(max(1, retries)):
        result = _try_get_text()
        if result is not _SENTINEL:
            return result
        time.sleep(delay_s)
    return None


def _try_get_text():
    if not _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        # No text on the clipboard: distinguish "read succeeded, nothing to save"
        # from "could not open" by returning None (a real, retry-terminating result).
        return None
    if not _user32.OpenClipboard(None):
        return _SENTINEL  # transient: another process holds it open; retry
    try:
        h = _user32.GetClipboardData(_CF_UNICODETEXT)
        if not h:
            return None
        locked = _kernel32.GlobalLock(h)
        if not locked:
            return _SENTINEL
        try:
            size = _kernel32.GlobalSize(h)
            raw = ctypes.string_at(locked, size)
        finally:
            _kernel32.GlobalUnlock(h)
        # CF_UNICODETEXT is a NUL-terminated UTF-16-LE string; cut at the first NUL.
        text = raw.decode("utf-16-le", errors="replace")
        nul = text.find("\x00")
        if nul >= 0:
            text = text[:nul]
        return text
    finally:
        _user32.CloseClipboard()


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
