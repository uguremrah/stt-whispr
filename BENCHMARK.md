# Phase 0 — Local STT Engine Benchmark (stt-wispr)

> Dev-machine lab record. Every number here was measured on one specific developer
> machine (see the Environment table) and is kept verbatim as an honest benchmark log.
> Your hardware will differ. See README.md for the user-facing overview.

Measured on the target machine, 2026-07-05. Every number below is wall-clock from the
benchmark scripts in `spike/`, not an estimate or a leaderboard figure. Methodology:
1 untimed warmup decode after model load, then the **median of 3 timed runs**; cold
model-load reported separately. RTF = warm-median-decode-seconds / audio-seconds.

Reproduce:
```
.venv\Scripts\python spike\bench_parakeet.py --provider cpu  --threads 8
.venv\Scripts\python spike\bench_whisper.py  --model distil-large-v3 --device cuda --compute-type float16
.venv\Scripts\python spike\bench_whisper.py  --model large-v3        --device cuda --compute-type float16
```

## Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro 10.0.26200 |
| CPU | Intel i9-13980HX (24C/32T) |
| GPU | NVIDIA GeForce RTX 4090 Laptop GPU (16 GB) |
| NVIDIA driver | 596.36 |
| CUDA (driver-reported, `nvidia-smi`) | 13.2 |
| Python | 3.12.3 (`.venv`; chosen over 3.14 for ML-wheel coverage) |
| sherpa-onnx | 1.13.3 (pip wheel — **CPU-only**, see finding below) |
| faster-whisper | 1.2.1 |
| ctranslate2 | 4.8.1 |
| onnxruntime | 1.27.0 |
| numpy | 2.5.1 |
| soundfile | 0.14.0 |
| sounddevice | 0.5.5 |
| pyarrow | 24.0.0 (only to extract the long test clip) |
| CUDA runtime for ctranslate2 (pip wheels) | nvidia-cublas-cu12 12.9.2.10, nvidia-cudnn-cu12 9.24.0.43, nvidia-cuda-nvrtc-cu12 12.9.86 |

Full pin list: `requirements-spike.txt`.

## Test audio

Both clips are 16 kHz mono s16 in `spike/audio/`.

| File | Duration | Bytes | Source |
|---|---|---|---|
| `jfk.wav` | 11.00 s | 352,078 | whisper.cpp samples: `https://github.com/ggerganov/whisper.cpp/raw/master/samples/jfk.wav` |
| `librispeech_long_62s.wav` | 62.455 s | 1,998,604 | Extracted from HF dataset `distil-whisper/librispeech_long`, file `clean/validation-00000-of-00001-913508124a40cb97.parquet` (single long-form LibriSpeech-clean concatenation, already 16 kHz mono in the parquet), decoded and re-written as PCM_16. |

## Model files

sherpa-onnx pre-converted Parakeet (int8 ONNX), from the k2-fsa release tag `asr-models`:

- URL: `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2`
- Downloaded tarball: 482,468,385 bytes; extracted dir 631 MB.
- Contents: `encoder.int8.onnx` (652,184,296 B), `decoder.int8.onnx` (7,257,753 B), `joiner.int8.onnx` (1,739,080 B), `tokens.txt`.
- ONNX metadata (encoder): `model_type=EncDecRNNTBPEModel`, `vocab_size=1024`, `feat_dim=128`, `subsampling_factor=8`, `url=https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2`, `comment=Only the transducer branch is exported`.
- **Loader note (non-obvious):** sherpa-onnx `from_transducer` needs `model_type="nemo_transducer"` **and** `feature_dim=128` for this model. The defaults (`model_type="transducer"`, `feature_dim=80`) fail with `InitDecoder ... 'vocab_size' does not exist in the metadata`.

faster-whisper models auto-download from HuggingFace on first load: `Systran/faster-distil-whisper-large-v3` and `Systran/faster-whisper-large-v3` (CTranslate2 format).

## Results — sherpa-onnx Parakeet TDT 0.6b-v2 (int8, CPU, 8 threads)

| Clip | Audio s | Cold load s | Warm decode s (median) | 3 runs (s) | RTF | Transcript match |
|---|---|---|---|---|---|---|
| short (jfk) | 11.000 | 1.328 | **0.3024** | 0.3084 / 0.3022 / 0.3024 | 0.0275 | exact |
| long (librispeech) | 62.455 | 1.328 | **2.6221** | 2.6366 / 2.5853 / 2.6221 | 0.0420 | exact |

Peak VRAM: N/A (CPU path). Model is ~600 MB resident RAM.

Verbatim short-clip transcript:
> And so, my fellow Americans, ask not what your country can do for you, ask what you can do for your country.

## Results — faster-whisper distil-large-v3 (CUDA, float16, beam=1, Silero VAD on)

| Clip | Audio s | Cold load s | Warm decode s (median) | 3 runs (s) | RTF | Peak VRAM (total board) | VRAM delta |
|---|---|---|---|---|---|---|---|
| short (jfk) | 11.000 | 1.719 | **0.1493** | 0.1493 / 0.1460 / 0.1570 | 0.0136 | 3648 MiB | 2305 MiB |
| long (librispeech) | 62.455 | 1.719 | **0.6091** | 0.6030 / 0.6106 / 0.6091 | 0.0098 | 3648 MiB | 2305 MiB |

Device actually used: **cuda** (asserted via `model.model.device`). Cold-load shown is warm-HF-cache (first-ever load incl. download was 3.43 s).

