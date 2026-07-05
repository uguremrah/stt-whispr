"""State machine + orchestrator for the foreground dictation loop (PLAN D7-D10).

Two layers, deliberately split:

  * DictationStateMachine -- a PURE class. Transitions do NO I/O: they mutate a tiny bit
    of state and RETURN a list of Action requests. The clock is injectable and every event
    carries its own timestamp, so hold-vs-tap discrimination (D8) is unit-testable with no
    mic, no threads, and no wall clock. This is the class tests/test_app_core.py exercises.

  * Orchestrator -- binds the machine to the real world: the WH_KEYBOARD_LL hotkey hook,
    the pinned-device monitor, the recorder, Silero VAD, the (already warm) engine, cleanup,
    injection, and the health log. It owns the single event queue that every input feeds
    into, executes the Actions the machine returns, and prints state transitions.

Hotkey-during-TRANSCRIBING / INJECTING policy (chosen, documented):
    REFUSE, do not re-enter and do not queue a second utterance. A hotkey press while an
    utterance is still being transcribed or injected is ignored with a one-line "busy"
    message. Rationale: re-entrancy would race two recordings/injections over one clipboard
    and one focused window; a hidden queue would inject a stale utterance into whatever
    window happens to be focused later (a worse version of the D10 bug). Refusing is the
    only option with no surprising delayed side effect.

Injected-event policy (gotcha #2): the production hook is built with ignore_injected=True so
our own Ctrl+V (and any other synthetic input) cannot re-trigger the hotkey. The smoke test
builds the hook with ignore_injected=False because it drives the hotkey via SendInput on
purpose; that switch is the only difference between the two.

Device-lost policy (D3): losing the pinned mic while recording DISCARDS the in-flight audio
(it may be partly from a silent/dropped device) and blocks further recording until restore.
Loss during transcribe/inject cannot corrupt already-captured audio, so the utterance is
allowed to finish, but the app then drops into DEVICE_LOST until the mic returns.

No emoji anywhere in this file (project convention for .py).
"""
import queue
import sys
import time
from collections import namedtuple

from . import clipboard
from . import health
from . import inject as injectmod
from . import vad as vadmod
from .devices import DeviceMonitor, find_pinned_endpoint, resolve_capture_device
from .recorder import Recorder, TARGET_SR, rms_dbfs


# ---- state / event / action vocabulary ------------------------------------
class State:
    IDLE = "IDLE"
    RECORDING_PTT = "RECORDING_PTT"        # key held; mode still undecided (may latch toggle)
    RECORDING_TOGGLE = "RECORDING_TOGGLE"  # latched after a quick tap; recording continues
    TRANSCRIBING = "TRANSCRIBING"
    INJECTING = "INJECTING"
    DEVICE_LOST = "DEVICE_LOST"


class Event:
    KEY_DOWN = "KEY_DOWN"
    KEY_UP = "KEY_UP"
    DEVICE_LOST = "DEVICE_LOST"
    DEVICE_RESTORED = "DEVICE_RESTORED"
    TRANSCRIBE_DONE = "TRANSCRIBE_DONE"    # payload: {"empty": bool}
    INJECT_DONE = "INJECT_DONE"
    SHUTDOWN = "SHUTDOWN"


# Action requests the orchestrator fulfils. `info` carries small payloads (mode, message).
Action = namedtuple("Action", ["kind", "info"])


class Act:
    START_RECORDING = "START_RECORDING"
    STOP_AND_TRANSCRIBE = "STOP_AND_TRANSCRIBE"
    DISCARD_RECORDING = "DISCARD_RECORDING"
    INJECT = "INJECT"
    NOTIFY = "NOTIFY"          # info={"msg": ...} -- console line only
    REFUSE = "REFUSE"          # info={"msg": ...} -- hotkey ignored, busy/blocked


def _act(kind, **info):
    return Action(kind, info)


