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
