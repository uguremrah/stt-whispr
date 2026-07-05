"""Engine-on-file integration test: jfk.wav through the NEW package engine code.

Asserts the known-good transcript for the primary Parakeet engine, and (only when CUDA
is available) for the faster-whisper fallback. Uses the real model on disk; skips with a
clear reason if the model directory is absent so the suite still runs on a bare checkout.
"""
import os

import numpy as np
import pytest
import soundfile as sf

from sttwispr.config import find_default_model_dir

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JFK_WAV = os.path.join(REPO_ROOT, "spike", "audio", "jfk.wav")

EXPECTED_JFK = (
    "And so, my fellow Americans, ask not what your country can do for you, "
    "ask what you can do for your country."
)


def _load_16k_mono(path):
    data, sr = sf.read(path, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    assert sr == 16000, "expected 16 kHz test clip, got %s" % sr
    return np.ascontiguousarray(data, dtype=np.float32), sr


@pytest.mark.skipif(not os.path.isfile(JFK_WAV), reason="jfk.wav not present")
def test_parakeet_transcribes_jfk_exactly():
    model_dir = find_default_model_dir()
    if not model_dir:
        pytest.skip("Parakeet model dir not found")
    from sttwispr.engine.parakeet import ParakeetEngine

    engine = ParakeetEngine(model_dir=model_dir, num_threads=8)
    samples, sr = _load_16k_mono(JFK_WAV)
    text = engine.transcribe(samples, sr)
    assert text == EXPECTED_JFK


def _cuda_available():
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


@pytest.mark.skipif(not os.path.isfile(JFK_WAV), reason="jfk.wav not present")
@pytest.mark.skipif(not _cuda_available(), reason="CUDA not available")
def test_whisper_transcribes_jfk():
    from sttwispr.engine.whisper import WhisperEngine

    engine = WhisperEngine(model="distil-large-v3", device="cuda", compute_type="float16")
    samples, sr = _load_16k_mono(JFK_WAV)
    text = engine.transcribe(samples, sr)
    # Whisper's punctuation differs slightly run-to-run; assert content, not exact string.
    low = text.lower()
    assert "ask not what your country can do for you" in low
    assert "ask what you can do for your country" in low
