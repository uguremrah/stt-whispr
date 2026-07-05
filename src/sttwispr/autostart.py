"""Windows autostart via the HKCU Run key (PLAN D14). Platform module; NOT imported by ui/.

Writes / removes a single HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run value that
launches the venv's pythonw.exe with `-m sttwispr tray`, using ABSOLUTE paths. HKCU Run is
non-elevated and shows no UAC prompt (D14); pythonw.exe launches Qt with no console window.

winreg is a Windows-only stdlib module, isolated to this platform module exactly like
hotkey/inject/devices -- the ui/ + app_core portability boundary (D17) is untouched: a macOS
port swaps this file for a LaunchAgent writer.

No emoji anywhere in this file (project convention for .py).
"""
import os
import sys

import winreg

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "stt-wispr"


def pythonw_path():
    """Absolute path to the venv's pythonw.exe (console-less), next to this python.exe."""
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    return os.path.join(exe_dir, "pythonw.exe")


def launch_command():
    """The exact Run-value command string: pythonw.exe -m sttwispr tray (absolute)."""
    return '"%s" -m sttwispr tray' % pythonw_path()


def status():
    """Return the current Run value string, or None if the value is absent."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as k:
            value, _type = winreg.QueryValueEx(k, VALUE_NAME)
            return value
    except FileNotFoundError:
        return None
    except OSError:
        return None


def install():
    """Create/overwrite the Run value so tray mode starts at logon. Returns the command."""
    cmd = launch_command()
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, cmd)
    return cmd


def uninstall():
    """Remove the Run value. Returns True if a value was deleted, False if none existed."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
