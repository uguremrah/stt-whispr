"""Full tray-app cycle under a synthetic hotkey (Phase 3 verification (f), faithful path).

Builds the REAL Phase 3 wiring -- QApplication on the main thread, the Orchestrator on a
worker thread, the Bridge/Pill/Tray -- then synthesizes Ctrl+Shift+U (hold ~1.2 s => push-
to-talk) exactly like scripts/smoke_hotkey.py, and asserts the PILL VISIBILITY TRANSITIONS
programmatically as the state machine drives them:

    IDLE (hidden) -> RECORDING (pill visible, live waveform) -> TRANSCRIBING (pill visible,
    idle pulse) -> IDLE (pill hidden)

While the pill is in RECORDING it saves a live screenshot to spike/artifacts/
pill_recording_live.png. Then it requests a clean shutdown and asserts the worker tore down.

Requires the pinned mic (JBL WAVE BEAM) active, like every recording path (PLAN D3); if it
is absent the run aborts with a clear message (the pill-only visibility proof lives in
scripts/pill_cycle_demo.py, which needs no mic).

Uses ctypes only to synthesize the hotkey -- this is a test SCRIPT, not ui/ or app_core
(the D17 boundary is about the shipped ui/ + app_core, which stay Win32-free).

Run: `.venv\\Scripts\\python scripts\\tray_cycle_demo.py`

No emoji anywhere in this file (project convention for .py).
"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PySide6 import QtCore, QtWidgets            # noqa: E402

from sttwispr.app_core import Orchestrator        # noqa: E402
from sttwispr.config import load_config           # noqa: E402
from sttwispr.engine import load_engine           # noqa: E402
from sttwispr.hotkey import (                      # noqa: E402
    INPUT, KEYBDINPUT, INPUT_KEYBOARD, KEYEVENTF_KEYUP,
)
from sttwispr.ui import model                      # noqa: E402
from sttwispr.ui.app import Bridge                 # noqa: E402
from sttwispr.ui.pill import Pill                  # noqa: E402
from sttwispr.ui.tray import Tray                  # noqa: E402

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
VK_CONTROL, VK_SHIFT, VK_U = 0x11, 0x10, 0x55

ARTIFACT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "spike", "artifacts", "pill_recording_live.png")


def _key(vk, up=False):
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
    return inp


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    config = load_config()

    print("Loading engine %r ..." % config.engine, flush=True)
    engine = load_engine(config)

    bridge = Bridge()
    pill = Pill(config)
    try:
        tray = Tray(config, on_toggle_pause=lambda: None, on_quit=app.quit,
                    config_path="", health_path="")
    except Exception as e:
        tray = None
        print("  (tray unavailable in this session: %r -- continuing with pill only)" % e, flush=True)

    observed = []          # list of (state, pill_mode, pill_visible) on the Qt thread
    lines = []
    grabbed = {"done": False}

    def on_state(state):
        mode = model.pill_mode_for_state(state)
        pill.set_mode(mode)
        if tray is not None:
            tray.set_status(model.tray_status_for_state(state))
        observed.append((state, mode, pill.isVisible()))
        print("  STATE %-16s pill_mode=%-12s visible=%s" % (state, mode, pill.isVisible()), flush=True)
        if mode == model.RECORDING and not grabbed["done"]:
            grabbed["done"] = True
            QtCore.QTimer.singleShot(450, _grab)   # let the waveform populate first

    def _grab():
        if pill.isVisible():
            os.makedirs(os.path.dirname(ARTIFACT), exist_ok=True)
            pill.grab().save(ARTIFACT, "PNG")
            print("  live screenshot saved: %s" % ARTIFACT, flush=True)

    bridge.stateChanged.connect(on_state)
    bridge.levelChanged.connect(pill.submit_level)

    def on_line(s):
        lines.append(s)

    orch_box = {"orch": None}
    ready = threading.Event()

    def worker():
        orch = Orchestrator(config, engine, on_line=on_line, ignore_injected=False,
                            on_state=bridge.stateChanged.emit,
                            on_level=bridge.levelChanged.emit,
                            on_notify=bridge.notified.emit)
        orch_box["orch"] = orch
        if not orch.start()._monitor.present:
            ready.set()
            return
        ready.set()
        try:
            orch.run()
        finally:
            orch.stop()

    t = threading.Thread(target=worker, name="tray-demo-orch", daemon=True)
    t.start()
    ready.wait(timeout=10)
    orch = orch_box["orch"]
    if orch is None or not orch._monitor.present:
        print("ABORT: pinned mic %r not active; recording refused (PLAN D3)." % config.device_match,
              file=sys.stderr, flush=True)
        return 2

    # Drive the synthetic hotkey from the Qt thread via timers (SendInput is thread-safe).
    def send_down():
        print("\n>>> synthesizing Ctrl+Shift+U key-DOWN", flush=True)
        _send(_key(VK_CONTROL), _key(VK_SHIFT), _key(VK_U))

    def send_up():
        print(">>> synthesizing key-UP (>tap_ms => PTT stop => transcribe)", flush=True)
        _send(_key(VK_U, up=True), _key(VK_SHIFT, up=True), _key(VK_CONTROL, up=True))

    # Give the worker a beat to reach its ready IDLE, then run one hold-release cycle.
    QtCore.QTimer.singleShot(600, send_down)
    QtCore.QTimer.singleShot(1800, send_up)

    def finish():
        orch.shutdown()
        t.join(timeout=6)
        seen_recording = any(m == model.RECORDING and v for _s, m, v in observed)
        seen_transcribing = any(m == model.TRANSCRIBING for _s, m, _v in observed)
        ended_hidden = observed and observed[-1][1] == model.HIDDEN and not observed[-1][2]
        clean = t is not None and not t.is_alive()
        print("\n--- TRAY CYCLE RESULT ---", flush=True)
        print("observed pill transitions:", flush=True)
        for s, m, v in observed:
            print("    %-16s -> %-12s visible=%s" % (s, m, v), flush=True)
        print("saw RECORDING (pill visible)   : %s" % seen_recording, flush=True)
        print("saw TRANSCRIBING               : %s" % seen_transcribing, flush=True)
        print("ended hidden (IDLE)            : %s" % ended_hidden, flush=True)
        print("worker torn down cleanly       : %s" % clean, flush=True)
        print("screenshot artifact           : %s" % (os.path.exists(ARTIFACT)), flush=True)
        ok = seen_recording and seen_transcribing and ended_hidden and clean
        print("TRAY CYCLE %s" % ("PASS" if ok else "FAIL"), flush=True)
        app.exit(0 if ok else 1)

    QtCore.QTimer.singleShot(9000, finish)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
