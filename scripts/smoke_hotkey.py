"""End-to-end smoke: synthesize Ctrl+Shift+U and drive the whole Phase 2 pipeline.

Runnable: `.venv\\Scripts\\python scripts\\smoke_hotkey.py`

What it proves without a human touching a key:
  * Injected keyboard events pass back through our own WH_KEYBOARD_LL hook (gotcha #2), so
    a SendInput Ctrl+Shift+U reaches the state machine -- but ONLY because this run builds
    the Orchestrator with ignore_injected=False (test mode). Production uses True.
  * A held-then-released combo (~1.2 s > tap_ms) is discriminated as PUSH-TO-TALK and stops
    recording, so the pipeline runs: capture ~1.2 s of ambient audio from the pinned mic ->
    Silero VAD -> (on silence) the EMPTY-utterance path -> health.jsonl line -> back to IDLE.
  * The full state cycle IDLE -> RECORDING_PTT -> TRANSCRIBING -> IDLE completes and one line
    is appended to the health log.

Requires the pinned mic (JBL WAVE BEAM) to be active, like every recording path (PLAN D3).
Keep the room quiet for the ~1.2 s window so the empty-utterance path is exercised; if
ambient noise transcribes to text the cycle still completes and a health line is still
written (the smoke's hard assertions are: full cycle + health line).

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

# Allow running from a bare checkout without an editable install on sys.path.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from sttwispr import health                      # noqa: E402
from sttwispr.app_core import Orchestrator, State  # noqa: E402
from sttwispr.config import load_config           # noqa: E402
from sttwispr.engine import load_engine           # noqa: E402
from sttwispr.hotkey import (                      # noqa: E402
    INPUT, KEYBDINPUT, INPUT_KEYBOARD, KEYEVENTF_KEYUP,
)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_U = 0x55


def _key(vk, up=False):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
    return inp


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def main():
    config = load_config()
    print("Loading engine %r ..." % config.engine, flush=True)
    engine = load_engine(config)

    lines = []

    def on_line(s):
        lines.append(s)
        print("    " + s, flush=True)

    # ignore_injected=False so our synthetic SendInput hotkey is seen (gotcha #2 test mode).
    orch = Orchestrator(config, engine, on_line=on_line, ignore_injected=False).start()

    if orch._machine.state == State.DEVICE_LOST or not orch._monitor.present:
        print("SMOKE ABORT: pinned mic %r is not active; recording is refused (PLAN D3)."
              % config.device_match, file=sys.stderr, flush=True)
        orch.stop()
        return 2

    before = _count_health_lines()
    t = threading.Thread(target=orch.run, name="smoke-orch", daemon=True)
    t.start()
    time.sleep(0.5)  # let the loop print the ready banner and settle

    print("\n>>> synthesizing Ctrl+Shift+U key-DOWN (recording starts on key-down)", flush=True)
    _send(_key(VK_CONTROL), _key(VK_SHIFT), _key(VK_U))
    print(">>> holding ~1.2 s (ambient silence) -- long hold => push-to-talk", flush=True)
    time.sleep(1.2)
    print(">>> synthesizing key-UP (release > tap_ms => PTT stop => transcribe)", flush=True)
    _send(_key(VK_U, up=True), _key(VK_SHIFT, up=True), _key(VK_CONTROL, up=True))

    # Wait for the full cycle to return to IDLE.
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if orch._machine.state == State.IDLE and any("[IDLE] ready" in ln for ln in lines[2:]):
            break
        time.sleep(0.05)

    time.sleep(0.2)
    orch.shutdown()
    t.join(timeout=5)
    orch.stop()

    after = _count_health_lines()
    final_state = orch._machine.state
    saw_rec = any(ln.startswith("[REC") for ln in lines)
    saw_transcribing = any(ln.startswith("[TRANSCRIBING]") for ln in lines)
    saw_empty = any(ln.startswith("[EMPTY]") for ln in lines)
    saw_injected = any(ln.startswith("[INJECTED") for ln in lines)

    print("\n--- SMOKE RESULT ---", flush=True)
    print("final state           : %s" % final_state)
    print("saw recording start   : %s" % saw_rec)
    print("saw TRANSCRIBING      : %s" % saw_transcribing)
    print("empty-utterance path  : %s" % saw_empty)
    print("injected (non-silent) : %s" % saw_injected)
    print("health lines before/after: %d -> %d (+%d)" % (before, after, after - before))
    if after > before:
        print("last health line      : %s" % _last_health_line())

    ok = (final_state == State.IDLE) and (after == before + 1) and saw_rec and saw_transcribing
    print("SMOKE %s" % ("PASS" if ok else "FAIL"), flush=True)
    return 0 if ok else 1


def _count_health_lines():
    p = health.health_path()
    if not os.path.isfile(p):
        return 0
    with open(p, "r", encoding="utf-8") as f:
        return sum(1 for _ in f)


def _last_health_line():
    p = health.health_path()
    with open(p, "r", encoding="utf-8") as f:
        return f.readlines()[-1].rstrip("\n")


if __name__ == "__main__":
    sys.exit(main())