Verbatim short-clip transcript:
> And so, my fellow Americans, ask not what your country can do for you. Ask what you can do for your country.

## Results — faster-whisper large-v3 (CUDA, float16, beam=1, Silero VAD on)

| Clip | Audio s | Cold load s | Warm decode s (median) | 3 runs (s) | RTF | Peak VRAM (total board) | VRAM delta |
|---|---|---|---|---|---|---|---|
| short (jfk) | 11.000 | 2.839 | **0.3622** | 0.3622 / 0.3744 / 0.3462 | 0.0329 | 5696 MiB | 4353 MiB |
| long (librispeech) | 62.455 | 2.839 | **2.2951** | 2.3028 / 2.2951 / 2.1737 | 0.0367 | 5696 MiB | 4353 MiB |

Device actually used: **cuda** (asserted). Cold-load shown is warm-HF-cache (first-ever load incl. download was 5.26 s).

Verbatim short-clip transcript:
> And so my fellow Americans, ask not what your country can do for you, ask what you can do for your country.

VRAM note: under Windows WDDM, `nvidia-smi` reports per-process VRAM as N/A, so peak is
**total board usage** sampled at 50 ms during decode; "VRAM delta" subtracts the 1343 MiB
idle baseline (desktop + browser) and approximates the model's own footprint.

## Blocked / documented paths

**sherpa-onnx CUDA is not available in the pip wheel (gotcha #1 — a finding, not a failure).**
Running `bench_parakeet.py --provider cuda` prints, verbatim:
```
D:\a\sherpa-onnx\sherpa-onnx\sherpa-onnx\csrc\session.cc:GetSessionOptionsImpl:323
Please compile with -DSHERPA_ONNX_ENABLE_GPU=ON.
Available providers: CPUExecutionProvider, . Fallback to cpu!
```
It then **silently falls back to CPU** — the timing and VRAM delta (0 MiB) are identical to
the CPU run, confirming no GPU execution. The default `pip install sherpa-onnx` wheel is
built CPU-only. A GPU build exists via the k2-fsa CUDA wheel index
(`pip install sherpa-onnx==<ver>+cuda -f https://k2-fsa.github.io/sherpa/onnx/cuda.html`),
which pulls a CUDA-enabled onnxruntime. **Not pursued** this Phase 0: the CPU int8 path
already clears the latency gate by ~2x (see below), so a GPU Parakeet build is an
optimization, not a dependency (matches PLAN risk row 1), and swapping wheels this late
would risk the verified CPU environment. Documented as the known enablement route.

faster-whisper CUDA needed **no** DLL fight: the pip `nvidia-cublas-cu12` / `nvidia-cudnn-cu12`
wheels resolve it once their `bin/` dirs are added via `os.add_dll_directory` (done in
`bench_whisper.py`). ctranslate2 reported `get_cuda_device_count()==1` and float16 support.

## Recommendation vs gate

**Gate: warm decode of a 15 s utterance in < 1 s on the chosen path.**

15 s estimated by linear interpolation between the two measured clips (fixed load-per-call
overhead + marginal per-audio-second), then cross-checked against the short-clip RTF:

| Path | 15 s warm decode (est.) | Meets < 1 s gate? | Cost |
|---|---|---|---|
| **Parakeet TDT int8 — sherpa-onnx CPU (8 threads)** | ~0.48 s | **YES** | 0 GPU, ~600 MB RAM |
| faster-whisper distil-large-v3 — CUDA fp16 | ~0.18 s | **YES** | 2.3 GB VRAM, GPU dep |
| faster-whisper large-v3 — CUDA fp16 | ~0.51 s | **YES** | 4.4 GB VRAM, GPU dep |

(Marginal seconds-per-audio-second: Parakeet 0.045, distil 0.0086, large-v3 0.038.)

**All three paths pass the gate.** Decision, consistent with PLAN D1/D2:

- **Primary: Parakeet TDT 0.6b-v2 int8 via sherpa-onnx, CPU int8.** It meets the gate on
  CPU alone (~0.48 s for 15 s, ~2x margin), needs no CUDA/cuDNN wheels, no VRAM, and leaves
  the 4090 entirely free. Transcript on jfk is exact with native punctuation + capitalization
  (shrinking the cleanup stage to fillers + user dictionary, per D11). This is the lowest-risk,
  lowest-footprint path and removes an entire class of GPU/driver dependency from the app.
- **Fallback (config-switchable): faster-whisper.** `distil-large-v3` CUDA fp16 is the
  fastest absolute (~0.18 s @ 15 s) and the long-form-insurance option, with `large-v3` for
  maximum long-utterance robustness. Both verified on `cuda` with the mandated D2 config
  (beam=1, `condition_on_previous_text=False`, Silero VAD trim).

### Not yet done in Phase 0 (needs the user, not the machine)

PLAN Phase 0 step 3 — "eyeball WER on YOUR voice/accent" — requires **your** recorded speech.
The infrastructure is delivered: run `spike/record_samples.py` (records numbered 16 kHz mono
WAVs from a selectable input device, default = the JBL WAVE BEAM endpoint, prints RMS per
sample), then re-run the two benchmark scripts pointed at those clips to compare Parakeet vs
Whisper on your accent over the earbuds. That personal-WER pass is the remaining input to
finalize the primary/fallback split; the latency gate itself is already decided by the numbers
above.
