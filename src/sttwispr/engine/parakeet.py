"""Parakeet TDT 0.6b-v2 int8 via sherpa-onnx, CPU (PLAN D1, primary engine).

Loader gotcha (proven in spike/bench_parakeet.py and BENCHMARK.md): this model REQUIRES
model_type="nemo_transducer" AND feature_dim=128. The from_transducer defaults
(model_type="transducer", feature_dim=80) fail with a misleading
"'vocab_size' does not exist in the metadata" error. Do not change these two values.

Batch-decodes the whole utterance (D6). Warm decode of an 11 s clip is ~0.3 s on CPU.

No emoji anywhere in this file (project convention for .py).
"""
import os

import numpy as np
import sherpa_onnx


class ParakeetEngine:
    def __init__(self, model_dir, num_threads=8):
        if not model_dir or not os.path.isdir(model_dir):
            raise FileNotFoundError(
                "Parakeet model_dir not found: %r. Set [parakeet].model_dir in config.toml "
                "or the STTWISPR_MODEL_DIR env var to the sherpa-onnx Parakeet directory." % model_dir
            )
        self.name = "parakeet"
        self.model_dir = model_dir
        self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=os.path.join(model_dir, "encoder.int8.onnx"),
            decoder=os.path.join(model_dir, "decoder.int8.onnx"),
            joiner=os.path.join(model_dir, "joiner.int8.onnx"),
            tokens=os.path.join(model_dir, "tokens.txt"),
            num_threads=num_threads,
            sample_rate=16000,
            feature_dim=128,               # PLAN gotcha: parakeet feat_dim=128, not 80
            decoding_method="greedy_search",
            model_type="nemo_transducer",  # PLAN gotcha: required for this model
            provider="cpu",
        )

    def transcribe(self, samples, sr):
        if sr != 16000:
            raise ValueError("ParakeetEngine expects 16000 Hz, got %s" % sr)
        samples = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
        if samples.size == 0:
            return ""
        stream = self._rec.create_stream()
        stream.accept_waveform(sr, samples)
        self._rec.decode_stream(stream)
        return stream.result.text.strip()
