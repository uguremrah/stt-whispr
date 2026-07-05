# Architecture

How stt-whispr is put together: the component map, the design decisions behind it, the life
of one dictated utterance, and the portability boundary that keeps a macOS port small.

For the evidence behind these choices (benchmarks, hallucination studies, the privacy case),
see [RESEARCH.md](RESEARCH.md); for the original decision log, [PLAN.md](PLAN.md).

## Component map

The package lives under `src/sttwispr/`. Data flows left-to-right; the state machine in
`app_core.py` drives everything.

```
  hotkey.py            app_core.py             recorder.py          engine/
  WH_KEYBOARD_LL  -->  state machine     -->   WASAPI shared    --> parakeet.py (CPU int8)
  hook thread         (pure) + orchestrator    16 kHz mono          whisper.py  (CUDA)
  hold vs tap         IDLE -> RECORDING              |                   |
  (D7/D8)             -> TRANSCRIBING                 | device            | raw text
      |               -> INJECTING -> IDLE            v events            v
      | key events    -> DEVICE_LOST           devices.py            vad.py
      v                     |  ^                IMMNotification       Silero trim + reject
  ui/ (Qt)                  |  | toasts,        client, pinning       (D5)
  pill.py  waveform pill    |  | state          (D3)                      |
  tray.py  tray icon        |  |                                          v
  app.py   TrayApp bridge   |  |                                     cleanup.py
  model.py view-model       |  |                                     fillers, dictionary (D11)
                            |  |                                          |
                            |  |                                          v
                            |  +------------------------------------  inject.py
                            |                                         clipboard + Ctrl+V,
                            v                                         focus guard (D9/D10),
                       health.py                                      clipboard.py helper
                       per-utterance JSONL (D12)
```

### Modules

| Module | Responsibility | Platform |
|---|---|---|
| `__main__.py` | CLI entry (`devices` / `record-once` / `run` / `tray` / `autostart`); Windows entry glue (AppUserModelID, pythonw no-stdout guard) | Win32 glue |
| `app_core.py` | `DictationStateMachine` (pure, unit-tested) + `Orchestrator` (binds machine to the real world) | Cross-platform |
| `hotkey.py` | Low-level keyboard hook, hold/tap discrimination, combo swallowing, hook watchdog | **Win32** |
| `recorder.py` | WASAPI shared-mode capture to 16 kHz mono float32; auto-convert primary path + native-rate/soxr fallback | **Win32** |
| `devices.py` | Endpoint enumeration, pinning by WASAPI endpoint, `IMMNotificationClient` device-change monitor | **Win32** |
| `inject.py` | Text injection: clipboard-save -> set -> SendInput Ctrl+V -> restore; focus guard; per-app type mode | **Win32** |
| `clipboard.py` | Robust CF_UNICODETEXT clipboard write via ctypes | **Win32** |
| `autostart.py` | HKCU Run-key install/uninstall (pythonw tray at logon) | **Win32** |
| `engine/parakeet.py` | Parakeet TDT 0.6b-v2 int8 via sherpa-onnx, CPU, batch decode | Cross-platform |
| `engine/whisper.py` | faster-whisper fallback (beam=1, `condition_on_previous_text=False`) | Cross-platform |
| `vad.py` | Silero VAD (vendored ONNX, no torch): trim silence + reject empty | Cross-platform |
| `cleanup.py` | Deterministic filler removal, title fixes, personal dictionary, whitespace | Cross-platform |
| `config.py` | `config.toml` + `corrections.toml` under `%APPDATA%`, defaults, model auto-detect | Cross-platform |
| `health.py` | Per-utterance JSONL health log | Cross-platform |
| `ui/pill.py`, `ui/tray.py`, `ui/app.py`, `ui/model.py` | Qt recording pill, tray icon, `TrayApp` bridge, and a Win32-free view-model | Cross-platform (Qt) |

## Design decisions (D1-D17)

Condensed from [PLAN.md](PLAN.md); each traces to evidence in [RESEARCH.md](RESEARCH.md).

