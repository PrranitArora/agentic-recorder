"""Device profile and autostart on Windows."""

from __future__ import annotations

import ctypes
import platform
import subprocess
import sys
import winreg

from ..launch import self_command
from . import winapi as w

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "AgenticRecorder"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AgenticRecorder"


def device_profile() -> dict:
    """Facts about this device that go on every event or into device.json."""
    power = w.SYSTEM_POWER_STATUS()
    w.kernel32.GetSystemPowerStatus(ctypes.byref(power))
    has_battery = power.BatteryFlag not in (128, 255)  # 128 = no battery, 255 = unknown
    locale = ctypes.create_unicode_buffer(85)
    w.kernel32.GetUserDefaultLocaleName(locale, 85)
    layout = w.user32.GetKeyboardLayout(0) or 0
    version = sys.getwindowsversion()
    return {
        "device_type": "laptop" if has_battery else "desktop",
        "os": "windows",
        "os_version": f"{version.major}.{version.minor}.{version.build}",
        "machine": platform.machine(),
        "locale": locale.value,
        "keyboard_layout": f"{layout & 0xFFFF:04x}",
        "displays": w.all_monitors(),
    }


def pythonw_path() -> str:
    """The windowless interpreter next to the current one, so no console appears."""
    exe = sys.executable
    candidate = exe[:-len("python.exe")] + "pythonw.exe" if exe.lower().endswith("python.exe") else exe
    import os

    return candidate if os.path.exists(candidate) else exe


def create_desktop_shortcut(icon_dir) -> str:
    """Put an "Agentic Recorder" shortcut on the desktop. Opening it starts the recorder
    if it is not running and shows the dashboard. Returns the shortcut's path."""
    import os

    import comtypes.client

    from ..tray import _icon

    icon_path = os.path.join(str(icon_dir), "recorder.ico")
    _icon("recording", False).save(icon_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    desktop = shell.SpecialFolders("Desktop")       # follows a redirected (for example OneDrive) desktop
    path = os.path.join(desktop, "Agentic Recorder.lnk")
    link = shell.CreateShortcut(path)
    command = self_command("open")
    link.TargetPath = command[0]
    link.Arguments = subprocess.list2cmdline(command[1:])
    link.WorkingDirectory = os.path.expanduser("~")
    link.Description = "Start Agentic Recorder if needed and open its dashboard"
    link.IconLocation = icon_path + ",0"
    link.Save()
    return path


def remove_install_traces() -> bool:
    """Delete the desktop shortcut and the entry in Windows' list of installed apps."""
    import os

    import comtypes.client

    removed = False
    try:
        desktop = comtypes.client.CreateObject("WScript.Shell", dynamic=True).SpecialFolders("Desktop")
        path = os.path.join(desktop, "Agentic Recorder.lnk")
        if os.path.exists(path):
            os.remove(path)
            removed = True
    except Exception:
        pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    return removed


def register_installed_app(install_dir: str, version: str) -> None:
    """List the app under Settings > Apps > Installed apps, with a working Uninstall button."""
    import os

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
        for name, value in (
            ("DisplayName", "Agentic Recorder"), ("DisplayVersion", version), ("Publisher", "Agentic Data"),
            ("InstallLocation", install_dir),
            ("DisplayIcon", os.path.join(install_dir, "AgenticRecorder.exe")),
            ("UninstallString", f'"{os.path.join(install_dir, "agentic-recorder.exe")}" uninstall --remove-files'),
        ):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def autostart_command() -> str:
    return subprocess.list2cmdline(self_command("run"))


def autostart_enabled() -> str | None:
    """The registered start-at-login command, or None."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, RUN_VALUE)[0]
    except OSError:
        return None


def autostart_enable() -> str:
    command = autostart_command()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
    return command


def autostart_disable() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE)
        return True
    except OSError:
        return False
