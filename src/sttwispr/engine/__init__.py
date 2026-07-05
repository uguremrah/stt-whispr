"""STT engine abstraction (PLAN D1/D2).

One interface -- Engine.transcribe(samples, sr) -> str -- with two backends selected
by config: the primary Parakeet TDT (sherpa-onnx CPU int8) and the config-switchable
faster-whisper CUDA fallback. Callers never import a concrete backend; they call
load_engine(config).

No emoji anywhere in this file (project convention for .py).
"""


def load_engine(config):
    """Instantiate the engine named by config.engine ('parakeet' or 'whisper')."""
    name = (config.engine or "parakeet").strip().lower()
    if name == "parakeet":
        from .parakeet import ParakeetEngine

        return ParakeetEngine(
            model_dir=config.parakeet_model_dir,
            num_threads=config.parakeet_num_threads,
        )
    if name == "whisper":
        from .whisper import WhisperEngine

        return WhisperEngine(
            model=config.whisper_model,
            device=config.whisper_device,
            compute_type=config.whisper_compute_type,
            beam_size=config.whisper_beam_size,
        )
    raise ValueError(
        "Unknown engine %r in config (expected 'parakeet' or 'whisper')." % config.engine
    )
