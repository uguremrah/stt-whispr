"""Unit tests for the PURE dictation state machine (PLAN D8/D3).

No mic, no threads, no Windows calls: timestamps are supplied explicitly (or via an
injected clock), so hold-vs-tap discrimination and the device/busy policies are tested
deterministically. Covers the four cases the Phase 2 brief calls out:
  * hold-release-after-tap_ms   -> push-to-talk stop
  * tap-then-tap                -> toggle start then stop
  * hotkey during TRANSCRIBING  -> REFUSE (documented policy: no re-entrancy, no queue)
  * device-lost during recording-> discard + block
"""
from sttwispr.app_core import DictationStateMachine, State, Event, Act


def kinds(actions):
    return [a.kind for a in actions]


def find(actions, kind):
    for a in actions:
        if a.kind == kind:
            return a
    return None


# ---- hold vs tap (D8) ------------------------------------------------------
def test_key_down_starts_recording_immediately():
    sm = DictationStateMachine(tap_ms=300)
    acts = sm.on_event(Event.KEY_DOWN, ts=0.0)
    assert sm.state == State.RECORDING_PTT
    assert Act.START_RECORDING in kinds(acts)


def test_hold_release_after_tap_ms_is_ptt_stop():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    acts = sm.on_event(Event.KEY_UP, ts=0.5)  # 500 ms > 300 ms -> push-to-talk release
    assert sm.state == State.TRANSCRIBING
    stop = find(acts, Act.STOP_AND_TRANSCRIBE)
    assert stop is not None and stop.info["mode"] == "ptt"


def test_quick_tap_latches_toggle_and_keeps_recording():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    acts = sm.on_event(Event.KEY_UP, ts=0.10)  # 100 ms <= 300 ms -> latch toggle
    assert sm.state == State.RECORDING_TOGGLE
    # No stop yet: recording continues in toggle mode.
    assert Act.STOP_AND_TRANSCRIBE not in kinds(acts)


def test_boundary_hold_equal_tap_ms_latches_toggle():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    acts = sm.on_event(Event.KEY_UP, ts=0.300)  # exactly tap_ms -> toggle (<=)
    assert sm.state == State.RECORDING_TOGGLE
    assert Act.STOP_AND_TRANSCRIBE not in kinds(acts)


def test_tap_then_tap_stops_in_toggle_mode():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    sm.on_event(Event.KEY_UP, ts=0.10)          # latch toggle
    acts = sm.on_event(Event.KEY_DOWN, ts=5.0)  # second tap starts -> stop
    assert sm.state == State.TRANSCRIBING
    stop = find(acts, Act.STOP_AND_TRANSCRIBE)
    assert stop is not None and stop.info["mode"] == "toggle"
    # The trailing key-up of the stopping tap is ignored while transcribing.
    acts2 = sm.on_event(Event.KEY_UP, ts=5.05)
    assert sm.state == State.TRANSCRIBING
    assert acts2 == []


def test_injected_clock_used_when_ts_omitted():
    ticks = iter([0.0, 0.5])  # down at 0.0, up at 0.5 -> 500 ms -> PTT
    sm = DictationStateMachine(tap_ms=300, clock=lambda: next(ticks))
    sm.on_event(Event.KEY_DOWN)  # no ts -> uses clock
    acts = sm.on_event(Event.KEY_UP)
    assert sm.state == State.TRANSCRIBING
    assert Act.STOP_AND_TRANSCRIBE in kinds(acts)


# ---- transcribe / inject lifecycle + refuse policy -------------------------
def _drive_to_transcribing(sm):
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    sm.on_event(Event.KEY_UP, ts=1.0)  # long hold -> PTT stop -> TRANSCRIBING
    assert sm.state == State.TRANSCRIBING


def test_full_ptt_cycle_reaches_idle_via_inject():
    sm = DictationStateMachine(tap_ms=300)
    _drive_to_transcribing(sm)
    acts = sm.on_event(Event.TRANSCRIBE_DONE, payload={"empty": False})
    assert sm.state == State.INJECTING
    assert Act.INJECT in kinds(acts)
    acts2 = sm.on_event(Event.INJECT_DONE)
    assert sm.state == State.IDLE


def test_empty_utterance_skips_injection():
    sm = DictationStateMachine(tap_ms=300)
    _drive_to_transcribing(sm)
    acts = sm.on_event(Event.TRANSCRIBE_DONE, payload={"empty": True})
    assert sm.state == State.IDLE
    assert Act.INJECT not in kinds(acts)


def test_hotkey_during_transcribing_is_refused_not_reentrant():
    sm = DictationStateMachine(tap_ms=300)
    _drive_to_transcribing(sm)
    acts = sm.on_event(Event.KEY_DOWN, ts=1.1)
    assert sm.state == State.TRANSCRIBING          # unchanged: no re-entrancy
    assert kinds(acts) == [Act.REFUSE]
    assert Act.START_RECORDING not in kinds(acts)


def test_hotkey_during_injecting_is_refused():
    sm = DictationStateMachine(tap_ms=300)
    _drive_to_transcribing(sm)
    sm.on_event(Event.TRANSCRIBE_DONE, payload={"empty": False})
    assert sm.state == State.INJECTING
    acts = sm.on_event(Event.KEY_DOWN, ts=2.0)
    assert sm.state == State.INJECTING
    assert kinds(acts) == [Act.REFUSE]


# ---- device loss (D3) ------------------------------------------------------
def test_device_lost_during_ptt_recording_discards_and_blocks():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    acts = sm.on_event(Event.DEVICE_LOST)
    assert sm.state == State.DEVICE_LOST
    assert Act.DISCARD_RECORDING in kinds(acts)


def test_device_lost_during_toggle_recording_discards():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.KEY_DOWN, ts=0.0)
    sm.on_event(Event.KEY_UP, ts=0.1)  # latch toggle
    acts = sm.on_event(Event.DEVICE_LOST)
    assert sm.state == State.DEVICE_LOST
    assert Act.DISCARD_RECORDING in kinds(acts)


def test_device_lost_blocks_recording_and_restore_resumes():
    sm = DictationStateMachine(tap_ms=300)
    sm.on_event(Event.DEVICE_LOST)
    assert sm.state == State.DEVICE_LOST
    acts = sm.on_event(Event.KEY_DOWN, ts=0.0)  # pressing hotkey while blocked
    assert sm.state == State.DEVICE_LOST
    assert kinds(acts) == [Act.REFUSE]
    acts2 = sm.on_event(Event.DEVICE_RESTORED)
    assert sm.state == State.IDLE


def test_device_lost_mid_transcribe_defers_then_blocks():
    sm = DictationStateMachine(tap_ms=300)
    _drive_to_transcribing(sm)
    acts = sm.on_event(Event.DEVICE_LOST)       # audio already captured -> defer
    assert sm.state == State.TRANSCRIBING
    assert Act.DISCARD_RECORDING not in kinds(acts)
    sm.on_event(Event.TRANSCRIBE_DONE, payload={"empty": True})
    assert sm.state == State.DEVICE_LOST         # blocks after the utterance finishes
