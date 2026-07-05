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

[hotkey]
# Global dictation hotkey (PLAN D7/D8). Default Ctrl+Shift+U. The combo is captured
# by a WH_KEYBOARD_LL hook and SWALLOWED so the focused app never sees it. Modifiers
# are matched by group (left or right count the same); key is a single letter/digit
# or a named key (e.g. "F9", "Space").
modifiers = ["ctrl", "shift"]
key = "U"
# Hold vs tap discrimination (D8): recording starts on key-DOWN immediately. Release
# within tap_ms latches TOGGLE mode (recording continues until the next tap); release
# later means push-to-talk (recording stops on release). No audio is lost while
# deciding because capture already started on key-down.
tap_ms = 300
# Hook self-heal: every heartbeat_s the watchdog probes the hook with a sentinel
# injected key; if the hook was silently removed by Windows (LowLevelHooksTimeout,
# the documented cause of hotkeys "mysteriously dying") it is re-installed and the
# event is written to health.jsonl. Set to 0 to disable the watchdog.
heartbeat_s = 30

[inject]
# Text injection (PLAN D9/D10). "paste" = clipboard-save -> set transcript ->
# SendInput Ctrl+V -> restore clipboard (prior-art consensus). "type" = SendInput
# KEYEVENTF_UNICODE character typing (slower; for apps where paste misbehaves).
mode = "paste"
# Delay after Ctrl+V before the previous clipboard contents are restored. Too short
# and the paste races the restore; 150 ms is comfortable.
restore_clipboard_delay_ms = 150
# Held hotkey modifiers (the Ctrl+Shift of the hotkey) corrupt injected Ctrl+V into
# other shortcuts (documented). Injection waits up to this long for ALL physical
# modifiers to be released first (GetAsyncKeyState). On timeout it skips injection
# and leaves the transcript on the clipboard only.
modifier_release_timeout_ms = 2000

[inject.per_app]
# Per-app override: foreground process name -> injection mode, for apps where paste
# misbehaves. Match is case-insensitive on the executable name.
# "conhost.exe" = "type"
# "windowsterminal.exe" = "type"

[ui]
# Recording-indicator overlay pill + tray (PLAN D16). All Qt; ports to macOS unchanged.
# Master switch for the on-screen pill. The tray icon is always shown in `tray` mode.
pill_enabled = true
# Colour theme: "light", "dark", or "auto" (follow the OS colour scheme).
theme = "auto"
# Pill anchor on the chosen monitor: "bottom-center" (default, like Wispr Flow),
# "top-center", "bottom-right", or "bottom-left".
pill_position = "bottom-center"
# Gap in device-independent pixels between the pill and the anchored screen edge.
pill_offset = 48
# Monitor index for the pill (0 = primary). Clamped to the available monitor count.
pill_monitor = 0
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

        # Phase 2: hotkey + injection. Defaults live here (not only in
        # DEFAULT_CONFIG_TOML) so a config.toml written by a Phase 1 build -- which
        # has no [hotkey]/[inject] sections and is never overwritten -- still yields
        # the Ctrl+Shift+U default rather than crashing.
        h = data.get("hotkey", {})
        self.hotkey_modifiers = [str(m).strip().lower() for m in h.get("modifiers", ["ctrl", "shift"])]
        self.hotkey_key = str(h.get("key", "U"))
        self.hotkey_tap_ms = int(h.get("tap_ms", 300))
        self.hotkey_heartbeat_s = float(h.get("heartbeat_s", 30))

        j = data.get("inject", {})
        self.inject_mode = str(j.get("mode", "paste")).strip().lower()
        self.inject_restore_delay_ms = int(j.get("restore_clipboard_delay_ms", 150))
        self.inject_modifier_release_timeout_ms = int(j.get("modifier_release_timeout_ms", 2000))
        per_app = j.get("per_app", {})
        self.inject_per_app = {str(k).strip().lower(): str(v).strip().lower() for k, v in per_app.items()}

        # Phase 3: UI (pill + tray). Defaults live here as well as in DEFAULT_CONFIG_TOML
        # so a config.toml written by a Phase 1/2 build -- which has no [ui] section and is
        # never overwritten -- still yields sensible pill/tray defaults instead of crashing.
        u = data.get("ui", {})
        self.ui_pill_enabled = bool(u.get("pill_enabled", True))
        self.ui_theme = str(u.get("theme", "auto")).strip().lower()
        self.ui_pill_position = str(u.get("pill_position", "bottom-center")).strip().lower()
        self.ui_pill_offset = int(u.get("pill_offset", 48))
        self.ui_pill_monitor = int(u.get("pill_monitor", 0))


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
