# stt-wispr — Implementation Plan

> Dev-record. This is the original implementation plan (2026-07-05), kept for provenance.
> Decision IDs D1-D17 are referenced from code comments and summarized in ARCHITECTURE.md.
> See README.md for the user-facing overview.

A fully-local, private dictation app for Windows 11. Every design decision below traces to
RESEARCH.md; decision IDs (D1…) are referenced from code comments where the code alone can't
justify itself.

## Goals
- Global hotkey (default **Ctrl+Shift+U**): hold = push-to-talk, tap = toggle.
- Transcribed text injected into the focused app; copy kept on clipboard as fallback.
- 100% on-device. No network calls, ever (enforced: no HTTP client in runtime deps; model
  files downloaded once by an explicit setup script).
- Auto-start with Windows, system-tray resident.
- **Accuracy that stays stable for months** — the reason this project exists.

## Non-goals (deliberate descoping)
- No LLM rewrite / tone adaptation / context awareness (Wispr's version requires shipping
  screen content to a server; a local equivalent is out of scope by user decision).
- No streaming/live-preview transcription (D6).
- No multilingual support (English-only, user decision).
- No elevation: injecting into admin-elevated windows is unsupported by design (UIPI).
  Mitigation: transcript is always on the clipboard for manual Ctrl+V.

## Design decisions

| ID | Decision | Rationale (RESEARCH.md) |
|---|---|---|
| D1 | Engine: **Parakeet TDT 0.6b-v2 ONNX via sherpa-onnx**, batch decode | Top verified WER-per-ms for English; native punctuation/caps; no hallucination-loop pathology |
| D2 | Engine abstraction with config-switchable **faster-whisper** backend (large-v3 / distil-large-v3, beam=1, Silero VAD, hallucination bag filter, condition_on_previous_text=false) | Long-form insurance; verified mitigations applied if used |
| D3 | **Capture device pinned by WASAPI endpoint ID** (default: match "JBL WAVE BEAM"); `IMMNotificationClient` subscription; on pinned-device loss: **stop + loud toast + tray state change — never silent fallback** (optional named-fallback device in config) | Silent fallback to the far-field laptop mic is prime suspect #1 for historical degradation |
| D4 | WASAPI **shared mode + AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM**, request 16 kHz mono s16; never assume native device rates | Exclusive mode can't convert; devices often lack native 16 kHz |
| D5 | **Silero VAD for trim/reject only** (leading/trailing silence, empty-recording guard) — never for chunking | Verified: most effective hallucination mitigation; chunking is the streaming trap |
| D6 | **Batch decode the full utterance** after hotkey release/stop | Streaming costs ~3.3 s latency + error modes; utterances are bounded (≤6 min cap) |
| D7 | Hotkey via **WH_KEYBOARD_LL hook**: dedicated message-loop thread, handler does enqueue-and-return only (<1 ms), swallows the combo | RegisterHotKey can't detect hold-vs-tap; slow hooks are silently removed by Windows |
| D8 | Hold/tap discrimination: recording starts on key-down; release within TAP_MS (~300 ms) → latch toggle mode; release later → PTT stop | No audio lost while deciding; matches Wispr/prior-art UX |
| D9 | Injection: **clipboard-save → set text → SendInput Ctrl+V → clipboard-restore**; wait for physical modifier release (GetAsyncKeyState) first; per-app override to character-typing mode | Held hotkey modifiers corrupt synthesized input (documented); paste is the prior-art consensus |
| D10 | **Focus guard**: record foreground window at recording start; if changed at injection time → abort injection, keep clipboard, toast | WhisperWriter's acknowledged, never-fixed wrong-window bug |
| D11 | Deterministic cleanup only: filler-word removal (um/uh/erm via word timestamps), user dictionary (regex/word-boundary replacements from corrections.toml), whitespace normalization | Parakeet already emits punctuation+caps; matches "light cleanup" user decision |
| D12 | **Per-utterance health log** (JSONL: timestamp, device ID actually used, RMS level, duration, VAD-trimmed duration, decode ms, engine, text length) + tray "health" view | Makes AGC drift, device drift, latency creep visible instead of mysterious |
| D13 | Mic setup script: disable Windows "audio enhancements" on the pinned endpoint; never add denoising | Enhancement verified harmful to ASR in 40/40 configs; AGC itself treated as uncontrollable |
| D14 | Autostart: HKCU Run key → pythonw launcher; tray via pystray | Non-elevated, no UAC, standard |
| D15 | Language: **Python 3.11+**, src-layout package. ~~No GUI framework~~ *(superseded 2026-07-05 by D16)* | Owner's stack; the hard part is configuration correctness, not code volume |
| D16 | UI stack: **PySide6/Qt** for the recording-indicator overlay pill (user requirement, Wispr-style waveform), tray icon, and notifications | Per-pixel-alpha chic ceiling AND macOS portability (user plans a Mac adaptation); one framework for all UI |
| D17 | **Portability boundary**: `ui/` and `app_core` must never import Win32; platform-specific modules (hotkey, inject, devices, recorder glue) stay isolated behind their current interfaces | Engine/VAD/cleanup/config/sounddevice are already cross-platform; a Mac port swaps only the four Win32 modules |

