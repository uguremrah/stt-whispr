"""Pure UI model: state->UI mapping, level coalescing, waveform bars (PLAN D16/D17).

Qt-FREE and Win32-FREE by design. This is where every bit of UI logic that can be
reasoned about WITHOUT a running event loop lives, so it is unit-testable with plain
pytest (no QApplication, no display, no mic):

  * pill_mode_for_state / tray_status_for_state -- map the app_core State strings to a
    pill display mode and a tray icon bucket. Kept as a table, not scattered ifs, so the
    mapping is exhaustively testable and obvious to audit.
  * LevelCoalescer -- the mic level arrives from the audio callback thread far faster than
    the pill should repaint. The coalescer collapses a burst of raw RMS samples to ONE
    value per UI tick (peak-since-last-take), so the Qt event loop is never flooded (the
    brief's hard constraint) no matter how chatty the source is.
  * WaveformBars -- a fixed-width rolling buffer of bar heights that scrolls left as new
    levels arrive; this is the amplitude-history waveform the pill renders while RECORDING.
  * pulse_heights -- the gentle traveling shimmer the pill shows while TRANSCRIBING, so the
    user can SEE that speech ended and decoding is running (visually distinct from the live
    waveform). Deterministic in its phase, hence testable.
  * normalize_rms -- perceptual (dBFS) mapping of a linear RMS sample to a 0..1 bar height.

No emoji anywhere in this file (project convention for .py).
"""
import math

# ---- pill display modes (decoupled from the app_core State strings) --------
HIDDEN = "HIDDEN"
RECORDING = "RECORDING"
TRANSCRIBING = "TRANSCRIBING"
ERROR = "ERROR"

# ---- tray status buckets -> icon color -------------------------------------
IDLE = "idle"
REC = "recording"
BUSY = "transcribing"
LOST = "device_lost"
PAUSED = "paused"

# State strings are the values of app_core.State; imported here as literals ON PURPOSE
# so this module stays free of any dependency that could drag Qt/Win32 in transitively.
_PILL_BY_STATE = {
    "IDLE": HIDDEN,
    "RECORDING_PTT": RECORDING,
    "RECORDING_TOGGLE": RECORDING,
    "TRANSCRIBING": TRANSCRIBING,
    "INJECTING": HIDDEN,     # inject is a sub-second blip; the pill stays hidden
    "DEVICE_LOST": HIDDEN,
}

_TRAY_BY_STATE = {
    "IDLE": IDLE,
    "RECORDING_PTT": REC,
    "RECORDING_TOGGLE": REC,
    "TRANSCRIBING": BUSY,
    "INJECTING": BUSY,
    "DEVICE_LOST": LOST,
}


def pill_mode_for_state(state):
    """Map an app_core State string to a pill display mode (HIDDEN if unknown)."""
    return _PILL_BY_STATE.get(state, HIDDEN)


def tray_status_for_state(state):
    """Map an app_core State string to a tray icon bucket (idle if unknown)."""
    return _TRAY_BY_STATE.get(state, IDLE)


def _finite(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


class LevelCoalescer:
    """Collapse a flood of raw RMS samples to one value per UI tick.

    submit() is called from the audio callback thread (possibly many times between two
    pill frames); take() is called once per animation tick and returns the PEAK level
    seen since the previous take, then resets. Peak (not last/mean) so a brief loud
    transient still moves a bar -- the waveform should feel responsive, not averaged-out.
    Non-finite / negative samples are dropped rather than corrupting the peak.
    """

    def __init__(self):
        self._peak = 0.0
        self._count = 0

    def submit(self, level):
        v = _finite(level)
        if v is None:
            return
        if v < 0.0:
            v = 0.0
        if v > self._peak:
            self._peak = v
        self._count += 1

    def take(self):
        v = self._peak
        self._peak = 0.0
        self._count = 0
        return v

    @property
    def pending(self):
        """How many samples arrived since the last take (0 after take)."""
        return self._count


class WaveformBars:
    """Fixed-width rolling buffer of bar heights (0..1) that scrolls left on push.

    push(level) appends the newest normalized amplitude on the right and drops the
    oldest on the left, so `targets` reads as a left-to-right amplitude history -- the
    live waveform the pill draws while RECORDING.
    """

    def __init__(self, nbars=18):
        self.nbars = max(1, int(nbars))
        self._targets = [0.0] * self.nbars

    def push(self, level):
        v = _finite(level)
        if v is None:
            v = 0.0
        v = max(0.0, min(1.0, v))
        self._targets = self._targets[1:] + [v]

    @property
    def targets(self):
        return list(self._targets)

    def reset(self):
        self._targets = [0.0] * self.nbars


def pulse_heights(nbars, phase, base=0.16, amp=0.14):
    """Gentle traveling shimmer for the TRANSCRIBING state (deterministic in phase).

    Each bar oscillates around `base` with amplitude `amp`, offset by its index so the
    crest travels across the pill -- a calm "thinking" animation, clearly not the live
    waveform. Heights are clamped to [0, 1].
    """
    n = max(1, int(nbars))
    step = (2.0 * math.pi) / n
    out = []
    for i in range(n):
        y = base + amp * (0.5 + 0.5 * math.sin(phase + i * step))
        out.append(max(0.0, min(1.0, y)))
    return out


def normalize_rms(rms, floor_db=-55.0, ceil_db=-10.0):
    """Map a linear RMS sample (float32 audio, ~0..1) to a 0..1 bar height in dBFS space.

    Perceptual: silence floor at floor_db -> 0, loud speech at ceil_db -> 1, linear in
    between. dBFS (not raw linear) so quiet speech still visibly moves the bars.
    """
    r = _finite(rms)
    if r is None or r <= 1e-7:
        return 0.0
    db = 20.0 * math.log10(r)
    if db <= floor_db:
        return 0.0
    if db >= ceil_db:
        return 1.0
    return (db - floor_db) / (ceil_db - floor_db)
