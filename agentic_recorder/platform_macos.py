"""macOS capture layer: NOT IMPLEMENTED.

This file marks where the macOS port goes. Nothing here has been written or
tested, because it needs a Mac, a Developer ID certificate and notarisation.

What each function in host.get_platform() must do on macOS, and the API for it:

  sensor_main         listen-only CGEventTap for keys and mouse (needs the Input
                      Monitoring permission); re-enable the tap on
                      kCGEventTapDisabledByTimeout; NSWorkspace notifications for
                      the frontmost application; send the same tuples as
                      platform_windows/sensor.py
  grab                ScreenCaptureKit (needs the Screen Recording permission)
  element_inspector   AXUIElement focused element and element at a point (needs
                      the Accessibility permission; must degrade gracefully if
                      it is refused)
  idle_seconds        CGEventSourceSecondsSinceLastEventType
  desktop_locked      CGSessionCopyCurrentDictionary -> CGSSessionScreenIsLocked
  autostart_*         SMAppService.mainApp
  device_profile      device_type from the model identifier (MacBook* = laptop)

Key codes also differ: keys.py holds Windows virtual-key codes, so the sensor
must translate macOS key codes to the same names.

A working MIT-licensed reference for most of these calls is the darwin modules
of https://github.com/OpenAdaptAI/openadapt-capture .
"""

from __future__ import annotations


def get():
    raise NotImplementedError(
        "The macOS capture layer has not been written yet. See agentic_recorder/platform_macos.py."
    )