class DictationStateMachine:
    """Pure hold/tap + device state machine (D8/D3). No I/O; returns Action lists.

    on_event(event, ts, payload) mutates state and returns the actions to perform.
    `ts` is a monotonic timestamp supplied by the caller (the hook stamps key events);
    when omitted it falls back to the injected clock. `tap_ms` is the hold/tap boundary.
    """

    def __init__(self, tap_ms=300, clock=time.monotonic):
        self.tap_ms = int(tap_ms)
        self._clock = clock
        self.state = State.IDLE
        self._t_down = None
        self._pending_device_lost = False  # loss seen during transcribe/inject

    def on_event(self, event, ts=None, payload=None):
        if ts is None:
            ts = self._clock()
        handler = getattr(self, "_on_" + self.state.lower())
        return handler(event, ts, payload or {})

    # -- IDLE ---------------------------------------------------------------
    def _on_idle(self, event, ts, payload):
        if event == Event.KEY_DOWN:
            self.state = State.RECORDING_PTT
            self._t_down = ts
            return [_act(Act.START_RECORDING),
                    _act(Act.NOTIFY, msg="[REC] listening (hold = push-to-talk, quick release = toggle)")]
        if event == Event.DEVICE_LOST:
            self.state = State.DEVICE_LOST
            return [_act(Act.NOTIFY, msg="[DEVICE LOST] pinned mic gone; recording blocked until it returns")]
        return []

    # -- RECORDING_PTT (key down, undecided) --------------------------------
    def _on_recording_ptt(self, event, ts, payload):
        if event == Event.KEY_UP:
            held_ms = (ts - self._t_down) * 1000.0 if self._t_down is not None else 0.0
            if held_ms <= self.tap_ms:
                self.state = State.RECORDING_TOGGLE
                return [_act(Act.NOTIFY,
                             msg="[REC toggle] latched (held %.0f ms <= %d) -- tap again to stop"
                                 % (held_ms, self.tap_ms))]
            self.state = State.TRANSCRIBING
            return [_act(Act.STOP_AND_TRANSCRIBE, mode="ptt"),
                    _act(Act.NOTIFY, msg="[REC ptt] released after %.0f ms -> transcribing" % held_ms)]
        if event == Event.DEVICE_LOST:
            self.state = State.DEVICE_LOST
            return [_act(Act.DISCARD_RECORDING),
                    _act(Act.NOTIFY, msg="[DEVICE LOST] during recording -- audio discarded, recording blocked")]
        return []

    # -- RECORDING_TOGGLE (latched) -----------------------------------------
    def _on_recording_toggle(self, event, ts, payload):
        if event == Event.KEY_DOWN:
            self.state = State.TRANSCRIBING
            return [_act(Act.STOP_AND_TRANSCRIBE, mode="toggle"),
                    _act(Act.NOTIFY, msg="[REC toggle] stopped -> transcribing")]
        if event == Event.DEVICE_LOST:
            self.state = State.DEVICE_LOST
            return [_act(Act.DISCARD_RECORDING),
                    _act(Act.NOTIFY, msg="[DEVICE LOST] during recording -- audio discarded, recording blocked")]
        return []

    # -- TRANSCRIBING -------------------------------------------------------
    def _on_transcribing(self, event, ts, payload):
        if event == Event.KEY_DOWN:
            return [_act(Act.REFUSE, msg="[busy] transcribing the previous utterance; hotkey ignored")]
        if event == Event.TRANSCRIBE_DONE:
            if payload.get("empty"):
                return self._finish([_act(Act.NOTIFY, msg="[EMPTY] no speech above VAD threshold; nothing injected")])
            self.state = State.INJECTING
            return [_act(Act.INJECT)]
        if event == Event.DEVICE_LOST:
            self._pending_device_lost = True
            return [_act(Act.NOTIFY, msg="[DEVICE LOST] mid-transcribe; will block after this utterance")]
        if event == Event.DEVICE_RESTORED:
            self._pending_device_lost = False
        return []

    # -- INJECTING ----------------------------------------------------------
    def _on_injecting(self, event, ts, payload):
        if event == Event.KEY_DOWN:
            return [_act(Act.REFUSE, msg="[busy] injecting the previous utterance; hotkey ignored")]
        if event == Event.INJECT_DONE:
            return self._finish([])
        if event == Event.DEVICE_LOST:
            self._pending_device_lost = True
            return [_act(Act.NOTIFY, msg="[DEVICE LOST] mid-inject; will block after this utterance")]
        if event == Event.DEVICE_RESTORED:
            self._pending_device_lost = False
        return []

    # -- DEVICE_LOST --------------------------------------------------------
    def _on_device_lost(self, event, ts, payload):
        if event == Event.KEY_DOWN:
            return [_act(Act.REFUSE, msg="[DEVICE LOST] pinned mic absent; refusing to record (PLAN D3)")]
        if event == Event.DEVICE_RESTORED:
            self.state = State.IDLE
            self._pending_device_lost = False
            return [_act(Act.NOTIFY, msg="[IDLE] pinned mic restored; ready")]
        return []

    # -- helpers ------------------------------------------------------------
    def _finish(self, actions):
        """End of an utterance: return to IDLE, or DEVICE_LOST if a loss is pending."""
        if self._pending_device_lost:
            self.state = State.DEVICE_LOST
            self._pending_device_lost = False
            return actions + [_act(Act.NOTIFY, msg="[DEVICE LOST] recording blocked until the pinned mic returns")]
        self.state = State.IDLE
        return actions + [_act(Act.NOTIFY, msg="[IDLE] ready")]


