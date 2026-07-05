"""Silero VAD trim + empty-utterance rejection (PLAN D5).

Runs the Silero VAD ONNX model on the already-pinned onnxruntime 1.27.0 -- NO torch.
The standalone `silero-vad` pip package drags torch + torchaudio (multi-GB) and would
downgrade setuptools (verified via pip --dry-run during Phase 1 setup), so instead we
vendor only the ~2.3 MB silero_vad.onnx (extracted from that wheel, no code) into
assets/ and drive it directly.

Used for TRIM and REJECT only, never chunking (D5): we detect leading/trailing silence,
keep a small pad around speech, and reject utterances with too little speech. The model
is stateful and processes fixed 512-sample windows (32 ms) at 16 kHz.

No emoji anywhere in this file (project convention for .py).
"""
import os

import numpy as np
import onnxruntime as ort

_MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "silero_vad.onnx")

# Silero VAD @16 kHz: 512 new samples per window => 32 ms per speech-probability
# frame. The model also requires 64 samples of CONTEXT prepended to each window
# (input tensor = 64 + 512 = 576 samples); the context is the last 64 samples of the
# previous window. Omitting the context makes the model output ~0 on real speech
# (verified during Phase 1 against the silero-vad OnnxWrapper reference).
_WINDOW = 512
_CONTEXT = 64
_SR = 16000
_MS_PER_WINDOW = 1000.0 * _WINDOW / _SR  # 32.0


class SileroVAD:
    """Thin onnxruntime wrapper around the vendored silero_vad.onnx model."""

    def __init__(self, model_path=None):
        path = model_path or _MODEL_PATH
        if not os.path.isfile(path):
            raise FileNotFoundError(
                "Silero VAD model not found at %s. It ships as package data; a broken "
                "install is the usual cause." % path
            )
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._sess = ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])
        self._sr = np.array(_SR, dtype=np.int64)

    def speech_probs(self, samples):
        """Return one speech probability in [0,1] per 512-sample window."""
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        n = len(samples)
        state = np.zeros((2, 1, 128), dtype=np.float32)
        context = np.zeros((1, _CONTEXT), dtype=np.float32)
        probs = []
        for start in range(0, n, _WINDOW):
            chunk = samples[start:start + _WINDOW]
            if len(chunk) < _WINDOW:
                chunk = np.pad(chunk, (0, _WINDOW - len(chunk)))
            # Prepend the 64-sample context to form the 576-sample model input.
            x = np.concatenate([context, chunk.reshape(1, _WINDOW)], axis=1).astype(np.float32)
            out, state = self._sess.run(
                ["output", "stateN"], {"input": x, "state": state, "sr": self._sr}
            )
            context = x[:, -_CONTEXT:]
            probs.append(float(out[0, 0]))
        return np.asarray(probs, dtype=np.float32)


def trim(samples, vad=None, threshold=0.5, min_speech_ms=250, speech_pad_ms=120):
    """Trim leading/trailing silence; flag empty utterances.

    Returns (trimmed_samples, is_empty, trimmed_out_s):
      - trimmed_samples: float32 mono @16 kHz, silence-trimmed (original if empty)
      - is_empty: True when total detected speech < min_speech_ms (REJECT, per D5)
      - trimmed_out_s: seconds removed from the ORIGINAL by trimming
    """
    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    orig_s = len(samples) / _SR
    if len(samples) == 0:
        return samples, True, 0.0

    if vad is None:
        vad = SileroVAD()
    probs = vad.speech_probs(samples)
    speech = probs >= threshold
    speech_idx = np.nonzero(speech)[0]

    total_speech_ms = float(speech.sum()) * _MS_PER_WINDOW
    if speech_idx.size == 0 or total_speech_ms < min_speech_ms:
        return samples, True, 0.0

    pad_win = int(round(speech_pad_ms / _MS_PER_WINDOW))
    first = max(0, int(speech_idx[0]) - pad_win)
    last = min(len(probs), int(speech_idx[-1]) + 1 + pad_win)

    start_sample = first * _WINDOW
    end_sample = min(len(samples), last * _WINDOW)
    trimmed = samples[start_sample:end_sample]
    trimmed_out_s = orig_s - (len(trimmed) / _SR)
    return trimmed, False, trimmed_out_s
