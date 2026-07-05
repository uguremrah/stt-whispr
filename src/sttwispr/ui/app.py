"""Tray-app controller: QApplication on the main thread, orchestrator on a worker (D16/D17).

This is the restructure the Phase 3 brief calls for. In console `run` mode the Orchestrator
owns the main thread; here QApplication owns the main thread (Qt requires it, and every
QWidget must be created after QApplication and on that thread), and the Orchestrator runs on
a dedicated worker thread. Cross-thread communication is one-directional and Qt-safe:

    worker/audio threads --(plain callables)--> Orchestrator's on_state/on_level/on_notify
                         --(Bridge signal.emit, thread-safe)--> queued to the Qt thread
                         --> Pill / Tray slots run on the Qt thread only.

The Bridge exists precisely so app_core can stay Qt-free (D17): app_core calls plain
callables; those callables happen to be `signal.emit`, and Qt auto-queues the delivery to
the main thread. No Qt object is ever touched off the Qt thread.

Quit tears down cleanly: shutdown the orchestrator (unhook keyboard hook + stop device
monitor + release COM on the worker), join the worker, then quit Qt.

This module imports Qt but NOT Win32/ctypes (D17). The AppUserModelID / pythonw-stdout
glue lives in __main__.py, the sanctioned place for Windows-specific setup.

No emoji anywhere in this file (project convention for .py).
"""
import threading

from PySide6 import QtCore, QtWidgets

from ..app_core import Orchestrator
from . import model
from .pill import Pill
from .tray import Tray


class Bridge(QtCore.QObject):
    """Thread-safe hand-off from the orchestrator's threads to the Qt thread.

    Emitting a signal from another thread is thread-safe in Qt; with the default
    (auto) connection Qt queues the slot call onto the receiver's (Qt main) thread.
    """

    stateChanged = QtCore.Signal(str)      # app_core State string
    levelChanged = QtCore.Signal(float)    # raw mic RMS
    notified = QtCore.Signal(str, str)     # (kind, message)


class TrayApp:
    """Build the Qt UI, run the orchestrator on a worker thread, own the lifecycle."""

    def __init__(self, config, engine_factory, log=None):
        self._config = config
        self._engine_factory = engine_factory
        self._log = log or (lambda s: None)
        self._orch = None
        self._orch_thread = None
        self._paused = False

    def run(self):
        """Create QApplication (main thread), start the worker, run the event loop."""
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        # Tray-resident app: it has no persistent top-level window, so closing the
        # transient pill must NOT quit the process.
        app.setQuitOnLastWindowClosed(False)
        self._app = app

        self._bridge = Bridge()
        self._pill = Pill(self._config)
        self._tray = Tray(
            self._config,
            on_toggle_pause=self._toggle_pause,
            on_quit=self._quit,
            config_path=self._config_path(),
            health_path=self._health_path(),
        )

        # Wire worker -> UI. AutoConnection => queued across the thread boundary.
        self._bridge.stateChanged.connect(self._on_state)
        self._bridge.levelChanged.connect(self._pill.submit_level)
        self._bridge.notified.connect(self._on_notify)

        self._orch_thread = threading.Thread(target=self._worker, name="sttwispr-orch", daemon=True)
        self._orch_thread.start()

        rc = app.exec()
        return rc

    # -- config-derived paths (no Win32; config module is cross-platform) ----
    def _config_path(self):
        from ..config import config_path
        return config_path()

    def _health_path(self):
        from ..health import health_path
        return health_path()

    # -- worker thread (all COM / PortAudio / engine live here) --------------
    def _worker(self):
        try:
            engine = self._engine_factory()
        except Exception as e:
            self._log("[ERROR] engine load failed: %r" % e)
            self._bridge.notified.emit("error", "Engine failed to load: %r" % e)
            return
        orch = Orchestrator(
            self._config, engine,
            on_line=self._log,
            on_state=self._bridge.stateChanged.emit,
            on_level=self._bridge.levelChanged.emit,
            on_notify=self._bridge.notified.emit,
        )
        self._orch = orch
        try:
            orch.start()
            orch.run()          # blocks until shutdown() is queued
        finally:
            orch.stop()

    # -- Qt-thread slots -----------------------------------------------------
    @QtCore.Slot(str)
    def _on_state(self, state):
        self._pill.set_mode(model.pill_mode_for_state(state))
        if not self._paused:
            self._tray.set_status(model.tray_status_for_state(state))

    @QtCore.Slot(str, str)
    def _on_notify(self, kind, message):
        if kind == "inject_abort":
            self._pill.flash_error()
            self._tray.notify("Injection aborted", message, warn=True)
        elif kind == "device_lost":
            self._tray.notify("Microphone lost", message, warn=True)
        elif kind == "device_restored":
            self._tray.notify("Microphone restored", message)
        elif kind == "error":
            self._tray.notify("stt-wispr error", message, warn=True)
        # paused/resumed are reflected by the tray icon/menu in _toggle_pause, no toast.

    def _toggle_pause(self):
        self._paused = not self._paused
        orch = self._orch
        if orch is not None:
            if self._paused:
                orch.pause()
            else:
                orch.resume()
        self._tray.set_paused(self._paused)
        if self._paused:
            self._pill.set_mode(model.HIDDEN)
        else:
            # Restore the idle tray icon on resume.
            self._tray.set_status(model.IDLE)

    def _quit(self):
        orch = self._orch
        if orch is not None:
            orch.shutdown()
        if self._orch_thread is not None:
            self._orch_thread.join(timeout=6.0)
        self._pill.set_mode(model.HIDDEN)
        self._tray.hide()
        self._app.quit()
