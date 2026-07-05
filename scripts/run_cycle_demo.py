"""Drive the real `python -m sttwispr run` through one synthetic cycle + clean shutdown.

Runnable: `.venv\\Scripts\\python scripts\\run_cycle_demo.py`

Launches the actual CLI entry point in a new process group with STTWISPR_SEE_INJECTED=1
(so its hook reacts to our synthetic SendInput hotkey -- production ignores injected
events, gotcha #2), synthesizes Ctrl+Shift+U (hold ~1.2 s => push-to-talk), lets the
pipeline run on ambient audio, then sends Ctrl+Break (mapped to the same clean-shutdown
path as Ctrl+C) and reports the child's exit code and teardown lines.

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from sttwispr.hotkey import INPUT, KEYBDINPUT, INPUT_KEYBOARD, KEYEVENTF_KEYUP  # noqa: E402

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

VK_CONTROL, VK_SHIFT, VK_U = 0x11, 0x10, 0x55


def _key(vk, up=False):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
    return inp


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def main():
    env = dict(os.environ, STTWISPR_SEE_INJECTED="1", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "sttwispr", "run"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    lines = []

    def _reader():
        for ln in proc.stdout:
            ln = ln.rstrip("\n")
            lines.append(ln)
            print("CHILD | " + ln, flush=True)

    threading.Thread(target=_reader, daemon=True).start()

    def _wait_for(substr, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if any(substr in ln for ln in lines):
                return True
            time.sleep(0.05)
        return False

    if not _wait_for("ready -- press", 60):
        print("DRIVER: run never reached the ready banner", file=sys.stderr)
        proc.kill()
        return 1

    n_ready = sum("[IDLE] ready" in ln for ln in lines)
    print("\nDRIVER >>> synthesizing Ctrl+Shift+U (hold ~1.2 s => push-to-talk)", flush=True)
    _send(_key(VK_CONTROL), _key(VK_SHIFT), _key(VK_U))
    time.sleep(1.2)
    _send(_key(VK_U, up=True), _key(VK_SHIFT, up=True), _key(VK_CONTROL, up=True))

    # Wait for the cycle to return to a fresh IDLE line.
    end = time.time() + 15
    while time.time() < end:
        if sum("[IDLE] ready" in ln for ln in lines) > n_ready:
            break
        time.sleep(0.05)

    time.sleep(0.4)
    print("\nDRIVER >>> sending Ctrl+Break (clean shutdown path, same as Ctrl+C)", flush=True)
    os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    try:
        rc = proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        rc = proc.wait()
    print("\nDRIVER: child exit code = %s" % rc, flush=True)
    ok = any("[SHUTDOWN] clean" in ln for ln in lines) and rc == 0
    print("DRIVER %s" % ("PASS" if ok else "FAIL"), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
