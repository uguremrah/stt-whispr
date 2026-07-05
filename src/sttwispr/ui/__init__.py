"""UI layer (PLAN D16/D17): recording-indicator pill, tray icon, notifications.

Every module here is written against PySide6/Qt ONLY. Per PLAN D17 (the portability
boundary), nothing in this package may import Win32 / ctypes / winreg: a macOS port
swaps only the platform modules (hotkey, inject, devices, recorder glue) and reuses
this UI unchanged. `ui.model` is deliberately Qt-free so its pure logic (state->UI
mapping, level coalescing, waveform bars) is unit-testable without a QApplication.

Importing this package does NOT import Qt: only ui.pill / ui.tray / ui.app do, so
`import sttwispr.ui.model` stays cheap and headless-safe.

No emoji anywhere in this file (project convention for .py).
"""
