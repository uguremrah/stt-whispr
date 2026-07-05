"""WASAPI shared-mode capture -> 16 kHz mono float32 (PLAN D4).

Capture path (documented decision): sounddevice exposes WASAPI's
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM directly via WasapiSettings(auto_convert=True)
(-> PortAudio paWinWasapiAutoConvert). So the PRIMARY path opens a shared-mode stream
at 16 kHz mono with auto_convert=True and Windows converts from the device mix format --
exactly D4, no manual resampling on the happy path. If that open fails (e.g. an endpoint
that refuses the requested format), we FALL BACK to opening at the device-native rate and
resample to 16 kHz once, at stop, with soxr's very-high-quality resampler. The path used
is recorded in the capture metadata (and the health log) so drift is visible.

Never assumes a device supports 16 kHz natively (WhisperWriter's PortAudioError -9997 crash).
Buffers are sanitized against non-finite garbage that some Windows host APIs hand back for a
device that is not actively streaming (fix ported from spike/record_samples.py).

No emoji anywhere in this file (project convention for .py).
"""
import queue
import sys
import time

import numpy as np
import sounddevice as sd
import soxr

TARGET_SR = 16000

# Cap live-level callbacks to ~30 Hz. The audio callback fires far faster (per host
# block); throttling AT THE SOURCE keeps the pill's cross-thread signal from ever
# flooding the Qt event loop (Phase 3 brief), independent of any UI-side coalescing.
_LEVEL_HZ = 30.0
_LEVEL_MIN_INTERVAL = 1.0 / _LEVEL_HZ


def rms_dbfs(samples):
    """RMS level in dBFS, computed in float64 with non-finite samples dropped.

    Some Windows host APIs (MME, or a device mid-dropout) return out-of-range/garbage
    buffers that overflow a float32 square; sanitizing keeps the readout meaningful
    (ported from spike/record_samples.py).
    """
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return float("nan")
    rms = float(np.sqrt(np.mean(np.square(x))))
    if rms <= 1e-9:
        return float("-inf")
    return 20.0 * np.log10(rms)


def _sanitize(samples):
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    return np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)


class Recorder:
    """Start/stop capture from a pinned sounddevice input index.

    Usage:
        rec = Recorder(index).start()
        ...             # user speaks
        samples, meta = rec.stop()   # samples: float32 mono @16 kHz
    meta: {capture_path, stream_sr, xruns}
    """

    def __init__(self, device_index, target_sr=TARGET_SR, native_sr=None, on_level=None):
        self.device_index = device_index
        self.target_sr = target_sr
        self._native_sr_hint = native_sr
        # on_level(rms): optional live-amplitude hook for the recording-indicator pill
        # (Phase 3). Additive and off by default, so record-once / the console `run` path
        # and every existing test are byte-for-byte unaffected. It is the ONLY place with
        # the raw stream, and the audio callback already does near-nothing per block, so a
        # throttled RMS here is the minimal touch. The callable must be thread-safe: it is
        # invoked from the PortAudio callback thread (in production it is a Qt signal.emit,
        # which is thread-safe and queues to the UI thread).
        self._on_level = on_level
        self._last_level_t = 0.0
        self._q = queue.Queue()
        self._stream = None
        self._stream_sr = None
        self._capture_path = None
        self._xruns = 0

    def _callback(self, indata, frames, time_info, status):
        if status:
            # Underruns/overruns are surfaced via the xrun count, not printed per-frame.
            self._xruns += 1
        self._q.put(indata.copy())
        if self._on_level is not None:
            now = time.monotonic()
            if now - self._last_level_t >= _LEVEL_MIN_INTERVAL:
                self._last_level_t = now
                try:
                    x = np.asarray(indata, dtype=np.float64).reshape(-1)
                    x = x[np.isfinite(x)]
                    rms = float(np.sqrt(np.mean(np.square(x)))) if x.size else 0.0
                    self._on_level(rms)
                except Exception:
                    # A UI hook must never take the audio callback down.
                    pass

    def start(self):
        # PRIMARY: WASAPI shared mode + AUTOCONVERTPCM at 16 kHz mono (D4).
        try:
            self._stream = sd.InputStream(
                samplerate=self.target_sr,
                channels=1,
                dtype="float32",
                device=self.device_index,
                callback=self._callback,
                extra_settings=sd.WasapiSettings(auto_convert=True),
            )
            self._stream.start()
            self._stream_sr = self.target_sr
            self._capture_path = "wasapi_autoconvert_16k"
            return self
        except Exception as primary_err:
            self._fallback_start(primary_err)
            return self

    def _fallback_start(self, primary_err):
        # FALLBACK: capture at device-native rate, resample with soxr at stop.
        native = self._native_sr_hint
        if native is None:
            try:
                info = sd.query_devices(self.device_index)
                native = int(info["default_samplerate"])
            except Exception:
                native = self.target_sr
        native = int(native)
        print(
            "  (capture: AUTOCONVERTPCM path failed (%s); falling back to native %d Hz + soxr)"
            % (type(primary_err).__name__, native),
            file=sys.stderr,
        )
        self._stream = sd.InputStream(
            samplerate=native,
            channels=1,
            dtype="float32",
            device=self.device_index,
            callback=self._callback,
        )
        self._stream.start()
        self._stream_sr = native
        self._capture_path = "native_%dhz_soxr16k" % native

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
        chunks = []
        while not self._q.empty():
            chunks.append(self._q.get())
        if chunks:
            samples = np.concatenate(chunks, axis=0).reshape(-1).astype(np.float32)
        else:
            samples = np.zeros(0, dtype=np.float32)
        samples = _sanitize(samples)

        if self._stream_sr and self._stream_sr != self.target_sr and samples.size:
            samples = soxr.resample(samples, self._stream_sr, self.target_sr, quality="VHQ")
            samples = _sanitize(samples).astype(np.float32)

        meta = {
            "capture_path": self._capture_path,
            "stream_sr": self._stream_sr,
            "xruns": self._xruns,
        }
        return samples, meta
