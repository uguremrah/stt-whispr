"""Record real dictation samples for Phase 0 WER eyeballing.

Lists input devices with indices/names, lets the user pick one (default: the first
device whose name contains "JBL WAVE BEAM"), then records N numbered 16 kHz mono s16
WAV files to spike/audio/user/ with press-Enter start / press-Enter stop. Prints RMS
level (dBFS) per sample so the user can sanity-check capture levels.

This is a spike helper, NOT the app's recorder. Phase 1 replaces this with a pinned
WASAPI endpoint + IMMNotificationClient (PLAN D3/D4). Here sounddevice/PortAudio is
enough to capture selectable-device 16 kHz mono for accuracy testing.

Usage:
  python record_samples.py                 # interactive: pick device, record 10
  python record_samples.py --count 3
  python record_samples.py --device 5      # force a device index, skip the prompt
  python record_samples.py --list          # just print devices and exit
  python record_samples.py --self-test     # record 0.5 s silently (no prompts) and exit

No emoji anywhere in this file (project convention for .py).
"""
import argparse
import os
import sys
import queue

import numpy as np
import sounddevice as sd
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "audio", "user")
TARGET_SR = 16000
DEFAULT_DEVICE_MATCH = "JBL WAVE BEAM"


def list_input_devices():
    """Return list of (index, name, max_in, default_sr) for input-capable devices."""
    devices = sd.query_devices()
    rows = []
    for idx, d in enumerate(devices):
        if d.get("max_input_channels", 0) > 0:
            rows.append((idx, d["name"], d["max_input_channels"], int(d["default_samplerate"])))
    return rows


def print_devices(rows, default_idx=None):
    print("Input devices:")
    for idx, name, ch, sr in rows:
        mark = "  <- default pick" if idx == default_idx else ""
        print(f"  [{idx:>2}] {name}  (in_ch={ch}, native_sr={sr}){mark}")


def pick_default_index(rows):
    for idx, name, _ch, _sr in rows:
        if DEFAULT_DEVICE_MATCH.lower() in name.lower():
            return idx
    return rows[0][0] if rows else None


def rms_dbfs(samples_float32):
    if len(samples_float32) == 0:
        return float("-inf")
    # Compute in float64 and drop non-finite samples: some Windows host APIs (MME) can
    # hand back out-of-range/garbage buffers for a device that is not actively streaming,
    # which overflows a float32 square. Sanitizing keeps the level readout meaningful.
    x = np.asarray(samples_float32, dtype=np.float64)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return float("nan")
    rms = float(np.sqrt(np.mean(np.square(x))))
    if rms <= 1e-9:
        return float("-inf")
    return 20.0 * np.log10(rms)


def record_until_enter(device_idx):
    """Record from device_idx until the user presses Enter. Returns float32 mono @16k."""
    q = queue.Queue()

    def callback(indata, frames, time_info, status):
        if status:
            print(f"  (stream status: {status})", file=sys.stderr)
        q.put(indata.copy())

    print("  Press Enter to START recording...", end="", flush=True)
    input()
    with sd.InputStream(
        samplerate=TARGET_SR,
        channels=1,
        dtype="float32",
        device=device_idx,
        callback=callback,
    ):
        print("  Recording... press Enter to STOP.", end="", flush=True)
        input()
    chunks = []
    while not q.empty():
        chunks.append(q.get())
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks, axis=0).reshape(-1).astype(np.float32)


def self_test(device_idx):
    """Non-interactive: capture 0.5 s and write one WAV. Proves device selection works."""
    os.makedirs(OUT_DIR, exist_ok=True)
    dur = 0.5
    print(f"[self-test] capturing {dur}s from device index {device_idx}...")
    audio = sd.rec(int(dur * TARGET_SR), samplerate=TARGET_SR, channels=1,
                   dtype="float32", device=device_idx)
    sd.wait()
    audio = audio.reshape(-1).astype(np.float32)
    path = os.path.join(OUT_DIR, "selftest.wav")
    sf.write(path, audio, TARGET_SR, subtype="PCM_16")
    print(f"[self-test] wrote {path}  ({len(audio)} samples, {len(audio)/TARGET_SR:.2f}s, "
          f"RMS={rms_dbfs(audio):.1f} dBFS)")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=10, help="number of samples to record")
    ap.add_argument("--device", type=int, default=None, help="input device index (skip prompt)")
    ap.add_argument("--prefix", default="sample", help="output filename prefix")
    ap.add_argument("--list", action="store_true", help="list input devices and exit")
    ap.add_argument("--self-test", action="store_true",
                    help="record 0.5s non-interactively (verify device selection) and exit")
    args = ap.parse_args()

    rows = list_input_devices()
    if not rows:
        print("No input-capable devices found.", file=sys.stderr)
        sys.exit(1)

    default_idx = pick_default_index(rows)

    if args.list:
        print_devices(rows, default_idx)
        return

    device_idx = args.device if args.device is not None else default_idx

    if args.self_test:
        print_devices(rows, default_idx)
        self_test(device_idx)
        return

    print_devices(rows, default_idx)
    if args.device is None:
        raw = input(f"Device index [Enter = {default_idx}]: ").strip()
        if raw:
            device_idx = int(raw)

    chosen = next((n for i, n, _c, _s in rows if i == device_idx), "?")
    print(f"Using device [{device_idx}] {chosen}")
    os.makedirs(OUT_DIR, exist_ok=True)

    for n in range(1, args.count + 1):
        print(f"\n--- Sample {n}/{args.count} ---")
        audio = record_until_enter(device_idx)
        if len(audio) == 0:
            print("  Empty capture, skipping.")
            continue
        path = os.path.join(OUT_DIR, f"{args.prefix}_{n:02d}.wav")
        sf.write(path, audio, TARGET_SR, subtype="PCM_16")
        dur = len(audio) / TARGET_SR
        print(f"  Saved {path}  ({dur:.2f}s, RMS={rms_dbfs(audio):.1f} dBFS)")
        if rms_dbfs(audio) < -45:
            print("  WARNING: very low level (<-45 dBFS) - check the mic / device pick.")

    print(f"\nDone. Files in {OUT_DIR}")


if __name__ == "__main__":
    main()
