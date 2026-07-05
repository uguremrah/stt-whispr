"""stt-wispr CLI (Phases 1-2).

  python -m sttwispr devices      list capture endpoints, flag the pinned match
  python -m sttwispr record-once  full pipeline: pinned WASAPI capture -> Silero trim
                                  -> engine -> cleanup -> stdout + clipboard + health log
  python -m sttwispr run          foreground dictation loop: global hotkey (Ctrl+Shift+U)
                                  -> record -> transcribe -> inject into the focused app.
                                  Ctrl+C to quit. (Tray/autostart is Phase 3.)

Device loss is reported LOUDLY and never falls back silently (PLAN D3).

No emoji anywhere in this file (project convention for .py).
"""
import argparse
import sys
import time

from . import clipboard
from . import health
from . import vad as vadmod
from .config import load_config, load_corrections, config_path, corrections_path
from .devices import (
    DeviceMonitor,
    enumerate_capture_endpoints,
    find_pinned_endpoint,
    resolve_capture_device,
)
from .engine import load_engine
from .recorder import Recorder, TARGET_SR, rms_dbfs


def _utf8_stdout():
    # Device/endpoint names contain non-cp1252 characters (Turkish locale); force UTF-8
    # so printing them never raises a charmap error.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def cmd_devices(config):
    endpoints = enumerate_capture_endpoints(config.device_match)
    print("Capture endpoints (WASAPI), pin = %r:" % config.device_match)
    if not endpoints:
        print("  (none found)")
    for e in endpoints:
        mark = " <== PINNED MATCH" if e.matches_pin else ""
        if e.matches_pin and not e.is_active:
            mark = " <== pin matches but NOT ACTIVE (%s)" % e.state
        print("  [%-10s] %s%s" % (e.state, e.name, mark))
        print("               id=%s" % e.id)

    pinned = find_pinned_endpoint(config.device_match)
    print()
    if pinned is None:
        print("PIN RESULT: no capture endpoint matches %r." % config.device_match)
    elif not pinned.is_active:
        print("PIN RESULT: %r matches %r but is %s (NOT active)."
              % (pinned.name, config.device_match, pinned.state))
    else:
        print("PIN RESULT: pinned to ACTIVE endpoint %r." % pinned.name)

    resolved = resolve_capture_device(config.device_match)
    if resolved is None:
        print("CAPTURE INDEX: no sounddevice input device matches the pin.")
    else:
        idx, name, native_sr = resolved
        print("CAPTURE INDEX: sounddevice [%d] %r (native_sr=%g)" % (idx, name, native_sr))


