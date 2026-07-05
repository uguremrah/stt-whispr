# Local Wispr Flow Replacement — Research Report

> Dev-record. This is the original research synthesis that motivated the design; it is a
> point-in-time dev document (2026-07-05), kept for provenance. See README.md for the
> user-facing overview and ARCHITECTURE.md for how the decisions map to the code.

Deep-research synthesis, 2026-07-05. 24 sources fetched, 120 claims extracted, top 25
adversarially verified (3 independent votes each): **17 confirmed, 2 refuted, 6 unverified**
(verification aborted by API rate limit, not by refutation — marked below).

Target machine: RTX 4090 Laptop GPU (16 GB VRAM), i9-13980HX (24C/32T), 64 GB RAM,
Windows 11 Pro. Microphone: JBL WAVE BEAM earbuds over Bluetooth Hands-Free profile.

---

## 1. What Wispr Flow actually is (functional requirements)

All claims in this section verified 3-0 unless noted.

**The privacy case is even stronger than assumed.** Wispr Flow performs *all* transcription
in the cloud with no on-device option: "Transcription always occurs on the cloud"
([wisprflow.ai/data-controls](https://wisprflow.ai/data-controls)). Audio is processed by
subprocessors including Baseten, OpenAI, **Anthropic**, Cerebras, and AWS
([zackproser.com review](https://zackproser.com/blog/wisprflow-review), blog-sourced).
Worse: its Context Awareness feature sends **on-screen content** — nearby text, proper nouns
extracted from the screen, app metadata, and in coding environments variable and file names —
to Wispr's servers during dictation
([docs.wisprflow.ai](https://docs.wisprflow.ai/articles/4678293671-feature-context-awareness)).
By default (Privacy Mode off) dictation data may be used to train models. Even Privacy Mode
only prevents retention/training — processing stays in the cloud.

**Core UX to replicate:**

| Feature | Detail | Source |
|---|---|---|
| Hotkey dictation into focused app | Press hotkey, speak, formatted text appears at cursor (Gmail, Slack, VS Code, web forms) | tldv.io, zackproser (blogs; the marketing claim "works in ANY text field" was **refuted 1-2** — real-world reports include Flow *freezing* VS Code/Notepad++ during injection, so "works everywhere" is aspirational, not guaranteed) |
| Both hotkey modes | Hold-to-talk shortcut AND toggle (double-tap fn to start, tap to stop) | zackproser, spokenly.app |
| Filler-word removal | "Flow automatically removes 'um,' 'uh,' and other pauses" | wisprflow.ai/features |
| Auto punctuation/capitalization | "detects punctuation naturally from your pauses and tone" | wisprflow.ai/features |
| Cleanup intensity levels | None / Light / Medium / High | zackproser (blog) |
| Personal dictionary | Corrections auto-added, bias future transcriptions | wisprflow.ai/features |
| Context awareness | Per-app tone/format adaptation — requires shipping screen content to cloud; **deliberately dropped** in the clone (replaced by nothing; deterministic cleanup only). Windows support is "more limited" than Mac anyway | docs.wisprflow.ai |
| Bounded utterances | 6-minute recording limit | spokenly.app (blog) |

**Targets the clone must beat:**
- **Latency**: Wispr claims <700 ms p99; users perceive 1–2 s end-to-end. Target: **< 1 s
  from hotkey-release to injected text** for typical utterances.
- **Accuracy**: independent testing puts Wispr ~97.2% (≈2.8% WER) on real-world English (blog-sourced).
- **Footprint**: Wispr's Windows client burns ~800 MB RAM / 8% CPU *idle* — a low bar.

## 2. Engine choice — evidence

### Verified benchmark facts (Hugging Face Open ASR Leaderboard + NVIDIA model card)

| Model | Avg WER (Open ASR) | Speed (RTFx) | Notes |
|---|---|---|---|
| **Parakeet TDT 0.6b-v2** (600M, English-only) | **6.05** (LibriSpeech clean 1.69 / other 3.19) | 3380 @ batch 128 (throughput figure, not single-utterance latency) | Native punctuation + capitalization + word timestamps; up to 24 min audio in one pass; 16 kHz input; CC-BY-4.0; ≥2 GB memory |
| Parakeet CTC 1.1B | 6.68 | 2793 vs Whisper large-v3's 68.6 (~40x) | |
| Whisper large-v3 (1.55B, multilingual) | 6.43 (HF blog) / 7.4 (Northflank blog) | 68.56 | ~10 GB VRAM |
| Distil-Whisper large-v3 (756M, English) | close to large-v3 | ~5-6x large-v3 | ~5 GB VRAM (blog-sourced) |
| Canary Qwen 2.5B (LLM-decoder) | 5.63 (best open English) | slow | accuracy king, wrong tool for low-latency dictation (blog-sourced) |

CTC/TDT decoders deliver 10–100x faster inference than attention/LLM-decoder models at only
slightly higher WER (verified, HF blog). Long-form is where Whisper large-v3 still leads among
open models — irrelevant for 2–60 s dictation utterances.

### Whisper's pathology is the likely explanation for "accuracy degraded over time"

From a peer-reviewed hallucination study ([arxiv 2501.11378](https://arxiv.org/pdf/2501.11378), verified):

- Whisper large-v3 hallucinates on **40.3% of non-speech audio** inferences (breaths, keyboard
  noise, ambient sound), 9.1% of those as repetition loops.
- Pure silence also triggers hallucinations (17.1% rate). Rates rise further past Whisper's
  30 s decoding window.
- Hallucinations are traceable to YouTube training data — "thank you" alone is 24.8% of them,
  "thanks for watching" 10.3%.
- **Silero VAD pre-processing is the single most effective mitigation**: hallucinations
  21.3% → 0.2%, WER ~105 → 8-11 on noisy sets. WebRTC VAD is far weaker.
- **Greedy decoding (beam=1) hallucinates least**; beam 5 (a common default) is markedly worse.
- Combined Silero VAD + deterministic "bag of hallucinations" post-filter: 0.0% hallucinations.

A second peer-reviewed result ([arxiv 2512.17562](https://arxiv.org/pdf/2512.17562), verified):
**denoising/speech-enhancement preprocessing hurt ASR accuracy in 40/40 tested configurations**
(including Whisper large-v3 and Parakeet TDT), by 1.1–46.6% absolute. Modern ASR is internally
noise-robust; enhancement strips cues it needs. Consequence: disable Windows mic
"enhancements"/noise suppression; never add a denoise stage.

Streaming decode is also a trap for this use case: streaming Whisper needs LocalAgreement-style
confirmation machinery and costs ~3.3 s latency ([whisper_streaming](https://github.com/ufal/whisper_streaming),
verified) — for bounded utterances, **batch-decode the whole recording** instead.

### Recommendation

**Primary engine: NVIDIA Parakeet TDT 0.6b-v2 (or newer v3), batch decoding, via ONNX runtime
(sherpa-onnx path).** Rationale:

1. Best verified accuracy-per-millisecond for English dictation; on clean close-mic speech
   (LibriSpeech clean 1.69 WER) it clears Wispr's ~2.8% real-world WER bar.
2. Native punctuation + capitalization — the deterministic cleanup stage shrinks to
   filler-word removal + user dictionary.
3. TDT decoders do not exhibit Whisper's hallucination-loop pathology on silence/noise —
   this directly designs out the most likely "degradation" failure mode.
4. English-only matches the requirement exactly.
5. Shipping precedent: OpenWhispr runs Parakeet locally via sherpa-onnx in production
   (claim unverified — rate limit — but consistent with its repo manifest).

**Fallback engine (config-switchable): faster-whisper large-v3 / distil-large-v3** — the
whisper_streaming authors explicitly recommend faster-whisper GPU as the best Whisper backend
(verified). If used: Silero VAD trim mandatory, `beam_size=1`, hallucination bag filter,
`condition_on_previous_text=false`.

*Unverified leads to validate in Phase 0 (rate-limited before verification):* exact
sherpa-onnx CUDA wheel availability on Windows; Parakeet ONNX export quality; NVIDIA's model
card lists only datacenter GPUs as tested — RTX 40-series laptop + Windows is not officially
validated (verified claim; expect it to work, but benchmark first).

## 3. Adopt, fork, or build fresh

| Candidate | Stack | Health | Dealbreakers |
|---|---|---|---|
| [Handy](https://github.com/cjpais/Handy) | Tauri (Rust+React), MIT | ~25.8k stars, very active (v0.9.0 2026-07-01) | Verified open issue: **Whisper models crash on certain Windows configs**; claim that it supports both PTT *and* toggle was **refuted 0-3** by verifiers; Rust codebase = slower to customize for our niche requirements (device pinning, health telemetry) |
| [WhisperWriter](https://github.com/savbell/whisper-writer) | Python, faster-whisper | ~1.1k stars, **stale** (last release Jan 2024) | Verified: no focus-change guard (types into wrong window — acknowledged, unfixed since 2024); hotkey not suppressed from OS; held-modifier corruption; sample-rate crash issue open with zero maintainer response; defaults are exactly the accuracy anti-patterns (model=base, VAD off) |
| [OpenWhispr](https://github.com/OpenWhispr/openwhispr) | Electron, MIT | 4.3k stars, active | Electron footprint (the Wispr-client bloat we're escaping); roadmap is LLM-agent integration, diverging from deterministic-only cleanup |
| [voicetypr](https://github.com/moinulmoin/voicetypr) | Tauri (Rust), AGPL-3.0 | ~392 stars, active | AGPL; small community; cloud-optional design; claims unverified (rate limit) |

**Verdict: build fresh (Python), mining the candidates as design references and their issue
trackers as a free failure-mode catalog.** No candidate satisfies the requirement set
(Parakeet-TDT-first, pinned capture device with WASAPI notifications, accuracy-stability
telemetry, dual-mode Ctrl+Shift+U, deterministic-only cleanup), and each has a verified
dealbreaker. The hard part of this app is not code volume — it is configuration correctness,
which a small, fully-owned codebase serves best. WhisperWriter's issue tracker
([#38](https://github.com/savbell/whisper-writer/issues/38),
[#27](https://github.com/savbell/whisper-writer/issues/27)) doubles as our test plan.

## 4. Windows engineering findings (all from primary Microsoft docs unless noted)

### Global hotkey (hold vs tap)
- `RegisterHotKey` only signals activation — no key-up event, so it cannot distinguish hold
  from tap. A **WH_KEYBOARD_LL low-level hook** delivers WM_KEYDOWN/WM_KEYUP and enables both.
- The hook may return nonzero to **swallow the hotkey** so the focused app never sees
  Ctrl+Shift+U (WhisperWriter's failure to do this let Windows fire Start-menu/virtual-desktop
  shortcuts mid-dictation — verified issue report).
- **Critical stability fact**: if the hook procedure exceeds `LowLevelHooksTimeout` (capped at
  1000 ms since Win10 1709), **Windows silently removes the hook with no notification** — a
  documented root cause of a background app's hotkey "mysteriously dying" over time. Microsoft's
  guidance: dedicated hook thread with a message loop that hands work off immediately.

### Text injection
- `SendInput` is subject to **UIPI**: injection into admin-elevated windows fails **silently** —
  neither return value nor GetLastError reveals the block. A standard-integrity app has no
  supported way to type into elevated windows (Microsoft's own workaround: de-elevate the target).
- `SendInput` does not reset keyboard state: **physically-held keys (the Ctrl+Shift of the
  hotkey!) combine with injected events into corrupted shortcuts**. Documented mitigation:
  check `GetAsyncKeyState` and wait for modifier release before injecting.
- Injection also fails on: locked desktop, open UAC dialog, minimized RDP window, active
  screen saver (Microsoft Power Automate troubleshooting doc, verified).
- Prior art converges on **clipboard-paste injection** (set clipboard → synthesize Ctrl+V):
  Handy and OpenWhispr both use it. Per-keystroke synthesis (WhisperWriter/pynput) is slower
  and interacts worse with held modifiers.
- **Focus guard required**: capture the foreground window at hotkey press; if focus changed by
  injection time, abort (keep text in clipboard) — the exact defect WhisperWriter acknowledged
  and never fixed.

### Audio capture
- WASAPI **shared mode** with `AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM` lets the app request
  16 kHz mono directly and Windows converts from the device mix format; exclusive mode does
  NOT support conversion (markheath.net/NAudio, verified quotes). Never assume a device
  supports 16 kHz natively (WhisperWriter crash: PortAudioError -9997).
- **Pin the capture device by endpoint ID** ("JBL WAVE BEAM Hands-Free"), never "current
  default", and register an **`IMMNotificationClient`** for device arrival/removal/default
  changes. Bluetooth earbuds power-cycle off the endpoint list constantly; an app that binds
  once at startup goes silently deaf or silently falls back to the laptop's far-field mic
  array (Intel Smart Sound) — audio that is dramatically worse for ASR. This is a prime
  suspect for the previous setup's perceived degradation. [User-supplied requirement,
  mechanism consistent with verified WASAPI docs.]
- **Windows/app AGC cannot be reliably disabled**: verified Microsoft Q&A thread shows mic
  gain creeping up during silence and dropping on speech onset on a minutes timescale, with
  every documented mitigation failing. Treat gain as an uncontrollable variable; rely on the
  model's level robustness, log per-utterance RMS to make drift visible, and disable the
  "audio enhancements" checkbox (which *is* controllable and verified harmful to ASR).
- Bluetooth HFP is band-limited (≤16 kHz mono) with in-earbud DSP/AGC. Whisper/Parakeet
  expect 16 kHz so it works, but a 2.4 GHz-dongle USB headset presents as a full-bandwidth
  plain USB audio device — the known accuracy step-change option. [User-supplied.]

### VAD
Silero VAD (verified as the effective choice, and what Handy ships) — used to **trim
leading/trailing silence and reject empty recordings only**, never to chop the utterance into
streamed chunks.

### Autostart + tray
HKCU `Run` registry key (standard, non-elevated, no UAC prompt) launching the tray app.
Task Scheduler only becomes relevant if we ever need elevation (we deliberately do not).

## 5. Why the previous setup likely degraded — consolidated post-mortem

Ranked by evidence strength:

1. **Capture-device drift** (earbuds drop off → silent fallback to far-field laptop mic array).
2. **Whisper hallucination pathology** if a Whisper-family model ran without Silero VAD /
   with beam search / on silence-padded audio (40.3% hallucination rate on non-speech is not
   an edge case; it *is* the everyday case for a hotkey mic app).
3. **OS/app AGC drift** changing signal level on a minutes timescale.
4. **Mic "enhancements"/noise suppression** actively harming ASR (40/40 configurations).
5. **Streaming/chunked decoding** instead of batch decode of the full utterance.
6. **Silent hook removal** making the hotkey die (perceived as "the app got flaky").

Every one of these becomes an explicit design decision in PLAN.md.

## 6. Sources

Primary: wisprflow.ai/features, wisprflow.ai/data-controls, docs.wisprflow.ai (context awareness),
huggingface.co/blog/open-asr-leaderboard, huggingface.co/nvidia/parakeet-tdt-0.6b-v2,
github.com/cjpais/Handy, github.com/savbell/whisper-writer (+issues #27, #38),
github.com/OpenWhispr/openwhispr, github.com/moinulmoin/voicetypr, github.com/ufal/whisper_streaming,
learn.microsoft.com (SendInput, LowLevelKeyboardProc, UIPI troubleshooting, mic-AGC Q&A),
arxiv.org/pdf/2501.11378 (Whisper hallucinations), arxiv.org/pdf/2512.17562 (enhancement harms ASR),
markheath.net/post/wasapi-sample-rate-conversion.
Secondary (blogs, lower confidence): zackproser.com, tldv.io, spokenly.app, northflank.com,
openalternative.co (this last one contained self-contradictory tool descriptions — used only
as a pointer, per-tool facts re-verified against repos).
