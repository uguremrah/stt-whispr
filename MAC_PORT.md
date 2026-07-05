# macOS port guide (stt-whispr)

This branch (`mac`) is the pickup point for adapting stt-whispr to macOS (Apple Silicon).
The design was built around the D17 portability boundary specifically so that a Mac port
rewrites **only the platform-specific modules** and reuses the rest of the codebase unchanged.

> **All macOS-specific API names, permission names, and behaviors below are UNVERIFIED leads.**
> They were reasoned from the Windows implementation and macOS documentation, not run on a
> Mac. Validate each one on the device -- treat them as a starting map, not confirmed facts.
> The existing tests (`tests/`) are the behavioral spec: make them pass on macOS.

## What carries over UNCHANGED

These modules are already cross-platform. Do **not** rewrite them; reuse as-is. The
portability test (`tests/test_portability.py`) enforces that `ui/` and `app_core` never import
Win32, so they are safe to run on macOS.

| Module(s) | Why it ports unchanged |
|---|---|
| `ui/pill.py`, `ui/tray.py`, `ui/app.py`, `ui/model.py` | Pure Qt (PySide6). The per-pixel-alpha pill, tray icon, and notifications are Qt features that run on macOS. `QSystemTrayIcon` maps to the macOS menu-bar item. |
| `app_core.py` | Pure state machine + orchestrator. No OS calls; drives the platform modules through their interfaces only. |
| `engine/parakeet.py`, `engine/whisper.py` | sherpa-onnx and faster-whisper both run on Apple Silicon CPU. Parakeet int8 on CPU is the primary path (no CUDA on Mac; the `whisper` fallback runs on CPU / Core ML via ctranslate2). |
| `vad.py` | Silero VAD ONNX via onnxruntime -- cross-platform, no torch. |
| `cleanup.py`, `config.py`, `health.py` | Pure Python. `config.py` uses `%APPDATA%` via `os.environ.get("APPDATA")`, falling back to `~`; on macOS it will land in the home directory (consider pointing it at `~/Library/Application Support/stt-wispr`). |
| `sounddevice` capture | PortAudio uses the CoreAudio backend on macOS, so enumeration and capture work; only the WASAPI-specific glue (below) changes. |

## Port surface: the modules to rewrite

Four platform modules plus two small glue pieces. Implement in the order shown -- each row is
independently testable.

| # | Windows module | macOS counterpart (UNVERIFIED) | Notes |
|---|---|---|---|
| 1 | `hotkey.py` (WH_KEYBOARD_LL hook) | **Quartz `CGEventTap`** via **pyobjc** (`Quartz.CGEventTapCreate`) | Needs **Input Monitoring** AND **Accessibility** permissions (System Settings > Privacy & Security). Keep the exact **hold/tap** semantics (D8): key-down starts recording; release within `tap_ms` latches toggle, later release is push-to-talk. Swallow the combo by returning `NULL` from the tap callback. Run the tap on its own `CFRunLoop` thread, mirroring the Windows hook thread. |
| 2 | `inject.py` (SendInput Ctrl+V) | **Clipboard + Cmd+V via `CGEventPost`** (synthesize keyDown/keyUp for `kVK_Command` + `V`) | Focus guard (D10) via **`NSWorkspace.sharedWorkspace().frontmostApplication()`**: record the frontmost app at recording start; abort injection if it changed. Same clipboard-save -> set -> paste -> restore flow (D9). |
| 3 | `devices.py` (`IMMNotificationClient`) | **CoreAudio** default-device + device-arrival/removal notifications | `sounddevice` can **enumerate** devices, but there is no cross-platform hook for device-change *notifications* -- those need pyobjc (`AudioObjectAddPropertyListener` on `kAudioHardwarePropertyDefaultInputDevice` / `kAudioHardwarePropertyDevices`). Keep the pinning-by-name + **no-silent-fallback** contract (D3) identical. |
| 4 | `recorder.py` glue (AUTOCONVERTPCM) | **Reuse the existing native-rate + soxr fallback path** | `AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM` is WASAPI-only, so the primary auto-convert open does not apply. The recorder **already has** a native-rate capture + one-shot soxr resample-to-16 kHz fallback (written for Windows endpoints that refuse 16 kHz); make that the macOS primary path. The capture-path metadata already records which path was used. |
| 5 | `autostart.py` (HKCU Run key) | **LaunchAgent plist** in `~/Library/LaunchAgents/` | Write a `.plist` (e.g. `com.sttwispr.dictation.plist`) with `RunAtLoad` launching the venv Python at `-m sttwispr tray`; install = write file + `launchctl load`, uninstall = `launchctl unload` + remove. No elevation needed, mirroring the non-UAC HKCU approach. |
| 6 | `__main__` AppUserModelID glue | **Not needed on macOS** | The `SetCurrentProcessExplicitAppUserModelID` call is a Windows notification-center requirement. Guard it so it is a no-op off Windows (it already fails soft). No macOS equivalent required. |

## Pickup checklist

1. **Clone and switch to this branch**
   ```bash
   git clone https://github.com/uguremrah/stt-whispr.git
   cd stt-whispr
   git checkout mac
   ```
2. **Create a venv and install**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```
   (You will also need `pyobjc` for the platform modules: `pip install pyobjc` -- add it to
   `pyproject.toml` under a macOS marker once the modules land.)
3. **Download the model** (same script, stdlib only)
   ```bash
   python scripts/download_model.py
   ```
4. **Grant permissions** (System Settings > Privacy & Security):
   - **Microphone** (for capture)
   - **Accessibility** (for the event tap + synthesized Cmd+V)
   - **Input Monitoring** (for the global hotkey event tap)
   Grant them to the terminal/Python you run the app from.
5. **Implement the platform modules in order** (1 -> 6 in the table above), using the existing
   tests as the behavioral spec:
   - `tests/test_app_core.py` -- hold/tap state machine (already passes; keep it green).
   - `tests/test_portability.py` -- the D17 boundary (must stay green; do not import pyobjc
     from `ui/` or `app_core`).
   - `tests/test_vad.py`, `tests/test_cleanup.py`, `tests/test_engine_jfk.py` -- cross-platform,
     should pass unchanged once the model is downloaded.
6. **Run the suite**
   ```bash
   pytest
   ```
7. **Live-verify** the four rewritten modules by hand (the mic/hotkey/injection paths can't be
   unit-tested end-to-end), then update this file, marking each lead as VERIFIED once confirmed
   on the device.

## Reference

- Component map, decision log (D1-D17), and the portability-boundary table: `ARCHITECTURE.md`.
- Evidence behind the design decisions: `RESEARCH.md`.