## Architecture

```
┌─────────────┐  key events   ┌──────────────┐  utterance WAV  ┌─────────────┐
│ hotkey.py    │──────────────▶│ recorder.py  │────────────────▶│ engine/      │
│ WH_KEYBOARD  │  (queue)      │ WASAPI shared│                 │  parakeet.py │
│ _LL thread   │               │ 16k mono s16 │                 │  whisper.py  │
└─────────────┘               │ pinned device │                 └──────┬──────┘
       │                      └──────┬───────┘                        │ text
       │ state                       │ device events                  ▼
       ▼                      ┌──────┴───────┐                 ┌─────────────┐
┌─────────────┐               │ devices.py   │                 │ cleanup.py  │
│ app.py      │◀──────────────│ IMMNotif-    │                 │ fillers,    │
│ state machine│   toasts     │ icationClient│                 │ dictionary  │
│ tray (pystray)              └──────────────┘                 └──────┬──────┘
└──────┬──────┘                                                       ▼
       │                                                       ┌─────────────┐
       └──────────────────────────────────────────────────────▶│ inject.py   │
                              health.py (JSONL log)            │ clipboard + │
                                                               │ Ctrl+V,     │
                                                               │ focus guard │
                                                               └─────────────┘
```

State machine (app.py): `IDLE → RECORDING_PTT | RECORDING_TOGGLE → TRANSCRIBING → INJECTING → IDLE`,
plus `DEVICE_LOST` (blocks recording, distinct tray icon).

## Phases

### Phase 0 — Evidence spike (before any app code)
Benchmark on THIS machine; research numbers are leads, not local facts:
1. sherpa-onnx + parakeet-tdt-0.6b-v2 int8: install path on Windows, CPU RTF, CUDA
   provider availability/RTF. (Unverified leads from research — must be proven here.)
2. faster-whisper distil-large-v3 + large-v3 fp16 on the 4090: RTF, first-token latency,
   VRAM. Record cold-start (model load) vs warm latency for both engines.
3. Record 10 real dictation samples via the JBL earbuds (HFP) and 3 via laptop mic;
   transcribe with both engines; eyeball WER on YOUR voice/accent — the only WER that matters.
4. Decision gate: pick primary engine + execution provider from measured data.
   Acceptance: warm decode of a 15 s utterance in <1 s on the chosen path.

### Phase 1 — Core pipeline as a CLI
`python -m sttwispr.record_once`: pinned-device WASAPI capture → Silero trim → engine →
cleanup → stdout + clipboard. Includes devices.py (enumeration, pinning, notification
client) and health.py. Acceptance: dictating a paragraph via earbuds lands correctly with
the device unplugged/re-paired mid-session handled loudly.

### Phase 2 — Hotkey + injection
hook thread (D7/D8), state machine, inject.py (D9/D10). Acceptance: hold-mode and tap-mode
both work into Notepad, Windows Terminal, Chrome textarea, Claude Code prompt, VS Code;
wrong-window guard demonstrably aborts; held-modifier corruption absent (type while still
holding Ctrl+Shift).

### Phase 3 — Tray app + autostart
pystray icon with state colors, toasts (device lost/restored, injection aborted), Run-key
installer/uninstaller script, config.toml in %APPDATA%\stt-wispr. Acceptance: cold boot →
icon present → dictation works without touching anything.

### Phase 4 — Stability hardening
- Failure-mode test list from prior-art issue trackers: device sample-rate oddities,
  focus flips, elevated-window target (expect graceful clipboard-only), lock screen during
  recording, hook survival after 24 h (health log proves hook alive via heartbeat).
- Hallucination guards for the Whisper fallback path (bag filter, empty-VAD rejection).
- 2-week soak: review health JSONL for RMS drift, decode-time creep, device-switch events.

## Risks
| Risk | Mitigation |
|---|---|
| sherpa-onnx CUDA wheel friction on Windows | CPU int8 path is the Phase-0 baseline; 4090 is an optimization, not a dependency |
| Parakeet unofficial on consumer GPUs | Phase 0 proves it locally before commitment; faster-whisper is one config switch away |
| Ctrl+V paste misbehaves in some terminals | Per-app override list → character-typing fallback (D9) |
| Earbud HFP audio quality ceiling | Health log quantifies it; 2.4 GHz-dongle headset documented as the hardware upgrade path |
| Windows update changes hook/audio behavior | Health heartbeat + soak metrics surface it within a day instead of "months of vague degradation" |
