"""Unit tests for the pure UI model (PLAN D16/D17): no Qt, no display, no mic.

Covers exactly the pure logic Phase 3 adds -- state->UI mapping, level coalescing, the
rolling waveform, the transcribing pulse, and the dBFS level normalizer -- so the visual
layer's decisions are pinned deterministically without a QApplication.
"""
import math

from sttwispr.ui import model


# ---- state -> UI mapping ---------------------------------------------------
def test_pill_mode_for_every_state():
    assert model.pill_mode_for_state("IDLE") == model.HIDDEN
    assert model.pill_mode_for_state("RECORDING_PTT") == model.RECORDING
    assert model.pill_mode_for_state("RECORDING_TOGGLE") == model.RECORDING
    assert model.pill_mode_for_state("TRANSCRIBING") == model.TRANSCRIBING
    assert model.pill_mode_for_state("INJECTING") == model.HIDDEN
    assert model.pill_mode_for_state("DEVICE_LOST") == model.HIDDEN


def test_pill_mode_unknown_state_is_hidden():
    assert model.pill_mode_for_state("SOMETHING_ELSE") == model.HIDDEN


def test_tray_status_for_every_state():
    assert model.tray_status_for_state("IDLE") == model.IDLE
    assert model.tray_status_for_state("RECORDING_PTT") == model.REC
    assert model.tray_status_for_state("RECORDING_TOGGLE") == model.REC
    assert model.tray_status_for_state("TRANSCRIBING") == model.BUSY
    assert model.tray_status_for_state("INJECTING") == model.BUSY
    assert model.tray_status_for_state("DEVICE_LOST") == model.LOST


# ---- level coalescing (never flood the event loop) -------------------------
def test_coalescer_takes_peak_since_last_take():
    c = model.LevelCoalescer()
    for v in (0.1, 0.4, 0.2, 0.35):
        c.submit(v)
    assert c.pending == 4
    assert c.take() == 0.4          # peak, not last or mean
    assert c.pending == 0


def test_coalescer_resets_after_take():
    c = model.LevelCoalescer()
    c.submit(0.5)
    assert c.take() == 0.5
    assert c.take() == 0.0          # nothing submitted since -> 0
    c.submit(0.2)
    assert c.take() == 0.2


def test_coalescer_drops_nonfinite_and_negative():
    c = model.LevelCoalescer()
    c.submit(float("nan"))
    c.submit(float("inf"))
    c.submit(None)
    assert c.pending == 0
    c.submit(-0.9)                  # clamped to 0, still counts as a sample
    assert c.pending == 1
    assert c.take() == 0.0


# ---- rolling waveform ------------------------------------------------------
def test_waveform_scrolls_left_and_keeps_width():
    w = model.WaveformBars(nbars=4)
    assert w.targets == [0.0, 0.0, 0.0, 0.0]
    w.push(0.5)
    assert w.targets == [0.0, 0.0, 0.0, 0.5]
    w.push(1.0)
    assert w.targets == [0.0, 0.0, 0.5, 1.0]
    w.push(0.25)
    w.push(0.75)
    w.push(0.9)                     # oldest (0.0) falls off the left
    assert len(w.targets) == 4
    assert w.targets == [1.0, 0.25, 0.75, 0.9]


def test_waveform_clamps_and_resets():
    w = model.WaveformBars(nbars=3)
    w.push(5.0)                     # clamped high
    w.push(-2.0)                    # clamped low
    assert w.targets == [0.0, 1.0, 0.0]
    w.reset()
    assert w.targets == [0.0, 0.0, 0.0]


# ---- transcribing pulse ----------------------------------------------------
def test_pulse_is_bounded_and_deterministic():
    a = model.pulse_heights(18, phase=1.234)
    b = model.pulse_heights(18, phase=1.234)
    assert a == b                                   # deterministic in phase
    assert len(a) == 18
    assert all(0.0 <= h <= 1.0 for h in a)


def test_pulse_moves_with_phase():
    a = model.pulse_heights(18, phase=0.0)
    b = model.pulse_heights(18, phase=math.pi / 2)
    assert a != b                                   # the crest travels


# ---- dBFS normalizer -------------------------------------------------------
def test_normalize_rms_floor_and_ceiling():
    assert model.normalize_rms(0.0) == 0.0
    assert model.normalize_rms(1e-9) == 0.0
    assert model.normalize_rms(1.0) == 1.0          # 0 dBFS >> ceiling
    assert model.normalize_rms(float("nan")) == 0.0


def test_normalize_rms_is_monotonic_in_band():
    # A louder RMS inside the band must map to a taller bar.
    quiet = model.normalize_rms(0.003)   # ~ -50 dBFS
    loud = model.normalize_rms(0.1)      # ~ -20 dBFS
    assert 0.0 <= quiet < loud <= 1.0