def cmd_record_once(config):
    # 1. Pin the device up front. No silent fallback (D3): refuse loudly if absent.
    pinned = find_pinned_endpoint(config.device_match)
    if pinned is None:
        print("DEVICE ERROR: no capture endpoint matches pin %r. Refusing to record "
              "(no silent fallback, PLAN D3)." % config.device_match, file=sys.stderr)
        return 2
    if not pinned.is_active:
        print("DEVICE ERROR: pinned endpoint %r is %s, not Active. Refusing to record "
              "(no silent fallback, PLAN D3)." % (pinned.name, pinned.state), file=sys.stderr)
        return 2

    resolved = resolve_capture_device(config.device_match)
    if resolved is None:
        print("DEVICE ERROR: pinned endpoint %r has no matching sounddevice input index."
              % pinned.name, file=sys.stderr)
        return 2
    device_index, sd_name, native_sr = resolved
    print("Pinned device: %r (endpoint active, sounddevice index %d, native_sr=%g)"
          % (pinned.name, device_index, native_sr))

    # 2. Watch for device loss during the whole run (D3).
    monitor = DeviceMonitor(
        config.device_match,
        on_lost=lambda: print("\n*** DEVICE LOST: pinned mic dropped off the endpoint list. ***",
                              file=sys.stderr),
        on_restored=lambda: print("\n*** DEVICE RESTORED: pinned mic is active again. ***",
                                  file=sys.stderr),
    ).start()

    try:
        # 3. Load the engine (may take ~1-2 s cold).
        print("Loading engine %r ..." % config.engine)
        engine = load_engine(config)

        # 4. Record until Enter.
        print("Press Enter to START recording ...", end="", flush=True)
        input()
        rec = Recorder(device_index, native_sr=int(native_sr)).start()
        print("Recording... press Enter to STOP.", end="", flush=True)
        input()
        samples, meta = rec.stop()

        audio_s = len(samples) / TARGET_SR
        level = rms_dbfs(samples)
        print("Captured %.2f s at %d Hz (rms=%.1f dBFS, capture_path=%s, xruns=%d)"
              % (audio_s, TARGET_SR, level, meta["capture_path"], meta["xruns"]))

        device_lost = monitor.device_lost

        # 5. Silero VAD trim + empty rejection (D5).
        trimmed, is_empty, trimmed_out_s = vadmod.trim(
            samples,
            threshold=config.vad_threshold,
            min_speech_ms=config.vad_min_speech_ms,
            speech_pad_ms=config.vad_speech_pad_ms,
        )

        text = ""
        decode_ms = 0.0
        if is_empty:
            print("\nEMPTY UTTERANCE: no speech above VAD threshold; nothing transcribed.")
        else:
            corrections = load_corrections()
            t0 = time.perf_counter()
            raw = engine.transcribe(trimmed, TARGET_SR)
            decode_ms = (time.perf_counter() - t0) * 1000.0
            from . import cleanup
            text = cleanup.clean(raw, replacements=corrections)
            print("\n--- TRANSCRIPT ---")
            print(text)
            print("------------------")
            if clipboard.set_text(text):
                print("(copied to clipboard)")
            else:
                print("(clipboard copy failed; transcript is above for manual copy)")

        # 6. Health log (D12) -- one line every run, empty rejections included.
        record = health.make_record(
            device_id=pinned.id,
            device_name=pinned.name,
            rms_dbfs=level,
            audio_s=audio_s,
            vad_trimmed_s=trimmed_out_s,
            decode_ms=decode_ms,
            engine=getattr(engine, "name", config.engine),
            chars_out=len(text),
            extra={
                "capture_path": meta["capture_path"],
                "xruns": meta["xruns"],
                "empty": bool(is_empty),
                "device_lost_during_run": bool(device_lost),
            },
        )
        path = health.append(record)
        print("(health: appended 1 line to %s)" % path)

        if device_lost:
            print("\n*** WARNING: the pinned device was lost during this run. Treat the "
                  "transcript above with suspicion and re-record. ***", file=sys.stderr)
            return 3
        return 0
    finally:
        monitor.stop()


def cmd_run(config):
    # Load the engine ONCE, warm, and keep it resident for the whole session (D6):
    # ~1.3 s cold load must not be paid per hotkey press.
    print("Loading engine %r (kept warm for the session) ..." % config.engine)
    engine = load_engine(config)
    print("Engine ready. Hotkey: %s (hold = push-to-talk, tap = toggle)."
          % "+".join([m.capitalize() for m in config.hotkey_modifiers] + [config.hotkey_key.upper()]))
    import os
    from .app_core import run_app
    # STTWISPR_SEE_INJECTED=1 is a test-only hook: it makes the hook react to injected
    # (SendInput) events so an automated driver can synthesize the hotkey. Production
    # leaves it unset -> injected events are ignored (gotcha #2).
    ignore_injected = os.environ.get("STTWISPR_SEE_INJECTED") != "1"
    return run_app(config, engine, ignore_injected=ignore_injected)


def main(argv=None):
    _utf8_stdout()
    parser = argparse.ArgumentParser(prog="sttwispr", description="Local dictation pipeline (Phases 1-2).")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("devices", help="list capture endpoints and flag the pinned match")
    # Accept both spellings for the pipeline command.
    sub.add_parser("record-once", help="record once, run the full pipeline")
    sub.add_parser("record_once", help=argparse.SUPPRESS)
    sub.add_parser("run", help="foreground dictation loop: hotkey -> record -> inject")
    args = parser.parse_args(argv)

    config = load_config()
    print("(config: %s ; corrections: %s)" % (config_path(), corrections_path()), file=sys.stderr)

    if args.command == "devices":
        cmd_devices(config)
        return 0
    if args.command in ("record-once", "record_once"):
        return cmd_record_once(config)
    if args.command == "run":
        return cmd_run(config)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
