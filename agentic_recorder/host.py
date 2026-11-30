"""Selects the capture implementation for the operating system.

Everything the recorder needs from the OS goes through the object returned by
get_platform(), so a new platform means one new module and no changes elsewhere.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace


def get_platform() -> SimpleNamespace:
    if sys.platform == "win32":
        from .platform_windows import screen, sensor, system, winapi

        def element_inspector():
            from .platform_windows.elements import ElementInspector

            return ElementInspector()

        return SimpleNamespace(
            name="windows",
            set_dpi_aware=winapi.set_dpi_aware,
            device_profile=system.device_profile,
            sensor_main=sensor.run,
            monitor_for_window=winapi.monitor_for_window,
            monitor_for_point=winapi.monitor_for_point,
            window_at_point=winapi.window_at_point,
            key_text=winapi.key_text,
            virtual_screen=winapi.virtual_screen,
            grab=screen.grab,
            blocked_mask=screen.blocked_mask,
            video_outputs=screen.video_outputs,
            element_inspector=element_inspector,
            idle_seconds=winapi.idle_seconds,
            desktop_locked=winapi.desktop_locked,
            autostart_enable=system.autostart_enable,
            autostart_disable=system.autostart_disable,
            autostart_enabled=system.autostart_enabled,
            background_python=system.pythonw_path,
            create_desktop_shortcut=system.create_desktop_shortcut,
            remove_install_traces=system.remove_install_traces,
            register_installed_app=system.register_installed_app,
        )
    if sys.platform == "darwin":
        from . import platform_macos

        return platform_macos.get()
    raise NotImplementedError(f"No capture implementation for {sys.platform}")
