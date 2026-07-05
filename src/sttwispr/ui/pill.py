"""Wispr-style recording-indicator overlay pill (PLAN D16). Qt only; no Win32 (D17).

A small frameless, always-on-top, translucent widget that shows a live amplitude
waveform while RECORDING and a gentle "thinking" pulse while TRANSCRIBING, then hides.
It targets the reference aesthetic: a horizontal rounded pill, cream body with a dark
rounded border, ~18 short vertical bars, centered, no text, no buttons.

THE CRITICAL CONSTRAINT (Phase 3 brief): the pill must NEVER take focus or receive input.
If it stole activation even once it would change the foreground window and the D10 focus
guard would (correctly) abort every injection -- breaking the product. So it is created
with WindowDoesNotAcceptFocus | WindowTransparentForInput, shown with WA_ShowWithoutActivating
(-> SW_SHOWNOACTIVATE on Windows), made click-through with WA_TransparentForMouseEvents, and
NEVER raise_()/activateWindow()/setFocus() is called. scripts/pill_focus_inject.py proves an
injection still succeeds with the pill visible.

Threading: every public slot is invoked on the Qt (main) thread via queued signals from the
orchestrator's worker/audio threads -- Qt objects are only ever touched on the Qt thread.
Live levels are coalesced (model.LevelCoalescer) and consumed once per animation tick so the
event loop is never flooded, however fast the audio callback fires.

No emoji anywhere in this file (project convention for .py).
"""
from PySide6 import QtCore, QtGui, QtWidgets

from . import model

# Device-independent geometry (Qt scales for high-DPI automatically; we paint in logical
# px so the pill stays crisp and correctly sized under display scaling, gotcha #4).
_PILL_W = 172
_PILL_H = 46
_NBARS = 18
_BAR_W = 3.0
_BAR_GAP = 3.6
_RADIUS = _PILL_H / 2.0
_TICK_MS = 16          # ~60 fps animation
_ERROR_FLASH_MS = 750


class _Theme:
    """Resolved colour set for one look (light or dark)."""

    def __init__(self, body, border, bar, bar_dim, error):
        self.body = body
        self.border = border
        self.bar = bar
        self.bar_dim = bar_dim
        self.error = error


# Light look = the Wispr reference: cream body, dark border + bars.
_LIGHT = _Theme(
    body=QtGui.QColor(0xF3, 0xED, 0xE1, 0xF2),
    border=QtGui.QColor(0x2B, 0x28, 0x22, 0xFF),
    bar=QtGui.QColor(0x2B, 0x28, 0x22, 0xFF),
    bar_dim=QtGui.QColor(0x2B, 0x28, 0x22, 0x66),
    error=QtGui.QColor(0xC0, 0x39, 0x2B, 0xFF),
)
# Dark look: charcoal body, warm-cream border + bars (inverted, same silhouette).
_DARK = _Theme(
    body=QtGui.QColor(0x24, 0x24, 0x28, 0xF2),
    border=QtGui.QColor(0xEC, 0xE6, 0xD8, 0xE6),
    bar=QtGui.QColor(0xF0, 0xEA, 0xDC, 0xFF),
    bar_dim=QtGui.QColor(0xF0, 0xEA, 0xDC, 0x66),
    error=QtGui.QColor(0xE5, 0x6B, 0x5A, 0xFF),
)


