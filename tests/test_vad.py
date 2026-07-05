"""Silero VAD trim/reject tests (PLAN D5). Uses the vendored onnx model, no torch."""
import os

import numpy as np
import pytest
import soundfile as sf

from sttwispr import vad as vadmod

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JFK_WAV = os.path.join(REPO_ROOT, "spike", "audio", "jfk.wav")


def test_silence_is_rejected_as_empty():
    silence = np.zeros(16000, dtype=np.float32)  # 1 s of digital silence
    trimmed, is_empty, trimmed_out_s = vadmod.trim(silence)
    assert is_empty is True


def test_empty_buffer_is_empty():
    trimmed, is_empty, _ = vadmod.trim(np.zeros(0, dtype=np.float32))
    assert is_empty is True


@pytest.mark.skipif(not os.path.isfile(JFK_WAV), reason="jfk.wav not present")
def test_speech_is_not_empty_and_gets_trimmed():
    data, sr = sf.read(JFK_WAV, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    # Pad with 0.5 s silence head and tail; expect it to be trimmed back down.
    pad = np.zeros(sr // 2, dtype=np.float32)
    padded = np.concatenate([pad, data.astype(np.float32), pad])
    trimmed, is_empty, trimmed_out_s = vadmod.trim(padded)
    assert is_empty is False
    assert trimmed_out_s > 0.0
    assert len(trimmed) < len(padded)
