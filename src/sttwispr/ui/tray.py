"""System-tray icon, menu, and notifications (PLAN D14/D16). Qt only; no Win32 (D17).

A QSystemTrayIcon with a state-coloured, programmatically drawn icon (no binary assets)
and a small menu: Pause/Resume listening, Open config, Open health log, Quit. Device
lost/restored and injection-abort notifications go through QSystemTrayIcon.showMessage --
cross-platform, no winrt/winreg dependency, which is why Qt was chosen (D16). Opening the
config / health files uses QDesktopServices (portable), NOT os.startfile, so this module
ports to macOS unchanged.

Callbacks (toggle-pause / quit) are injected by the controller so this file stays free of
any app-core or platform knowledge. Every method here runs on the Qt (main) thread.

No emoji anywhere in this file (project convention for .py).
"""
from PySide6 import QtCore, QtGui, QtWidgets

from . import model

# Status bucket -> icon dot colour + human tooltip suffix.
_STATUS = {
    model.IDLE:   (QtGui.QColor(0x4C, 0xAF, 0x50), "idle"),
    model.REC:    (QtGui.QColor(0xE5, 0x3E, 0x3E), "recording"),
    model.BUSY:   (QtGui.QColor(0xF2, 0xA0, 0x1D), "transcribing"),
    model.LOST:   (QtGui.QColor(0x9E, 0x9E, 0x9E), "microphone lost"),
    model.PAUSED: (QtGui.QColor(0x42, 0x8B, 0xF5), "paused"),
}


def _make_icon(color):
    """Draw a simple filled-circle tray icon in `color` (device-independent, hi-DPI safe)."""
    px = QtGui.QPixmap(64, 64)
    px.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(px)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QBrush(color))
    p.drawEllipse(8, 8, 48, 48)
    p.end()
    return QtGui.QIcon(px)


class Tray:
    """Own the QSystemTrayIcon, its menu, and its notifications."""

    def __init__(self, config, *, on_toggle_pause, on_quit, config_path, health_path):
        self._config = config
        self._on_toggle_pause = on_toggle_pause
        self._icons = {status: _make_icon(color) for status, (color, _t) in _STATUS.items()}

        self._tray = QtWidgets.QSystemTrayIcon()
        self._tray.setIcon(self._icons[model.IDLE])
        self._tray.setToolTip("stt-wispr -- starting")

        menu = QtWidgets.QMenu()
        self._pause_action = menu.addAction("Pause listening")
        self._pause_action.triggered.connect(lambda: self._on_toggle_pause())
        menu.addSeparator()
        act_cfg = menu.addAction("Open config")
        act_cfg.triggered.connect(lambda: self._open(config_path))
        act_log = menu.addAction("Open health log")
        act_log.triggered.connect(lambda: self._open(health_path))
        menu.addSeparator()
        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(lambda: on_quit())
        self._menu = menu
        self._tray.setContextMenu(menu)
        self._tray.show()

    @staticmethod
    def _open(path):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    # -- slots (Qt thread) ---------------------------------------------------
    @QtCore.Slot(str)
    def set_status(self, status):
        color_tip = _STATUS.get(status)
        if color_tip is None:
            return
        self._tray.setIcon(self._icons[status])
        self._tray.setToolTip("stt-wispr -- %s" % color_tip[1])

    def set_paused(self, paused):
        self._pause_action.setText("Resume listening" if paused else "Pause listening")
        if paused:
            self._tray.setIcon(self._icons[model.PAUSED])
            self._tray.setToolTip("stt-wispr -- paused")

    def notify(self, title, message, warn=False):
        icon = (QtWidgets.QSystemTrayIcon.MessageIcon.Warning if warn
                else QtWidgets.QSystemTrayIcon.MessageIcon.Information)
        self._tray.showMessage(title, message, icon, 4000)

    def hide(self):
        self._tray.hide()
