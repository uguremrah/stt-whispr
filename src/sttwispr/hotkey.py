"""Global hotkey via a WH_KEYBOARD_LL low-level hook (PLAN D7/D8, gotchas #1/#2/#5).

Why a low-level hook and not RegisterHotKey: RegisterHotKey only signals activation
(no key-up), so it cannot tell HOLD from TAP -- and D8 needs exactly that distinction.
A WH_KEYBOARD_LL hook delivers WM_KEYDOWN/WM_KEYUP for every key and lets us SWALLOW the
combo (return nonzero) so the focused app never sees Ctrl+Shift+U (the WhisperWriter bug
that let Windows fire Start-menu / virtual-desktop shortcuts mid-dictation).

Three hard Windows facts drive the design:

  * gotcha #1 -- If the hook procedure exceeds LowLevelHooksTimeout (capped at 1000 ms
    since Win10 1709), Windows SILENTLY removes the hook with no notification. That is the
    documented cause of a background app's hotkey "mysteriously dying". So the callback
    does near-zero work: update a small modifier set, post an event to a callback that
    only enqueues, and return. It NEVER records, transcribes, injects, sleeps, or logs.

  * gotcha #5 -- An LL hook fires only while the INSTALLING thread pumps messages. So the
    hook lives on its own dedicated thread running a GetMessage loop. A bare sleep loop
    would install the hook and then never deliver a single callback.

  * gotcha #2 -- Our own SendInput events (Ctrl+V during injection, the smoke test's
    synthetic hotkey) pass back through this hook. Injected events carry LLKHF_INJECTED;
    by default we ignore them so injection can't re-trigger the hotkey. The smoke test
    deliberately relies on injected events being seen, so ignore_injected is constructor-
    configurable. The heartbeat probe is exempt from the ignore (see below).

Heartbeat / self-heal (gotcha #1 detection): a watchdog thread every heartbeat_s injects
one sentinel key (vk 0xFF, undefined -> produces no character) tagged with a private
dwExtraInfo value. If the hook is alive the callback sees the sentinel, acknowledges it,
and swallows it. If the acknowledgement does not arrive within a short window the hook was
silently removed, so the watchdog asks the hook thread to RE-INSTALL it and writes one
line to health.jsonl. The only side effect when the hook is already dead is a single
0xFF key press reaching the foreground app, which apps ignore.

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import threading
import time
from ctypes import wintypes

# ---- Win32 constants -------------------------------------------------------
WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_APP = 0x8000
WM_STTW_REINSTALL = WM_APP + 1  # posted to the hook thread to force a re-install

LLKHF_INJECTED = 0x00000010

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

# Private marker on our heartbeat-probe key so the hook can recognize (and swallow)
# it without treating it as a real keypress. Value is arbitrary but must be nonzero.
_PROBE_SENTINEL = 0x53545457  # "STTW"
_PROBE_VK = 0xFF              # VK__none_ : undefined virtual key, yields no character

# ULONG_PTR is pointer-sized; wintypes has no alias, so pick by architecture.
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LRESULT = ctypes.c_ssize_t

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


# INPUT / union sized to the real Win32 layout so SendInput's cbSize check passes.
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


HOOKPROC = ctypes.CFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.UnhookWindowsHookEx.restype = wintypes.BOOL
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallNextHookEx.restype = LRESULT
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.GetMessageW.restype = ctypes.c_int
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostThreadMessageW.restype = wintypes.BOOL
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE

# ---- key naming ------------------------------------------------------------
# Specific left/right modifier VKs (what an LL hook actually delivers) and the
# generic ones, all mapped to a group name so "left or right Ctrl" count the same.
_MOD_GROUP = {
    0xA0: "shift", 0xA1: "shift", 0x10: "shift",
    0xA2: "ctrl", 0xA3: "ctrl", 0x11: "ctrl",
    0xA4: "alt", 0xA5: "alt", 0x12: "alt",
    0x5B: "win", 0x5C: "win",
}

_NAMED_VK = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "capslock": 0x14,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def char_to_vk(key):
    """Resolve a config key string to a virtual-key code.

    Single letters/digits map by their code point (A-Z -> 0x41-0x5A, 0-9 ->
    0x30-0x39); multi-char names come from a small table (F-keys, Space, ...).
    """
    key = str(key).strip()
    if len(key) == 1:
        c = key.upper()
        if "A" <= c <= "Z" or "0" <= c <= "9":
            return ord(c)
    vk = _NAMED_VK.get(key.lower())
    if vk is None:
        raise ValueError("Unrecognized hotkey key %r" % key)
    return vk


def _send_probe():
    """Inject the single sentinel key used by the heartbeat to prove the hook lives."""
    down = INPUT(type=INPUT_KEYBOARD)
    down.u.ki = KEYBDINPUT(wVk=_PROBE_VK, wScan=0, dwFlags=0, time=0, dwExtraInfo=_PROBE_SENTINEL)
    up = INPUT(type=INPUT_KEYBOARD)
    up.u.ki = KEYBDINPUT(wVk=_PROBE_VK, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=_PROBE_SENTINEL)
    arr = (INPUT * 2)(down, up)
    _user32.SendInput(2, arr, ctypes.sizeof(INPUT))


class HotkeyListener:
    """Install a WH_KEYBOARD_LL hook on a dedicated message-pump thread.

    on_event(kind, ts) is called with kind in {"down", "up"} and ts a time.monotonic()
    timestamp, ONLY for the configured combo. It must do near-zero work (enqueue only):
    it runs inside the hook callback, on the hook thread, and any slowness there risks
    Windows silently removing the hook (gotcha #1).
    """

    def __init__(self, modifiers, key, on_event, ignore_injected=True,
                 heartbeat_s=30.0, on_reinstall=None):
        self._required_mods = frozenset(m.lower() for m in modifiers)
        self._main_vk = char_to_vk(key)
        self._on_event = on_event
        self._ignore_injected = bool(ignore_injected)
        self._heartbeat_s = float(heartbeat_s or 0)
        self._on_reinstall = on_reinstall  # called (from watchdog thread) after a re-install

        self._mods = set()
        self._combo_down = False
        self._hook = None
        self._proc = None            # MUST stay referenced or the CFUNCTYPE is GC'd -> crash
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()
        self._probe_ack = threading.Event()
        self._watchdog = None
        self._stop_watchdog = threading.Event()
        self.reinstall_count = 0

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        self._proc = HOOKPROC(self._low_level_proc)  # keep the exact object alive
        self._thread = threading.Thread(target=self._run, name="sttwispr-hook", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise OSError("keyboard hook thread failed to install within 5 s")
        if self._heartbeat_s > 0:
            self._watchdog = threading.Thread(target=self._heartbeat_loop, name="sttwispr-hook-wd", daemon=True)
            self._watchdog.start()
        return self

    def stop(self):
        self._stop_watchdog.set()
        if self._thread_id is not None:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def _run(self):
        self._thread_id = _kernel32.GetCurrentThreadId()
        self._install()
        self._ready.set()
        msg = wintypes.MSG()
        while True:
            r = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r == 0 or r == -1:  # WM_QUIT, or error
                break
            if msg.hwnd is None and msg.message == WM_STTW_REINSTALL:
                self._install(reinstall=True)
                continue
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        self._uninstall()

    def _install(self, reinstall=False):
        if reinstall and self._hook:
            self._uninstall()
        hmod = _kernel32.GetModuleHandleW(None)
        self._hook = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, hmod, 0)
        if not self._hook:
            raise OSError("SetWindowsHookExW failed: err=%d" % ctypes.get_last_error())

    def _uninstall(self):
        if self._hook:
            _user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    # -- the hook callback (hot path: keep it tiny) -------------------------
    def _low_level_proc(self, nCode, wParam, lParam):
        try:
            if nCode == HC_ACTION and self._handle(wParam, lParam):
                return 1  # nonzero == swallow: the focused app never sees the combo
        except Exception:
            # A raised exception here could get the hook removed; never let it escape.
            pass
        return _user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _handle(self, wParam, lParam):
        kbd = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = kbd.vkCode
        # Heartbeat probe: recognized before the injected-ignore gate so the watchdog
        # works even in production (ignore_injected=True). Swallow it silently.
        if kbd.dwExtraInfo == _PROBE_SENTINEL:
            self._probe_ack.set()
            return True
        if (kbd.flags & LLKHF_INJECTED) and self._ignore_injected:
            return False
        is_up = wParam in (WM_KEYUP, WM_SYSKEYUP)
        group = _MOD_GROUP.get(vk)
        if group is not None:
            if is_up:
                self._mods.discard(group)
            else:
                self._mods.add(group)
            return False  # never swallow modifiers -- normal Ctrl/Shift must work
        if vk == self._main_vk:
            if not is_up:
                if self._combo_down:
                    return True  # swallow auto-repeat while held
                if self._required_mods.issubset(self._mods):
                    self._combo_down = True
                    self._emit("down")
                    return True
                return False  # main key alone (no modifiers): let it through
            if self._combo_down:
                self._combo_down = False
                self._emit("up")
                return True
            return False
        return False

    def _emit(self, kind):
        try:
            self._on_event(kind, time.monotonic())
        except Exception:
            pass  # the state machine must never take the hook thread down

    # -- watchdog -----------------------------------------------------------
    def _heartbeat_loop(self):
        while not self._stop_watchdog.wait(self._heartbeat_s):
            self._probe_ack.clear()
            try:
                _send_probe()
            except Exception:
                continue
            if self._probe_ack.wait(timeout=0.5):
                continue  # hook answered -> alive
            # No acknowledgement: Windows silently removed the hook. Re-install it on
            # the hook thread (SetWindowsHookEx must run there) and report it.
            if self._thread_id is not None:
                _user32.PostThreadMessageW(self._thread_id, WM_STTW_REINSTALL, 0, 0)
            self.reinstall_count += 1
            if self._on_reinstall:
                try:
                    self._on_reinstall(self.reinstall_count)
                except Exception:
                    pass
