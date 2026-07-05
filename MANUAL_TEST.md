# Phase 1 manual test checklist

The automated tests cover cleanup, VAD, and engine-on-file. These live checks need
**you + the JBL earbuds** and cannot be automated. Run from the repo root with the venv
Python: `.venv\Scripts\python -m sttwispr <command>`.

Config lives at `%APPDATA%\stt-wispr\config.toml` (pin defaults to `JBL WAVE BEAM`).
Every run appends one line to `%APPDATA%\stt-wispr\health.jsonl`.

## 1. Device listing and pin

1. Turn the JBL WAVE BEAM earbuds ON and connect them (Bluetooth Hands-Free).
2. Run `python -m sttwispr devices`.
   - [ ] The JBL endpoint is listed with state `Active` and marked `<== PINNED MATCH`.
   - [ ] `PIN RESULT:` says it is pinned to the ACTIVE endpoint.
   - [ ] `CAPTURE INDEX:` reports a sounddevice input index for it.

## 2. Dictate a paragraph (happy path)

1. With the earbuds active, run `python -m sttwispr record-once`.
2. Press Enter, speak 3-4 sentences clearly, press Enter.
   - [ ] `capture_path=wasapi_autoconvert_16k` and `xruns=0` (or very low).
   - [ ] `rms` is a sane level (roughly -35 to -15 dBFS for normal speech; not < -45).
   - [ ] A clean `--- TRANSCRIPT ---` prints with punctuation and capitalization.
   - [ ] `(copied to clipboard)` appears; paste (Ctrl+V) elsewhere reproduces the text.
   - [ ] A health line was appended (`empty: false`, `decode_ms` populated, `chars_out` > 0).

## 3. Empty / silence rejection

1. Run `python -m sttwispr record-once`, press Enter, stay silent ~2 s, press Enter.
   - [ ] Prints `EMPTY UTTERANCE: no speech above VAD threshold`.
   - [ ] Still appends a health line (`empty: true`, `chars_out: 0`). No clipboard write.

## 4. Device loss is LOUD, never silent (PLAN D3 -- the point of this project)

**A. Absent at start:**
1. Turn the earbuds OFF. Run `python -m sttwispr record-once`.
   - [ ] It REFUSES immediately: `DEVICE ERROR: ... Refusing to record (no silent fallback, PLAN D3)`, exit code 2.
   - [ ] It does NOT fall back to the laptop far-field array.

**B. Power-cycle mid-session:**
1. Turn earbuds ON, run `python -m sttwispr record-once`, press Enter to start.
2. While it is recording, power the earbuds OFF (or walk out of range) for a few seconds.
   - [ ] `*** DEVICE LOST: pinned mic dropped off the endpoint list. ***` prints.
3. Turn them back ON.
   - [ ] `*** DEVICE RESTORED: pinned mic is active again. ***` prints.
4. Press Enter to stop.
   - [ ] A final `*** WARNING: the pinned device was lost during this run ... ***` prints and exit code is 3.
   - [ ] The health line has `device_lost_during_run: true`.

## 5. Engine switch (optional, needs CUDA)

1. Edit `config.toml`: set `engine = "whisper"`. Run `record-once` and dictate.
   - [ ] Engine loads on CUDA, transcript prints. Set it back to `"parakeet"` afterward.

## Notes

- If capture ever logs `capture_path=native_<sr>hz_soxr16k`, the AUTOCONVERTPCM open
  failed for that endpoint and it fell back to native-rate capture + soxr resample --
  expected to still work, just worth noting in the health log.
- Review `health.jsonl` after a week: watch `rms_dbfs` for AGC drift and `decode_ms` for
  latency creep (PLAN D12).

---

# Phase 2 manual test checklist -- hotkey + injection

Phase 2 adds the foreground dictation loop: `python -m sttwispr run`. It loads the engine
once (warm), installs the global hotkey (default **Ctrl+Shift+U**), watches the pinned
device, and injects transcripts into the focused app. Ctrl+C quits cleanly.

Automated coverage already proven (no human needed):
- `pytest tests -q` -> state-machine unit tests (hold/tap, toggle, refuse-while-busy,
  device-loss) plus Phase 1 tests.
- `STTWISPR_LIVE_INJECT=1 pytest tests/test_injection_live.py -q` -> real paste into Notepad,
  read back with WM_GETTEXT (this test kills any open Notepad first, then closes its own).
