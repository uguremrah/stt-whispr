"""Enforce the PLAN D17 portability boundary as an automated check.

D17: ui/ and app_core must NEVER import Win32 / ctypes / winreg directly; platform code
stays isolated in hotkey.py / inject.py / devices.py / recorder glue behind their current
interfaces. A macOS port then swaps only those modules and reuses ui/ + app_core unchanged.
This test greps the actual source so the boundary can't silently rot.
"""
import ast
import os

import sttwispr

_PKG_DIR = os.path.dirname(os.path.abspath(sttwispr.__file__))

# Modules that must remain platform-neutral (no direct Win32/ctypes/winreg import).
_GUARDED_FILES = [
    os.path.join(_PKG_DIR, "app_core.py"),
    os.path.join(_PKG_DIR, "ui", "__init__.py"),
    os.path.join(_PKG_DIR, "ui", "model.py"),
    os.path.join(_PKG_DIR, "ui", "pill.py"),
    os.path.join(_PKG_DIR, "ui", "tray.py"),
    os.path.join(_PKG_DIR, "ui", "app.py"),
]

_FORBIDDEN = {"ctypes", "winreg", "win32api", "win32gui", "win32con", "pywin32", "_winapi"}


def _imported_names(path):
    with open(path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


def test_ui_and_app_core_never_import_win32():
    offenders = {}
    for path in _GUARDED_FILES:
        if not os.path.exists(path):
            continue
        bad = _imported_names(path) & _FORBIDDEN
        if bad:
            offenders[os.path.relpath(path, _PKG_DIR)] = sorted(bad)
    assert not offenders, "D17 violated -- Win32/ctypes imported in: %r" % offenders


def test_ui_model_is_qt_free():
    # The pure model must import without pulling PySide6 (headless-safe, fast).
    names = _imported_names(os.path.join(_PKG_DIR, "ui", "model.py"))
    assert "PySide6" not in names and "shiboken6" not in names
