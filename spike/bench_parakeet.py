"""Phase 0 benchmark: sherpa-onnx + parakeet-tdt-0.6b-v2 (int8 ONNX).

Measures cold model-load time, warm decode wall-clock (median of 3 after 1 warmup),
computed RTF, and (approx) peak VRAM. Prints a machine-readable RESULT line per clip.

Usage:
  python bench_parakeet.py --provider cpu  --threads 8
  python bench_parakeet.py --provider cuda --threads 8

No emoji anywhere in this file (project convention for .py).
"""
import argparse
import os
import time
import json
import sys

import sherpa_onnx

from bench_common import (
    load_wav_16k_mono,
    timed_runs,
    VramPeakSampler,
    query_total_vram_used_mib,
)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MODEL_DIR = os.path.join(ROOT, "models", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
AUDIO = os.path.join(HERE, "audio")


def build_recognizer(provider, threads):
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=os.path.join(MODEL_DIR, "encoder.int8.onnx"),
        decoder=os.path.join(MODEL_DIR, "decoder.int8.onnx"),
        joiner=os.path.join(MODEL_DIR, "joiner.int8.onnx"),
        tokens=os.path.join(MODEL_DIR, "tokens.txt"),
        num_threads=threads,
        sample_rate=16000,
        feature_dim=128,          # parakeet encoder metadata: feat_dim=128 (not the whisper default 80)
        decoding_method="greedy_search",
        model_type="nemo_transducer",  # required: metadata model_type=EncDecRNNTBPEModel
        provider=provider,
    )


def decode_once(recognizer, samples, sr):
    stream = recognizer.create_stream()
    stream.accept_waveform(sr, samples)
    recognizer.decode_stream(stream)
    return stream.result.text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="cpu", choices=["cpu", "cuda"])
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    clips = [
        ("short_jfk_11s", os.path.join(AUDIO, "jfk.wav")),
        ("long_librispeech_62s", os.path.join(AUDIO, "librispeech_long_62s.wav")),
    ]

    print(f"# engine=parakeet-tdt-0.6b-v2-int8 provider={args.provider} threads={args.threads}")
    base_vram = query_total_vram_used_mib()
    print(f"# baseline_total_vram_mib={base_vram}")

    # Cold load (graph build + weights). This is the number that matters at app startup.
    t0 = time.perf_counter()
    try:
        rec = build_recognizer(args.provider, args.threads)
    except Exception as e:
        print(f"# LOAD_FAILED provider={args.provider}: {type(e).__name__}: {e}")
        sys.exit(2)
    cold_load_s = time.perf_counter() - t0
    print(f"# cold_load_s={cold_load_s:.3f}")
    after_load_vram = query_total_vram_used_mib()
    print(f"# after_load_total_vram_mib={after_load_vram}")

    for name, path in clips:
        samples, sr, dur = load_wav_16k_mono(path)

        sampler = VramPeakSampler()
        sampler.start()
        median_s, all_times, text = timed_runs(
            lambda: decode_once(rec, samples, sr),
            warmup=args.warmup,
            runs=args.runs,
        )
        peak_vram = sampler.stop()
        rtf = median_s / dur
        result = {
            "engine": "parakeet-tdt-0.6b-v2-int8",
            "provider": args.provider,
            "threads": args.threads,
            "clip": name,
            "audio_s": round(dur, 3),
            "cold_load_s": round(cold_load_s, 3),
            "warm_median_s": round(median_s, 4),
            "warm_all_s": [round(t, 4) for t in all_times],
            "rtf": round(rtf, 4),
            "peak_total_vram_mib": peak_vram if args.provider == "cuda" else None,
            "vram_delta_mib": (peak_vram - base_vram) if (args.provider == "cuda" and peak_vram and base_vram) else None,
            "transcript": text,
        }
        print("RESULT " + json.dumps(result))

    print("# done")


if __name__ == "__main__":
    main()