- `python scripts/smoke_hotkey.py` -> synthesizes the hotkey, records ambient audio, lands
  in the empty-utterance path, writes a health line, returns to IDLE.
- `python scripts/run_cycle_demo.py` -> drives the real `run` CLI through one synthetic
  cycle and a clean Ctrl+Break shutdown.

The checks below need **you + the JBL earbuds + real speech** and cannot be automated.
Start the loop once: `python -m sttwispr run` (leave it running; watch its console).

## 1. Hold mode (push-to-talk) into Notepad

1. Open Notepad, click into the text area.
2. Press and HOLD Ctrl+Shift+U, speak 2-3 sentences, then RELEASE.
   - [ ] Console shows `[REC]` on press, `[REC ptt] released after <ms>` on release,
         `[TRANSCRIBING]`, then `[INJECTED <n> chars -> notepad.exe] via paste`, then `[IDLE]`.
   - [ ] The text appears at the cursor with punctuation/capitalization.
   - [ ] Your prior clipboard contents are restored (copy something first, dictate, then
         Ctrl+V elsewhere -> you get the ORIGINAL copied text back, not the transcript).

## 2. Held-modifier corruption is absent (gotcha #3)

1. Deliberately keep HOLDING Ctrl+Shift for ~1 s AFTER you stop speaking, releasing late.
   - [ ] The transcript still pastes correctly (no Ctrl+Shift+V / no shortcut misfire).
   - [ ] Injection waits for the modifiers to clear before pasting (that is the pause).

## 3. Tap mode (toggle)

1. TAP Ctrl+Shift+U (quick press+release, under ~300 ms). Speak. TAP again to stop.
   - [ ] Console shows `[REC toggle] latched ...` after the first tap and keeps recording.
   - [ ] The second tap shows `[REC toggle] stopped -> transcribing` then injects.

## 4. Other targets

Repeat a hold-mode dictation into each; text should land at the cursor:
   - [ ] Windows Terminal (if paste misbehaves, add `"windowsterminal.exe" = "type"` under
         `[inject.per_app]` in config.toml and restart -> it switches to character typing).
   - [ ] A Chrome textarea / address bar.
   - [ ] The Claude Code prompt (this app's own use case).
   - [ ] VS Code editor.

## 5. Focus guard aborts wrong-window injection (PLAN D10)

1. Click into Notepad, HOLD Ctrl+Shift+U and speak, and BEFORE releasing (or during the
   modifier-release wait) click into a DIFFERENT window so focus changes.
   - [ ] Console shows `[CLIPBOARD-ONLY <n> chars] focus_changed:<proc> (transcript left on
         clipboard ...)`. Nothing is typed into the wrong window.
   - [ ] Ctrl+V manually pastes the transcript (it is on the clipboard).

## 6. Elevated-target degradation (gotcha #4 / UIPI)

1. Open an ADMIN-elevated window (e.g. an elevated PowerShell), focus it, dictate.
   - [ ] Console shows `[CLIPBOARD-ONLY <n> chars] elevated_target ...` (no silent failure).
   - [ ] The transcript is on the clipboard for a manual paste.

## 7. Busy refusal (policy: refuse, no re-entrancy)

1. Dictate a long-ish utterance; while `[TRANSCRIBING]`/injection is on screen, press the
   hotkey again.
   - [ ] Console shows `[busy] ... hotkey ignored`. No second recording starts; no queue.

## 8. Device loss blocks recording (PLAN D3)

1. While the loop is running and IDLE, power the earbuds OFF.
   - [ ] Console shows `[DEVICE LOST] ...`. Pressing the hotkey shows a refusal, not a
         recording (never falls back to the laptop far-field mic).
2. Power the earbuds back ON.
   - [ ] Console shows `[IDLE] pinned mic restored; ready` and dictation works again.

## 9. Clean shutdown

1. Press Ctrl+C in the `run` console.
   - [ ] It prints `[SHUTDOWN] ... clean: hook removed, device monitor stopped, COM released.`
         and exits without a traceback.

## Notes

- First recording after the earbuds have been idle may capture less than you spoke (the
  Bluetooth HFP mic takes ~0.5-1 s to start streaming). Speak a beat after pressing.
- The hook self-heals: if Windows silently removes it (a slow callback exceeding the 1 s
  LowLevelHooksTimeout), the heartbeat re-installs it within `heartbeat_s` and appends a
  `hook_reinstalled` line to health.jsonl.
