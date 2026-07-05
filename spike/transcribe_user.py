"""Phase 0 step 3: transcribe the user's own recorded samples with both engines.

Prints duration, RMS (dBFS), and the transcript from Parakeet (CPU) and
faster-whisper distil-large-v3 (CUDA) side by side, one JSON line per sample,
so accuracy on the user's real voice/mic chain can be compared directly.
"""
import glob
import json
import math
import os

import numpy as np

from bench_common import load_wav_16k_mono
from bench_parakeet import build_recognizer, decode_once
from faster_whisper import WhisperModel

HERE = os.path.dirname(os.path.abspath(__file__))
USER_AUDIO = os.path.join(HERE, "audio", "user")


def rms_dbfs(samples):
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    if rms <= 0:
        return float("-inf")
    return 20.0 * math.log10(rms)


def whisper_text(model, path):
    segments, _info = model.transcribe(path, beam_size=1, vad_filter=True, language="en")
    return " ".join(s.text.strip() for s in segments).strip()


def main():
    files = sorted(glob.glob(os.path.join(USER_AUDIO, "*.wav")))
    if not files:
        print("No user samples found in", USER_AUDIO)
        return

    parakeet = build_recognizer("cpu", 8)
    whisper = WhisperModel("distil-large-v3", device="cuda", compute_type="float16")

    for path in files:
        samples, sr, dur = load_wav_16k_mono(path)
        row = {
            "file": os.path.basename(path),
            "audio_s": round(dur, 2),
            "rms_dbfs": round(rms_dbfs(samples), 1),
            "parakeet": decode_once(parakeet, samples, sr),
            "distil_whisper": whisper_text(whisper, path),
        }
        print("SAMPLE " + json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
