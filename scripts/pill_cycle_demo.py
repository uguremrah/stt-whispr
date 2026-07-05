"""Deterministic pill visibility cycle + screenshot artifact (Phase 3 verification (f)).

Agent-runnable, NO mic and NO engine: drives the real Pill widget through the mode cycle
the state machine would produce -- RECORDING (fed a synthetic speech-amplitude waveform) ->
TRANSCRIBING (idle pulse) -> HIDDEN -- and asserts pill.isVisible() at each step. While in
RECORDING it saves a screenshot of the pill to spike/artifacts/pill_recording.png (via
QWidget.grab(), which renders regardless of on-screen compositing) for the user's aesthetic
review against the Wispr reference.

This isolates the pill's own show/hide + paint logic from mic/engine timing so the visibility
transitions are proven deterministically. scripts/tray_cycle_demo.py exercises the SAME pill
driven by the real orchestrator + synthetic hotkey; scripts/pill_focus_inject.py proves the
pill does not steal focus.

Run: `.venv\\Scripts\\python scripts\\pill_cycle_demo.py`

No emoji anywhere in this file (project convention for .py).
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PySide6 import QtCore, QtWidgets   # noqa: E402

from sttwispr.config import load_config  # noqa: E402
from sttwispr.ui import model            # noqa: E402
from sttwispr.ui.pill import Pill        # noqa: E402

ARTIFACT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "spike", "artifacts", "pill_recording.png")


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    config = load_config()
    pill = Pill(config)

    results = {"steps": [], "ok": True}

    def check(label, cond):
        results["steps"].append((label, bool(cond)))
        if not cond:
            results["ok"] = False
        print("  [%s] %s" % ("PASS" if cond else "FAIL", label), flush=True)

    # --- step 1: RECORDING, feed a synthetic speech waveform ---------------
    print(">>> set_mode(RECORDING)", flush=True)
    pill.set_mode(model.RECORDING)
    check("pill visible in RECORDING", pill.isVisible())

    feeder = {"n": 0}
    feed_timer = QtCore.QTimer()

    def feed():
        # Simulated speech RMS: a slow envelope with syllable-rate modulation + jitter.
        i = feeder["n"]
        env = 0.06 + 0.14 * (0.5 + 0.5 * math.sin(i * 0.11))
        syl = 0.35 + 0.65 * abs(math.sin(i * 0.8))
        rms = max(0.0, env * syl + 0.02 * math.sin(i * 3.7))
        pill.submit_level(rms)
        feeder["n"] += 1

    feed_timer.timeout.connect(feed)
    feed_timer.start(20)   # ~50 Hz submit; the pill coalesces to its 60 fps tick

    def stage_screenshot():
        feed_timer.stop()
        check("pill still visible after RECORDING animation", pill.isVisible())
        os.makedirs(os.path.dirname(ARTIFACT), exist_ok=True)
        # Primary artifact: the pill in the resolved (auto) theme.
        px = pill.grab()
        saved = px.save(ARTIFACT, "PNG")
        check("screenshot saved to artifact", saved and os.path.exists(ARTIFACT))
        print("  screenshot: %s (%dx%d)" % (ARTIFACT, px.width(), px.height()), flush=True)
        # Also emit an explicit light (cream) render for direct comparison to the Wispr
        # reference, regardless of the current OS colour scheme.
        prev = config.ui_theme
        config.ui_theme = "light"
        pill.update()
        pill.repaint()
        light_path = ARTIFACT.replace(".png", "_light.png")
        pill.grab().save(light_path, "PNG")
        print("  screenshot: %s (light/cream reference look)" % light_path, flush=True)
        config.ui_theme = prev
        stage_transcribing()

    def stage_transcribing():
        print(">>> set_mode(TRANSCRIBING)", flush=True)
        pill.set_mode(model.TRANSCRIBING)
        check("pill visible in TRANSCRIBING", pill.isVisible())
        QtCore.QTimer.singleShot(500, stage_hidden)

    def stage_hidden():
        print(">>> set_mode(HIDDEN)", flush=True)
        pill.set_mode(model.HIDDEN)
        check("pill hidden after IDLE", not pill.isVisible())
        finish()

    def finish():
        print("\n--- PILL CYCLE RESULT ---", flush=True)
        print("PILL CYCLE %s" % ("PASS" if results["ok"] else "FAIL"), flush=True)
        app.exit(0 if results["ok"] else 1)

    # Let the RECORDING animation build for ~900 ms, then screenshot and continue.
    QtCore.QTimer.singleShot(900, stage_screenshot)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
