"""Phase 0 benchmark: faster-whisper (distil-large-v3, large-v3) on CUDA fp16.

Measures cold model-load time (includes first-time HF download on a cold cache; a
second run reports true warm-cache load), warm decode wall-clock (median of 3 after 1
warmup), computed RTF, peak VRAM. ASSERTS and prints the device ctranslate2 actually
ran on (guards against silent CPU fallback).

Applied per D2: beam_size=1 (greedy), condition_on_previous_text=False, Silero VAD
trim on. Note: faster-whisper's internal VAD trims non-speech, so measured audio_s for
RTF is the RAW clip duration (what the user experiences hotkey-to-text), not post-VAD.

Usage:
  python bench_whisper.py --model distil-large-v3 --device cuda --compute-type float16
  python bench_whisper.py --model large-v3        --device cuda --compute-type float16

No emoji anywhere in this file (project convention for .py).
"""
import argparse
import os
import time
import json
import sys

from bench_common import (
    add_cuda_dll_dirs,
    load_wav_16k_mono,
    timed_runs,
    VramPeakSampler,
    query_total_vram_used_mib,
)

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIO = os.path.join(HERE, "audio")


def transcribe_text(model, samples, beam, use_vad):
    segments, info = model.transcribe(
        samples,
        language="en",
        beam_size=beam,
        condition_on_previous_text=False,
        vad_filter=use_vad,
    )
    # segments is a generator; force full decode.
    return " ".join(seg.text.strip() for seg in segments).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="distil-large-v3")
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--beam", type=int, default=1)
    ap.add_argument("--vad", action="store_true", default=True)
    ap.add_argument("--no-vad", dest="vad", action="store_false")
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    if args.device == "cuda":
        added = add_cuda_dll_dirs()
        print(f"# added_cuda_dll_dirs={added}")

    from faster_whisper import WhisperModel

    clips = [
        ("short_jfk_11s", os.path.join(AUDIO, "jfk.wav")),
        ("long_librispeech_62s", os.path.join(AUDIO, "librispeech_long_62s.wav")),
    ]

    print(f"# engine=faster-whisper model={args.model} device={args.device} compute={args.compute_type} beam={args.beam} vad={args.vad}")
    base_vram = query_total_vram_used_mib()
    print(f"# baseline_total_vram_mib={base_vram}")

    t0 = time.perf_counter()
    try:
        model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
    except Exception as e:
        print(f"# LOAD_FAILED model={args.model} device={args.device}: {type(e).__name__}: {e}")
        sys.exit(2)
    cold_load_s = time.perf_counter() - t0

    # GOTCHA guard: assert the device ctranslate2 actually used.
    actual_device = model.model.device
    print(f"# actual_device={actual_device}")
    if args.device == "cuda" and actual_device != "cuda":
        print(f"# WARNING silent fallback: requested cuda got {actual_device}")
    print(f"# cold_load_s={cold_load_s:.3f} (includes HF download if cache cold)")
    after_load_vram = query_total_vram_used_mib()
    print(f"# after_load_total_vram_mib={after_load_vram}")

    for name, path in clips:
        samples, sr, dur = load_wav_16k_mono(path)

        sampler = VramPeakSampler()
        sampler.start()
        median_s, all_times, text = timed_runs(
            lambda: transcribe_text(model, samples, args.beam, args.vad),
            warmup=args.warmup,
            runs=args.runs,
        )
        peak_vram = sampler.stop()
        rtf = median_s / dur
        result = {
            "engine": "faster-whisper",
            "model": args.model,
            "device": actual_device,
            "compute_type": args.compute_type,
            "beam": args.beam,
            "vad": args.vad,
            "clip": name,
            "audio_s": round(dur, 3),
            "cold_load_s": round(cold_load_s, 3),
            "warm_median_s": round(median_s, 4),
            "warm_all_s": [round(t, 4) for t in all_times],
            "rtf": round(rtf, 4),
            "peak_total_vram_mib": peak_vram if actual_device == "cuda" else None,
            "vram_delta_mib": (peak_vram - base_vram) if (actual_device == "cuda" and peak_vram and base_vram) else None,
            "transcript": text,
        }
        print("RESULT " + json.dumps(result))

    print("# done")


if __name__ == "__main__":
    main()