| ID | Decision |
|---|---|
| D1 | Primary engine: **Parakeet TDT 0.6b-v2 ONNX via sherpa-onnx**, batch decode (top verified WER-per-ms for English; native punctuation/caps; no hallucination loops). |
| D2 | Config-switchable **faster-whisper** fallback (large-v3 / distil-large-v3, beam=1, Silero VAD, hallucination filter, `condition_on_previous_text=false`) as long-form insurance. |
| D3 | **Capture device pinned by WASAPI endpoint ID**; on pinned-device loss: **stop + loud toast + tray state change -- never silent fallback**. Silent fallback is the prime suspect for historical accuracy loss. |
| D4 | WASAPI **shared mode + AUTOCONVERTPCM**, request 16 kHz mono s16; never assume native device rates (native-rate + soxr fallback if the endpoint refuses). |
| D5 | **Silero VAD for trim/reject only** (leading/trailing silence, empty-recording guard) -- never for chunking. |
| D6 | **Batch-decode the full utterance** after hotkey release/stop; no streaming (streaming costs latency + error modes; utterances are bounded). |
| D7 | Hotkey via **WH_KEYBOARD_LL hook** on a dedicated message-loop thread; handler enqueues and returns (<1 ms) and swallows the combo. |
| D8 | Hold/tap: recording starts on key-down; release within `tap_ms` (~300 ms) latches toggle mode; later release is push-to-talk. No audio lost while deciding. |
| D9 | Injection: **clipboard-save -> set text -> SendInput Ctrl+V -> restore**; wait for physical modifier release first; per-app character-typing override. |
| D10 | **Focus guard**: record the foreground window at recording start; if it changed at injection time, abort injection and keep the clipboard. |
| D11 | Deterministic cleanup only: filler removal, personal dictionary, whitespace normalization (Parakeet already emits punctuation + caps). |
| D12 | **Per-utterance health log** (JSONL: timestamp, device used, RMS, duration, VAD-trimmed duration, decode ms, engine, text length). |
| D13 | Mic setup guidance: disable Windows "audio enhancements" on the pinned endpoint; never add denoising (enhancement is measurably harmful to ASR). |
| D14 | Autostart: **HKCU Run key -> pythonw launcher** (non-elevated, no UAC). |
| D15 | Language: **Python 3.11+**, src-layout package (superseded on UI by D16). |
| D16 | UI stack: **PySide6 / Qt** for the recording pill, tray icon, and notifications (one framework, per-pixel alpha, and macOS portability). |
| D17 | **Portability boundary**: `ui/` and `app_core` must never import Win32; platform code stays isolated behind its current interfaces so a macOS port swaps only the platform modules. |

## Life of one utterance

1. **Key down.** The `WH_KEYBOARD_LL` hook thread (`hotkey.py`) sees the hotkey combo,
   swallows it so the focused app never receives it, and enqueues a key-down event. Recording
   is started immediately (D8) -- no audio is lost while hold-vs-tap is still undecided.
2. **Capture.** `recorder.py` opens a WASAPI shared-mode stream on the **pinned** endpoint
   (D3/D4) and streams 16 kHz mono float32. `devices.py` watches for device loss the whole
   time.
3. **Key up.** If the release was within `tap_ms`, the state machine latches toggle mode and
   keeps recording until the next tap; otherwise (push-to-talk) it stops now (D8). The pure
   `DictationStateMachine` decides this and returns Action requests; the `Orchestrator`
   executes them.
4. **Trim / reject.** `vad.py` runs Silero VAD to strip leading/trailing silence and reject a
   no-speech recording (D5). Empty utterances stop here and are still logged.
5. **Decode.** The whole trimmed utterance is batch-decoded once (D6) by the resident engine
   (`engine/parakeet.py`, or `engine/whisper.py` if configured). The engine is loaded once and
   kept warm for the session.
6. **Cleanup.** `cleanup.py` removes fillers, applies title fixes and the personal dictionary,
   and normalizes whitespace (D11).
7. **Inject.** `inject.py` checks the focus guard (D10): if the foreground window is still the
   one that had focus at recording start, it saves the clipboard, sets the transcript, waits
   for physical modifiers to release, sends Ctrl+V, and restores the clipboard (D9). If focus
   changed, injection aborts and the transcript stays on the clipboard.
8. **Health.** `health.py` appends one JSON line (D12): device actually used, RMS, durations,
   decode ms, engine, output length. This is the record that makes drift visible.

Meanwhile the Qt UI (`ui/`) reflects state: the recording pill shows a live waveform while
capturing, the tray icon changes color per state, and notifications fire on device
loss/restore and aborted injection -- all driven by a Win32-free view-model (`ui/model.py`).

## Portability boundary (D17)

The point of D17 is that a macOS port rewrites only the platform-specific modules and reuses
everything else unchanged. An automated test (`tests/test_portability.py`) greps the source to
prove `ui/` and `app_core` never import `ctypes` / `winreg` / `win32*`, so the boundary cannot
silently rot.

| Layer | Modules | Port effort |
|---|---|---|
| **Platform (rewrite per OS)** | `hotkey.py`, `inject.py`, `devices.py`, `recorder.py` glue, `clipboard.py`, `autostart.py`, `__main__` OS glue | Swap for macOS equivalents (CGEventTap, Cmd+V via CGEventPost, CoreAudio, LaunchAgent). |
| **Cross-platform (reuse as-is)** | `app_core.py`, `ui/*` (Qt), `engine/*`, `vad.py`, `cleanup.py`, `config.py`, `health.py` | None -- same code runs on both. |

The concrete macOS mapping for the platform layer is in `MAC_PORT.md` (on the `mac` branch).