# ---- orchestrator ---------------------------------------------------------
_Ev = namedtuple("_Ev", ["kind", "ts", "payload"])


class Orchestrator:
    """Bind the state machine to the hotkey hook, device monitor, and pipeline.

    Single-threaded consumer: every input source (hook thread, device COM thread, the
    orchestrator's own transcribe/inject steps) pushes onto one queue; run() drains it on
    the calling thread so Ctrl+C lands here. Heavy work (transcribe, inject) runs inline
    while the machine sits in TRANSCRIBING/INJECTING, so hotkeys pressed meanwhile refuse.
    """

    def __init__(self, config, engine, on_line=None, ignore_injected=True,
                 on_state=None, on_level=None, on_notify=None):
        self.config = config
        self.engine = engine
        # gotcha #2: production ignores injected events so our own Ctrl+V can't
        # re-trigger the hotkey. The smoke test sets this False to drive the hotkey
        # via SendInput on purpose. This is the ONLY behavioral difference for test mode.
        self._ignore_injected = bool(ignore_injected)
        self._on_line = on_line or (lambda s: print(s, flush=True))
        # Phase 3 UI hooks (PLAN D16/D17): PLAIN callables, NO Qt here. The tray app wires
        # these to Qt signal.emit (thread-safe, queued to the UI thread); the console `run`
        # path leaves them as no-ops. Keeping app_core Qt-free is the portability boundary.
        #   on_state(state_str)       -- called on every state-machine transition
        #   on_level(rms_float)       -- forwarded straight to the Recorder's live-level hook
        #   on_notify(kind, message)  -- discrete events: device_lost/device_restored/
        #                                inject_abort/paused/resumed
        self._on_state = on_state or (lambda s: None)
        self._on_level = on_level or (lambda x: None)
        self._on_notify = on_notify or (lambda kind, msg: None)
        self._paused = False
        self._q = queue.Queue()
        self._machine = DictationStateMachine(tap_ms=config.hotkey_tap_ms)
        self._hotkey = None
        self._monitor = None
        self._recorder = None
        self._focus_hwnd = None
        self._rec_device = None   # (id, name) of the pinned endpoint used for this recording
        self._vad = None
        # Cache the resolved capture device so START_RECORDING does NOT pay the PortAudio
        # re-scan cost on the hot path -- resolve_capture_device() re-inits PortAudio (~1 s),
        # which would eat the first second of every utterance (brief: start capture on
        # key-DOWN immediately). Resolved once at startup and refreshed on device-restore
        # (a Bluetooth reconnect can change the sounddevice index).
        self._cached = None       # (index, native_sr, endpoint_id, endpoint_name) or None

    # -- input plumbing (all push onto the one queue) -----------------------
    def _on_hotkey(self, kind, ts):
        # Paused (tray "Pause listening"): swallow hotkey events so no recording starts.
        # Read of a bool is atomic in CPython; this runs on the hook thread and must stay
        # trivial (gotcha #1). Dropping the DOWN and any later UP keeps the machine in IDLE.
        if self._paused:
            return
        self._q.put(_Ev(Event.KEY_DOWN if kind == "down" else Event.KEY_UP, ts, None))

    def _on_device_lost(self):
        self._q.put(_Ev(Event.DEVICE_LOST, None, None))

    def _on_device_restored(self):
        self._q.put(_Ev(Event.DEVICE_RESTORED, None, None))

    def _on_reinstall(self, count):
        # Called from the hook watchdog thread: log the silent-removal recovery (gotcha #1).
        self._on_line("[HOOK] heartbeat re-installed the keyboard hook (#%d) -- Windows had "
                      "silently removed it" % count)
        try:
            health.append(health.make_record(
                device_id="", device_name="", rms_dbfs=float("nan"), audio_s=0.0,
                vad_trimmed_s=0.0, decode_ms=0.0, engine=getattr(self.engine, "name", ""),
                chars_out=0, extra={"event": "hook_reinstalled", "reinstall_count": count},
            ))
        except Exception:
            pass

    # -- lifecycle ----------------------------------------------------------
    def start(self):
        from .hotkey import HotkeyListener
        self._vad = vadmod.SileroVAD()
        self._monitor = DeviceMonitor(
            self.config.device_match,
            on_lost=self._on_device_lost,
            on_restored=self._on_device_restored,
        ).start()
        # If the pinned mic is already absent at startup, begin in DEVICE_LOST.
        # (Device resolution happens at the top of run(), on the run thread -- see below.)
        if not self._monitor.present:
            self._q.put(_Ev(Event.DEVICE_LOST, None, None))
        self._hotkey = HotkeyListener(
            modifiers=self.config.hotkey_modifiers,
            key=self.config.hotkey_key,
            on_event=self._on_hotkey,
            ignore_injected=self._ignore_injected,
            heartbeat_s=self.config.hotkey_heartbeat_s,
            on_reinstall=self._on_reinstall,
        ).start()
        return self

    def stop(self):
        if self._hotkey is not None:
            self._hotkey.stop()
        if self._monitor is not None:
            self._monitor.stop()
        if self._recorder is not None:
            try:
                self._recorder.stop()
            except Exception:
                pass
            self._recorder = None

    def shutdown(self):
        self._q.put(_Ev(Event.SHUTDOWN, None, None))

    def pause(self):
        """Stop reacting to the hotkey (tray "Pause listening"). Thread-safe flag flip."""
        self._paused = True
        self._on_line("[PAUSED] listening paused; hotkey ignored until resumed")
        self._on_notify("paused", "Dictation paused")

    def resume(self):
        """Resume reacting to the hotkey (tray "Resume listening")."""
        self._paused = False
        self._on_line("[RESUMED] listening resumed")
        self._on_notify("resumed", "Dictation resumed")

    @property
    def paused(self):
        return self._paused

    # -- main loop ----------------------------------------------------------
    def run(self):
        """Drain the event queue until SHUTDOWN or KeyboardInterrupt."""
        # Resolve + cache the capture device on THIS thread before the loop. This also
        # initializes PortAudio's WASAPI backend (which CoInitializes the calling thread);
        # streams opened later on this same thread then succeed. Doing it here (once) keeps
        # the per-keypress START_RECORDING path free of the ~1 s PortAudio re-scan while
        # ensuring the recording thread is the one WASAPI was initialized on.
        self._resolve_device()
        self._on_line("[IDLE] ready -- press %s to dictate (Ctrl+C to quit)"
                      % self._hotkey_label())
        # Emit the starting state so the UI shows the right tray icon before the first event
        # (IDLE normally, or DEVICE_LOST if the pinned mic was already absent at startup).
        self._emit_state(self._machine.state, None)
        while True:
            try:
                # Poll with a timeout, never block forever: a bare queue.get() blocks in C
                # on Windows and the interpreter never runs the pending SIGINT/SIGBREAK
                # handler, so Ctrl+C would be swallowed. The timeout hands control back to
                # Python each tick so the interrupt is delivered promptly.
                ev = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if ev.kind == Event.SHUTDOWN:
                break
            # Keep the cached capture device in sync with the pinned mic's presence,
            # on THIS thread (resolve re-inits PortAudio; never do that on the COM thread).
            if ev.kind == Event.DEVICE_LOST:
                self._cached = None
            elif ev.kind == Event.DEVICE_RESTORED:
                self._resolve_device()
            prev_state = self._machine.state
            actions = self._machine.on_event(ev.kind, ev.ts, ev.payload)
            new_state = self._machine.state
            # Emit the state change BEFORE _apply runs: the heavy STOP_AND_TRANSCRIBE /
            # INJECT work executes inline inside _apply, so notifying here lets the pill
            # switch to the TRANSCRIBING pulse (on the UI thread) WHILE decoding runs,
            # instead of only after it finishes.
            if new_state != prev_state:
                self._emit_state(new_state, prev_state)
            self._apply(actions)

    def _emit_state(self, new_state, prev_state):
        """Push a state transition to the UI hooks (state icon + device-change toasts)."""
        self._on_state(new_state)
        if new_state == State.DEVICE_LOST and prev_state != State.DEVICE_LOST:
            self._on_notify("device_lost", "Pinned microphone lost; recording blocked")
        elif prev_state == State.DEVICE_LOST and new_state == State.IDLE:
            self._on_notify("device_restored", "Pinned microphone restored; ready")

    def _hotkey_label(self):
        return "+".join([m.capitalize() for m in self.config.hotkey_modifiers] + [self.config.hotkey_key.upper()])

    # -- action execution (all the I/O lives here) --------------------------
    def _apply(self, actions):
        for a in actions:
            if a.kind == Act.NOTIFY or a.kind == Act.REFUSE:
                self._on_line(a.info["msg"])
            elif a.kind == Act.START_RECORDING:
                self._do_start_recording()
            elif a.kind == Act.DISCARD_RECORDING:
                self._do_discard_recording()
            elif a.kind == Act.STOP_AND_TRANSCRIBE:
                self._do_stop_and_transcribe()
            elif a.kind == Act.INJECT:
                self._do_inject()

    def _resolve_device(self):
        """Resolve + cache the pinned capture device (index, native_sr, id, name).

        Off the hot path (startup / device-restore). Sets self._cached to None if the
        pinned mic is absent so START_RECORDING can bounce straight to DEVICE_LOST.
        """
        pinned = find_pinned_endpoint(self.config.device_match)
        if pinned is None or not pinned.is_active:
            self._cached = None
            return
        resolved = resolve_capture_device(self.config.device_match)
        if resolved is None:
            self._cached = None
            return
        idx, _sd_name, native_sr = resolved
        self._cached = (idx, int(native_sr), pinned.id, pinned.name)

    def _do_start_recording(self):
        # Hot path: NO device re-scan here (see self._cached). Just open the stream.
        if self._cached is None or not self._monitor.present:
            self._q.put(_Ev(Event.DEVICE_LOST, None, None))
            return
        idx, native_sr, dev_id, dev_name = self._cached
        self._rec_device = (dev_id, dev_name)
        self._focus_hwnd = injectmod.foreground_window()  # D10: capture target at START
        # on_level drives the pill's live waveform; harmless no-op in console mode.
        self._recorder = Recorder(idx, native_sr=native_sr, on_level=self._on_level).start()

    def _do_discard_recording(self):
        if self._recorder is not None:
            try:
                self._recorder.stop()
            except Exception:
                pass
            self._recorder = None
        self._focus_hwnd = None

    def _do_stop_and_transcribe(self):
        """Stop capture, VAD-trim, transcribe, clean, health-log. Push TRANSCRIBE_DONE.

        Runs inline (state == TRANSCRIBING throughout) so hotkeys pressed during this
        window refuse rather than starting a second recording.
        """
        empty = True
        self._last_text = ""
        try:
            if self._recorder is None:
                self._q.put(_Ev(Event.TRANSCRIBE_DONE, None, {"empty": True}))
                return
            samples, meta = self._recorder.stop()
            self._recorder = None
            audio_s = len(samples) / TARGET_SR
            level = rms_dbfs(samples)
            self._on_line("[TRANSCRIBING] %.2f s @ %d Hz (rms=%.1f dBFS, path=%s, xruns=%d)"
                          % (audio_s, TARGET_SR, level, meta["capture_path"], meta["xruns"]))
            trimmed, is_empty, trimmed_out_s = vadmod.trim(
                samples, vad=self._vad,
                threshold=self.config.vad_threshold,
                min_speech_ms=self.config.vad_min_speech_ms,
                speech_pad_ms=self.config.vad_speech_pad_ms,
            )
            text = ""
            decode_ms = 0.0
            if not is_empty:
                from . import cleanup
                from .config import load_corrections
                t0 = time.perf_counter()
                raw = self.engine.transcribe(trimmed, TARGET_SR)
                decode_ms = (time.perf_counter() - t0) * 1000.0
                text = cleanup.clean(raw, replacements=load_corrections())
            empty = is_empty or not text
            self._last_text = text
            dev_id, dev_name = self._rec_device or ("", "")
            health.append(health.make_record(
                device_id=dev_id, device_name=dev_name, rms_dbfs=level, audio_s=audio_s,
                vad_trimmed_s=trimmed_out_s, decode_ms=decode_ms,
                engine=getattr(self.engine, "name", self.config.engine),
                chars_out=len(text),
                extra={"capture_path": meta["capture_path"], "xruns": meta["xruns"],
                       "empty": bool(empty)},
            ))
        except Exception as e:  # never let one bad utterance kill the loop
            self._on_line("[ERROR] transcription failed: %r" % e)
            empty = True
        self._q.put(_Ev(Event.TRANSCRIBE_DONE, None, {"empty": empty}))

    def _do_inject(self):
        """Run the injection sequence and push INJECT_DONE. Always leaves text on clipboard
        in any degraded path (gotcha #4)."""
        text = getattr(self, "_last_text", "") or ""
        try:
            result = injectmod.inject(text, self._focus_hwnd, self.config)
            if result.injected:
                self._on_line("[INJECTED %d chars -> %s] via %s"
                              % (result.chars, result.process_name or "?", result.mode))
            else:
                self._on_line("[CLIPBOARD-ONLY %d chars] %s (transcript left on clipboard for manual paste)"
                              % (result.chars, result.reason))
                # Degraded path (focus moved / elevated target / modifiers held): flash the
                # pill and toast so the user knows the text is on the clipboard, not typed.
                self._on_notify("inject_abort",
                                "Injection aborted (%s); transcript on clipboard" % result.reason)
        except Exception as e:
            # Last-ditch: at least keep the transcript on the clipboard.
            try:
                clipboard.set_text(text)
            except Exception:
                pass
            self._on_line("[ERROR] injection failed: %r (transcript left on clipboard)" % e)
            self._on_notify("inject_abort", "Injection failed; transcript on clipboard")
        finally:
            self._focus_hwnd = None
            self._q.put(_Ev(Event.INJECT_DONE, None, None))


