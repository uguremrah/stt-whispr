"""Per-utterance health log (PLAN D12).

Append-only JSONL at %APPDATA%\\stt-wispr\\health.jsonl. One line per pipeline run
makes AGC drift, device drift, and latency creep VISIBLE over weeks instead of
mysterious -- the whole point of the project is accuracy stability, and you cannot
debug drift you never recorded. Never rewrites or truncates; only appends.

No emoji anywhere in this file (project convention for .py).
"""
import json
import os
import time

from .config import app_dir

# Field order documents the D12 schema. Every entry carries exactly these keys.
FIELDS = (
    "ts",
    "device_id",
    "device_name",
    "rms_dbfs",
    "audio_s",
    "vad_trimmed_s",
    "decode_ms",
    "engine",
    "chars_out",
)


def health_path():
    return os.path.join(app_dir(), "health.jsonl")


def make_record(
    device_id,
    device_name,
    rms_dbfs,
    audio_s,
    vad_trimmed_s,
    decode_ms,
    engine,
    chars_out,
    extra=None,
):
    """Build a D12 record. ts is an ISO-8601 local timestamp with offset."""
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "device_id": device_id,
        "device_name": device_name,
        "rms_dbfs": _round(rms_dbfs, 1),
        "audio_s": _round(audio_s, 3),
        "vad_trimmed_s": _round(vad_trimmed_s, 3),
        "decode_ms": _round(decode_ms, 1),
        "engine": engine,
        "chars_out": int(chars_out),
    }
    if extra:
        rec.update(extra)
    return rec


def append(record, path=None):
    """Append one JSON line. Creates the file/dir if missing."""
    path = path or health_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def _round(value, ndigits):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    if f != f or f in (float("inf"), float("-inf")):
        # JSON has no NaN/Inf; store as a string so the line stays valid JSON.
        return str(f)
    return round(f, ndigits)
