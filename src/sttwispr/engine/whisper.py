"""faster-whisper fallback engine (PLAN D2, config-switchable).

Applies the verified D2 mitigations: beam_size=1 (greedy hallucinates least),
condition_on_previous_text=False, language pinned to English. Our pipeline already
runs Silero VAD trim (vad.py, D5), so faster-whisper's internal vad_filter is left OFF
here to avoid double-trimming already-trimmed audio.

Needs CUDA + the pip nvidia-cublas/cudnn/nvrtc wheels; their bin/ dirs are added to the
Windows DLL search path at construction (ported from spike/bench_common.add_cuda_dll_dirs).

No emoji anywhere in this file (project convention for .py).
"""
import os

import numpy as np


def _add_cuda_dll_dirs():
    """Add pip nvidia-* wheel bin dirs to the Windows DLL search path.

    ctranslate2 (faster-whisper backend) needs cublas/cudnn/nvrtc DLLs at runtime.
    """
    import importlib.util

    added = []
    spec = importlib.util.find_spec("ctranslate2")
    if spec is None or spec.origin is None:
        return added
    site = os.path.dirname(spec.origin)
    nvidia_root = os.path.join(os.path.dirname(site), "nvidia")
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        d = os.path.join(nvidia_root, sub, "bin")
        if os.path.isdir(d):
            os.add_dll_directory(d)
            added.append(d)
    return added


class WhisperEngine:
    def __init__(self, model="distil-large-v3", device="cuda", compute_type="float16", beam_size=1):
        if device == "cuda":
            _add_cuda_dll_dirs()
        from faster_whisper import WhisperModel

        self.name = "whisper:%s" % model
        self.beam_size = int(beam_size)
        self._model = WhisperModel(model, device=device, compute_type=compute_type)
        # Guard against silent CPU fallback (do not assert -- report via attribute).
        self.actual_device = getattr(self._model.model, "device", device)

    def transcribe(self, samples, sr):
        if sr != 16000:
            raise ValueError("WhisperEngine expects 16000 Hz, got %s" % sr)
        samples = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
        if samples.size == 0:
            return ""
        segments, _info = self._model.transcribe(
            samples,
            language="en",
            beam_size=self.beam_size,
            condition_on_previous_text=False,
            vad_filter=False,  # pipeline already ran Silero VAD trim (D5)
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
