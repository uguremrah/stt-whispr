"""stt-wispr: a fully-local private dictation pipeline for Windows 11.

Phase 1 delivers the core pipeline as a CLI: pinned-device WASAPI capture ->
Silero VAD trim -> STT engine -> deterministic cleanup -> stdout + clipboard,
with loud device-loss reporting (PLAN D3) and a per-utterance health log (D12).

No emoji anywhere in .py files (project convention).
"""

__version__ = "0.1.0"

APP_NAME = "stt-wispr"