class Pill(QtWidgets.QWidget):
    """The overlay pill. Drive it with set_mode() and submit_level()."""

    def __init__(self, config):
        flags = (
            QtCore.Qt.FramelessWindowHint     # no title bar / chrome
            | QtCore.Qt.Tool                  # keep it OUT of the taskbar / alt-tab
            | QtCore.Qt.WindowStaysOnTopHint  # float above the focused app
            | QtCore.Qt.WindowDoesNotAcceptFocus
            | QtCore.Qt.WindowTransparentForInput
        )
        super().__init__(None, flags)
        self._config = config
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        self.resize(_PILL_W, _PILL_H)

        self._mode = model.HIDDEN
        self._coalescer = model.LevelCoalescer()
        self._bars = model.WaveformBars(nbars=_NBARS)
        self._cur = [0.0] * _NBARS      # animated (smoothed) heights actually drawn
        self._phase = 0.0               # transcribing-pulse phase

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    # -- theme ---------------------------------------------------------------
    def _theme(self):
        pref = self._config.ui_theme
        if pref == "light":
            return _LIGHT
        if pref == "dark":
            return _DARK
        # auto: follow the OS colour scheme (Qt 6.5+); default to light on any doubt.
        try:
            scheme = QtWidgets.QApplication.styleHints().colorScheme()
            if scheme == QtCore.Qt.ColorScheme.Dark:
                return _DARK
        except Exception:
            pass
        return _LIGHT

    # -- positioning ---------------------------------------------------------
    def _reposition(self):
        screens = QtWidgets.QApplication.screens()
        if not screens:
            return
        idx = max(0, min(self._config.ui_pill_monitor, len(screens) - 1))
        geo = screens[idx].availableGeometry()
        w, h = self.width(), self.height()
        off = int(self._config.ui_pill_offset)
        pos = self._config.ui_pill_position
        cx = geo.x() + (geo.width() - w) // 2
        if pos == "top-center":
            x, y = cx, geo.y() + off
        elif pos == "bottom-right":
            x, y = geo.x() + geo.width() - w - off, geo.y() + geo.height() - h - off
        elif pos == "bottom-left":
            x, y = geo.x() + off, geo.y() + geo.height() - h - off
        else:  # bottom-center (default)
            x, y = cx, geo.y() + geo.height() - h - off
        self.move(x, y)

    # -- public slots (Qt thread only) --------------------------------------
    @QtCore.Slot(str)
    def set_mode(self, mode):
        """Switch pill mode: HIDDEN / RECORDING / TRANSCRIBING / ERROR."""
        if not self._config.ui_pill_enabled:
            return
        self._mode = mode
        if mode == model.HIDDEN:
            self._timer.stop()
            self._bars.reset()
            self._cur = [0.0] * _NBARS
            self.hide()
            return
        if mode == model.RECORDING:
            self._bars.reset()
            self._cur = [0.0] * _NBARS
        self._show_without_activating()
        if not self._timer.isActive():
            self._timer.start()

    @QtCore.Slot(float)
    def submit_level(self, level):
        """Feed a raw RMS sample from the audio thread; coalesced until the next tick."""
        self._coalescer.submit(level)

    @QtCore.Slot()
    def flash_error(self):
        """Brief error flash (injection aborted), then hide."""
        if not self._config.ui_pill_enabled:
            return
        self.set_mode(model.ERROR)
        QtCore.QTimer.singleShot(_ERROR_FLASH_MS, self._end_error_flash)

    def _end_error_flash(self):
        if self._mode == model.ERROR:
            self.set_mode(model.HIDDEN)

    # -- internals -----------------------------------------------------------
    def _show_without_activating(self):
        # Reposition on every show: the monitor layout or scale may have changed. Use
        # show() only -- NEVER raise_()/activateWindow(), which would steal foreground and
        # trip the D10 focus guard (the product-breaking failure mode).
        self._reposition()
        if not self.isVisible():
            self.show()

    def _on_tick(self):
        if self._mode == model.RECORDING:
            level = self._coalescer.take()
            self._bars.push(model.normalize_rms(level))
            targets = self._bars.targets
        elif self._mode == model.TRANSCRIBING:
            self._phase += 0.18
            targets = model.pulse_heights(_NBARS, self._phase)
        elif self._mode == model.ERROR:
            targets = [0.55] * _NBARS
        else:
            self._timer.stop()
            return
        # Asymmetric smoothing: fast attack, slow release -> a lively rise with a soft
        # decay tail (the reference's settling waveform), not a jittery flicker.
        for i in range(_NBARS):
            t = targets[i]
            c = self._cur[i]
            k = 0.5 if t > c else 0.18
            self._cur[i] = c + (t - c) * k
        self.update()

    def paintEvent(self, _event):
        th = self._theme()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        rect = QtCore.QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        # Body + rounded border.
        p.setBrush(QtGui.QBrush(th.body))
        border = th.error if self._mode == model.ERROR else th.border
        pen = QtGui.QPen(border)
        pen.setWidthF(1.4)
        p.setPen(pen)
        p.drawRoundedRect(rect, _RADIUS, _RADIUS)

        # Centered vertical bars.
        bar_color = th.error if self._mode == model.ERROR else th.bar
        total_w = _NBARS * _BAR_W + (_NBARS - 1) * _BAR_GAP
        x0 = (self.width() - total_w) / 2.0
        cy = self.height() / 2.0
        max_h = self.height() - 16.0
        min_h = 3.0
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QBrush(bar_color))
        for i in range(_NBARS):
            h = min_h + self._cur[i] * (max_h - min_h)
            x = x0 + i * (_BAR_W + _BAR_GAP)
            p.drawRoundedRect(QtCore.QRectF(x, cy - h / 2.0, _BAR_W, h), _BAR_W / 2.0, _BAR_W / 2.0)
        p.end()