def run_app(config, engine, ignore_injected=True):
    """Build and run the foreground dictation loop until Ctrl+C. Clean teardown always.

    ignore_injected defaults True (production: our own SendInput can't re-trigger the
    hotkey). The `run` CLI flips it to False when STTWISPR_SEE_INJECTED=1 so an automated
    driver can push a synthetic hotkey through this exact entry point (gotcha #2 test mode).
    """
    import signal

    orch = Orchestrator(config, engine, ignore_injected=ignore_injected).start()

    # Map Ctrl+Break (SIGBREAK) to the same clean shutdown as Ctrl+C, so a headless driver
    # in a new process group can request teardown reliably on Windows.
    if hasattr(signal, "SIGBREAK"):
        def _on_break(_sig, _frm):
            raise KeyboardInterrupt
        try:
            signal.signal(signal.SIGBREAK, _on_break)
        except (ValueError, OSError):
            pass  # not on the main thread; Ctrl+C still works

    try:
        orch.run()
    except KeyboardInterrupt:
        print("\n[SHUTDOWN] interrupt received -- unhooking and tearing down ...",
              file=sys.stderr, flush=True)
    finally:
        orch.stop()
    print("[SHUTDOWN] clean: hook removed, device monitor stopped, COM released.",
          file=sys.stderr, flush=True)
    return 0
