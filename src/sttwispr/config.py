"""Configuration: config.toml + corrections.toml under %APPDATA%\\stt-wispr.

Both files are created with commented defaults on first run and never overwritten
after that. Reading uses stdlib tomllib (Python 3.11+); we write the default text
literally so the comments survive (tomllib is read-only, and a round-trip writer
would strip them). Every value is local; nothing here ever leaves the machine.

No emoji anywhere in this file (project convention for .py).
"""
import os
import tomllib

APP_DIR_NAME = "stt-wispr"

# Written verbatim on first run. Keep the comments -- they are the only in-product
# documentation of what each knob does.
DEFAULT_CONFIG_TOML = """\
# stt-wispr configuration (auto-created on first run). Edit and restart.
# All settings are local; no value here ever leaves this machine.

# Substring matched (case-insensitive) against WASAPI capture endpoint friendly
# names to PIN the microphone. The pinned device is NEVER silently swapped
# (PLAN D3): if no ACTIVE endpoint matches, recording refuses loudly rather than
# falling back to the laptop far-field array -- the prime suspect for the previous
# setup's silent accuracy degradation.
device_match = "JBL WAVE BEAM"

# Active STT engine: "parakeet" (primary, sherpa-onnx CPU int8) or
# "whisper" (config-switchable faster-whisper CUDA fallback, PLAN D1/D2).
engine = "parakeet"

[parakeet]
# Directory containing encoder.int8.onnx / decoder.int8.onnx / joiner.int8.onnx /
# tokens.txt. Leave empty to auto-detect the repo's models/ directory.
model_dir = ""
num_threads = 8

[whisper]
# faster-whisper fallback (PLAN D2). Requires CUDA + the nvidia-* wheels.
# Config applied per D2: beam_size=1, condition_on_previous_text disabled.
model = "distil-large-v3"
device = "cuda"
compute_type = "float16"
beam_size = 1

[vad]
# Silero VAD trim/reject thresholds (PLAN D5). Trim leading/trailing silence and
# reject empty utterances only -- never chunk the utterance.
threshold = 0.5
min_speech_ms = 250
speech_pad_ms = 120
"""

DEFAULT_CORRECTIONS_TOML = """\
# Personal dictionary (PLAN D11). Applied after filler removal and title fixes,
# before whitespace normalization. Each key is matched as a whole word
# (case-insensitive, word boundaries) and replaced with its value.
[replacements]
# "recieve" = "receive"
# "parakeet" = "Parakeet"
"""


def app_dir():
    """Return %APPDATA%\\stt-wispr, creating it if needed."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, APP_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def config_path():
    return os.path.join(app_dir(), "config.toml")


def corrections_path():
    return os.path.join(app_dir(), "corrections.toml")


def _write_if_absent(path, text):
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return True
    return False


def find_default_model_dir():
    """Locate the Parakeet model dir without a hard-coded absolute path.

    Order: env override, then walk up from this package file looking for
    models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8 (works for an editable
    install rooted in the repo), then the same under the current working dir.
    Returns "" if nothing is found -- the engine layer reports that loudly.
    """
    rel = os.path.join("models", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
    env = os.environ.get("STTWISPR_MODEL_DIR")
    if env and os.path.isdir(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    d = here
    for _ in range(6):
        cand = os.path.join(d, rel)
        if os.path.isdir(cand):
            return cand
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    cand = os.path.join(os.getcwd(), rel)
    if os.path.isdir(cand):
        return cand
    return ""


class Config:
    """Parsed config.toml with defaults filled in for any missing key."""

    def __init__(self, data):
        self.device_match = data.get("device_match", "JBL WAVE BEAM")
        self.engine = data.get("engine", "parakeet")

        p = data.get("parakeet", {})
        self.parakeet_model_dir = p.get("model_dir", "") or find_default_model_dir()
        self.parakeet_num_threads = int(p.get("num_threads", 8))

        w = data.get("whisper", {})
        self.whisper_model = w.get("model", "distil-large-v3")
        self.whisper_device = w.get("device", "cuda")
        self.whisper_compute_type = w.get("compute_type", "float16")
        self.whisper_beam_size = int(w.get("beam_size", 1))

        v = data.get("vad", {})
        self.vad_threshold = float(v.get("threshold", 0.5))
        self.vad_min_speech_ms = int(v.get("min_speech_ms", 250))
        self.vad_speech_pad_ms = int(v.get("speech_pad_ms", 120))


def load_config():
    """Create config.toml on first run, then parse it into a Config."""
    path = config_path()
    _write_if_absent(path, DEFAULT_CONFIG_TOML)
    _write_if_absent(corrections_path(), DEFAULT_CORRECTIONS_TOML)
    with open(path, "rb") as f:
        data = tomllib.load(f)
    return Config(data)


def load_corrections():
    """Return the {word: replacement} personal dictionary (empty if none)."""
    path = corrections_path()
    _write_if_absent(path, DEFAULT_CORRECTIONS_TOML)
    with open(path, "rb") as f:
        data = tomllib.load(f)
    repl = data.get("replacements", {})
    return {str(k): str(v) for k, v in repl.items()}
