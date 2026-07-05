"""Shared helpers for the Phase 0 STT benchmarks.

No emoji anywhere in this file (project convention for .py).
"""
import os
import subprocess
import threading
import time
import statistics
import soundfile as sf
import numpy as np


def load_wav_16k_mono(path):
    """Return (float32 mono samples in [-1,1], sample_rate, duration_s)."""
    data, sr = sf.read(path, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != 16000:
        raise ValueError(f"{path}: expected 16000 Hz, got {sr}")
    return np.ascontiguousarray(data, dtype=np.float32), sr, len(data) / sr


def median_of(times):
    return statistics.median(times)


def timed_runs(fn, warmup=1, runs=3):
    """Run fn() warmup times (untimed) then runs times (timed).

    fn must return the decode result text. Returns (median_s, all_times, last_text).
    """
    for _ in range(warmup):
        fn()
    times = []
    text = None
    for _ in range(runs):
        t0 = time.perf_counter()
        text = fn()
        times.append(time.perf_counter() - t0)
    return median_of(times), times, text


def query_total_vram_used_mib():
    """Total GPU memory.used across all processes, in MiB (WDDM: per-process is N/A)."""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True,
        )
        return int(out.strip().splitlines()[0])
    except Exception:
        return None


class VramPeakSampler:
    """Polls total GPU memory.used in a background thread; records baseline and peak.

    Under Windows WDDM nvidia-smi cannot report per-process VRAM (shows N/A), so this
    measures TOTAL board usage. Report peak and (peak - baseline) as an approximation of
    the model's footprint; other GPU apps (browser, desktop) inflate the absolute number.
    """

    def __init__(self, interval_s=0.05):
        self.interval_s = interval_s
        self.peak = 0
        self._stop = threading.Event()
        self._thread = None

    def _poll(self):
        while not self._stop.is_set():
            v = query_total_vram_used_mib()
            if v is not None and v > self.peak:
                self.peak = v
            time.sleep(self.interval_s)

    def start(self):
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        return self.peak


def add_cuda_dll_dirs():
    """Add pip nvidia-* wheel bin dirs to the Windows DLL search path.

    ctranslate2 (faster-whisper backend) needs cublas/cudnn/nvrtc DLLs at runtime.
    """
    import importlib.util

    added = []
    site = os.path.dirname(importlib.util.find_spec("ctranslate2").origin)
    nvidia_root = os.path.join(os.path.dirname(site), "nvidia")
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        d = os.path.join(nvidia_root, sub, "bin")
        if os.path.isdir(d):
            os.add_dll_directory(d)
            added.append(d)
    return added
