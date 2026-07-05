# stt-whispr

**Fully-local, privacy-first dictation for Windows 11.** Hold a hotkey, speak, and your
words are typed into whatever app has focus. Nothing ever leaves your machine.

![Recording pill](docs/assets/pill_recording_light.png)

A local alternative to cloud dictation tools (Wispr Flow and the like): global push-to-talk
hotkey, on-device speech recognition with NVIDIA **Parakeet TDT 0.6b-v2** (via sherpa-onnx,
CPU) or a config-switchable **faster-whisper** CUDA fallback, a Wispr-style recording pill,
and a system-tray app that starts with Windows.

---

## Why this exists

Cloud dictation is fast and accurate, but the trade is your data. Wispr Flow, for example,
transcribes **entirely in the cloud with no on-device option** ("Transcription always occurs
on the cloud"), routing audio through third-party subprocessors, and its "context awareness"
feature ships **on-screen content** -- nearby text, proper nouns, app metadata, even variable
and file names in coding environments -- to its servers during dictation. (Sources and
citations: see [RESEARCH.md](RESEARCH.md).)

**stt-whispr makes no network call at runtime.** The model is downloaded once by an explicit
setup script; after that, recording, transcription, cleanup, and injection all happen locally.
There is no HTTP client in the runtime dependencies. Your voice and your screen never leave
the machine.

A second reason it exists: **accuracy that stays stable for months.** Cloud tools and naive
local Whisper setups drift or hallucinate. This app is built around the measured causes of
that drift (silent microphone fallback, Whisper's non-speech hallucinations, audio
"enhancements") and designed them out -- see [How it stays accurate](#how-it-stays-accurate).

## Features

- **Global hotkey** (default **Ctrl+Shift+U**): **hold** = push-to-talk (record while held);
  **tap** = toggle (start, then tap again to stop). The combo is swallowed so the focused app
  never sees it.
- **On-device recognition.** Primary engine Parakeet TDT 0.6b-v2 (int8 ONNX, CPU, native
  punctuation + capitalization). Optional faster-whisper (`distil-large-v3` / `large-v3`)
  CUDA fallback, one config switch away.
- **Pinned microphone.** The capture device is pinned by its WASAPI endpoint. If the pinned
  mic disappears the app **refuses to record and tells you loudly** -- it never silently falls
  back to the laptop far-field array (the classic cause of "my dictation quietly got worse").
- **Focus-guarded injection.** Transcript is pasted into the window that had focus when you
  started; if focus changed, injection aborts and the text stays on your clipboard.
- **Wispr-style pill + tray.** A per-pixel-alpha recording pill with a live waveform, a
  system-tray icon with state colors, and Windows notifications (all Qt / PySide6).
- **Deterministic cleanup.** Filler-word removal (um/uh), a personal dictionary, whitespace
  normalization. No LLM rewrite, no tone adaptation -- nothing that needs your screen.
- **Per-utterance health log** so accuracy drift, device drift, and latency creep are visible
  instead of mysterious.
- **Autostart** via a non-elevated HKCU Run key (no UAC prompt), tray-resident.

## Quickstart

Tested on Windows 11 with Python 3.12. Run the commands from a normal (non-admin) terminal.

### 1. Prerequisites

- **Windows 11**
- **Python 3.11+** (3.12 recommended -- best ML-wheel coverage)
- **git**

### 2. Clone and create a virtual environment

```powershell
git clone https://github.com/uguremrah/stt-whispr.git
cd stt-whispr
python -m venv .venv
.venv\Scripts\activate
```

### 3. Install the package

```powershell
pip install -e .
```

This pulls the runtime dependencies (sherpa-onnx, onnxruntime, faster-whisper, sounddevice,
PySide6-Essentials, ...). The default Parakeet path is **CPU-only** and needs no CUDA.

> To reproduce the exact versions the app was verified against, use
> `pip install -r requirements.txt` instead (it includes the CUDA wheels for the optional
> faster-whisper fallback). `requirements-spike.txt` is the full Phase-0 benchmark pin list.

### 4. Download the speech model (once)

```powershell
python scripts\download_model.py
```

Downloads the Parakeet TDT 0.6b-v2 int8 model (~482 MB) and extracts it to `models\`. The
script is idempotent -- re-running it does nothing if the model is already present. This is
the **only** download the app ever performs.

### 5. Find and pin your microphone

```powershell
python -m sttwispr devices
```

This lists your capture endpoints and shows which one the pin currently matches. The default
pin is `JBL WAVE BEAM` (the developer's earbuds) -- almost certainly not yours. Pick the
device you want to dictate through from the list, then set the pin:

Open `%APPDATA%\stt-wispr\config.toml` (created on first run) and edit:

```toml
# A case-insensitive substring of your microphone's friendly name.
device_match = "Your Microphone Name"
```

Re-run `python -m sttwispr devices` and confirm your device shows `Active` and
`<== PINNED MATCH`, and that `PIN RESULT:` reports it is pinned to the active endpoint.

> **Why pin at all?** So the app never silently switches to a worse microphone. If the pinned
> device is gone, recording refuses loudly instead of quietly degrading (this is by design --
> see [Troubleshooting](#troubleshooting)).

### 6. Run it

Foreground (a console you can watch, `Ctrl+C` to quit -- good for the first try):

```powershell
python -m sttwispr run
```

Background tray app (the pill + tray icon + notifications):

```powershell
python -m sttwispr tray
```

Now dictate:

- **Hold** Ctrl+Shift+U, speak, release -> text appears at your cursor (push-to-talk).
- **Tap** Ctrl+Shift+U to start, speak, tap again to stop -> text appears (toggle mode).

The transcript is also copied to your clipboard every time, so you can always paste it
manually with Ctrl+V.

### 7. Start with Windows (optional)

```powershell
python -m sttwispr autostart install     # launch tray mode at logon (no UAC prompt)
python -m sttwispr autostart status
python -m sttwispr autostart uninstall
```

This writes a single HKCU Run-key value that launches the tray app with `pythonw.exe` (no
console window) at logon.

## Configuration

Config lives at `%APPDATA%\stt-wispr\config.toml`, created with commented defaults on first
run and never overwritten afterward. Edit it and restart the app. Everything below is local;
no value ever leaves the machine.

| Setting | Section | Default | What it does |
|---|---|---|---|
| `device_match` | (top) | `"JBL WAVE BEAM"` | Case-insensitive substring that pins your capture mic. No silent fallback if it's absent. |
| `engine` | (top) | `"parakeet"` | Active engine: `parakeet` (CPU) or `whisper` (faster-whisper CUDA fallback). |
| `model_dir`, `num_threads` | `[parakeet]` | auto, `8` | Model directory (auto-detects `models\`) and CPU thread count. |
| `model`, `device`, `compute_type`, `beam_size` | `[whisper]` | `distil-large-v3`, `cuda`, `float16`, `1` | faster-whisper fallback settings (needs CUDA + the nvidia-* wheels). |
| `threshold`, `min_speech_ms`, `speech_pad_ms` | `[vad]` | `0.5`, `250`, `120` | Silero VAD trim/reject thresholds (trim silence, reject empty; never chunk). |
| `modifiers`, `key` | `[hotkey]` | `["ctrl","shift"]`, `"U"` | The dictation hotkey. Modifiers matched by group (left/right count the same). |
| `tap_ms` | `[hotkey]` | `300` | Release within this many ms = toggle mode; later = push-to-talk. |
| `heartbeat_s` | `[hotkey]` | `30` | Watchdog that re-installs the low-level hook if Windows silently drops it. `0` disables. |
| `mode` | `[inject]` | `"paste"` | `paste` (clipboard + Ctrl+V) or `type` (per-character Unicode, for apps where paste misbehaves). |
| `restore_clipboard_delay_ms` | `[inject]` | `150` | Delay before the previous clipboard contents are restored after paste. |
| `modifier_release_timeout_ms` | `[inject]` | `2000` | How long injection waits for physical modifier keys to be released first. |
| per-app overrides | `[inject.per_app]` | (empty) | `"windowsterminal.exe" = "type"` -- force a mode for a specific foreground app. |
| `pill_enabled`, `theme` | `[ui]` | `true`, `"auto"` | Show the recording pill; color theme `light` / `dark` / `auto`. |
| `pill_position`, `pill_offset`, `pill_monitor` | `[ui]` | `bottom-center`, `48`, `0` | Pill anchor, edge gap (px), and monitor index. |

**Personal dictionary.** `%APPDATA%\stt-wispr\corrections.toml` holds whole-word,
case-insensitive replacements applied during cleanup:

```toml
[replacements]
"recieve" = "receive"
"parakeet" = "Parakeet"
```

## Troubleshooting

**"Refusing to record (no silent fallback)" / pinned device not present.** This is *by
design*. The app pins your microphone by its WASAPI endpoint and will not quietly switch to
another mic (the far-field laptop array is the prime suspect for dictation that "mysteriously
got worse"). Fix: make sure the device is on and connected, then check
`python -m sttwispr devices` and that `device_match` in `config.toml` is a substring of the
right endpoint's name.

**Text doesn't appear in an admin / elevated window.** Windows UIPI blocks a non-elevated
process from injecting keystrokes into an elevated one. This is a hard OS boundary, not a bug.
The transcript is always on your clipboard -- press **Ctrl+V** yourself in the elevated window.
(Running the whole app elevated is deliberately unsupported.)

**Bluetooth microphone sounds bad / accuracy is lower than expected.** Bluetooth Hands-Free
Profile (HFP), used when a headset's mic is active, is narrowband and low quality -- it caps
ASR accuracy regardless of the model. If you dictate a lot, a **2.4 GHz USB-dongle headset**
(or any wired/USB mic) sidesteps HFP entirely and is the recommended hardware upgrade.

**The hotkey conflicts with another app.** Change `[hotkey] modifiers` / `key` in
`config.toml` (e.g. `key = "F9"` with no modifiers). Restart the app. If a hotkey seems to
"die" after long uptime, that's Windows silently removing a slow low-level hook -- the
built-in watchdog (`heartbeat_s`) re-installs it and logs the event.

**Paste misbehaves in a specific terminal or editor.** Add a per-app override:
`[inject.per_app]` with e.g. `"windowsterminal.exe" = "type"` to switch that app to
per-character typing.

## How it stays accurate

This is the differentiator, so it is deliberately small and boring -- no magic, no cloud:

- **Pinned microphone, never a silent fallback.** The single biggest cause of gradual
  degradation is the OS quietly switching your input to a worse mic. The app refuses to.
- **VAD trim + empty-rejection, never chunking.** Silero VAD removes leading/trailing silence
  and rejects no-speech recordings (the situation where Whisper-class models hallucinate
  "thank you" / "thanks for watching"). It does **not** chunk the utterance -- chunking is the
  streaming trap that costs accuracy.
- **Batch-decode the whole utterance.** Recognition runs once on the complete recording after
  you stop, not incrementally -- lower latency error modes, better context, no partial-decode
  artifacts.
- **No audio "enhancements."** Denoising / speech-enhancement preprocessing measurably *hurt*
  ASR accuracy in every tested configuration (see [RESEARCH.md](RESEARCH.md)). The app adds
  none and the setup guidance is to disable Windows audio enhancements on the pinned endpoint.
- **A per-utterance health log** (`%APPDATA%\stt-wispr\health.jsonl`): one JSON line per
  utterance recording the device actually used, RMS level, duration, VAD-trimmed duration,
  decode time, engine, and output length. Drift shows up as a trend you can *see*, within a
  day, instead of a vague "it feels worse lately."

See [BENCHMARK.md](BENCHMARK.md) for measured latency/accuracy numbers (dev machine) and
[ARCHITECTURE.md](ARCHITECTURE.md) for how the components fit together.

## License and attributions

This project is licensed under the **MIT License** -- see [LICENSE](LICENSE).
Copyright (c) 2026 Ugur Emrah Surat.

It builds on excellent open-source work. Each component is used under its own license; consult
each upstream project for exact terms:

| Component | Role | License |
|---|---|---|
| [Parakeet TDT 0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) (NVIDIA) | Primary speech recognition model | CC-BY-4.0 |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (k2-fsa) | ONNX inference runtime for Parakeet | Apache-2.0 |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (SYSTRAN) | Optional CUDA fallback engine | MIT |
| [Silero VAD](https://github.com/snakers4/silero-vad) | Voice-activity trim / empty rejection | MIT |
| [PySide6-Essentials](https://www.qt.io/qt-for-python) (Qt for Python) | Pill, tray, and notifications UI | LGPLv3 |

**PySide6 / Qt note:** this app links PySide6-Essentials dynamically (it is a normal pip
dependency, not bundled or statically linked), which is the standard LGPLv3 usage; Qt is not
modified.
