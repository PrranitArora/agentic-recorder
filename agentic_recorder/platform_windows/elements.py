"""Interface element lookup through UI Automation.

All calls happen on one worker thread that owns no windows, as Microsoft
advises, and every lookup is bounded by a timeout so a hung application cannot
stall the recorder.
"""

from __future__ import annotations

import sys

# comtypes reads this at import time; 0 = multithreaded apartment.
if not hasattr(sys, "coinit_flags"):
    sys.coinit_flags = 0

CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit",
    50005: "Hyperlink", 50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu",
    50010: "MenuBar", 50011: "MenuItem", 50012: "ProgressBar", 50013: "RadioButton",
    50014: "ScrollBar", 50015: "Slider", 50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
    50039: "SemanticZoom", 50040: "AppBar",
}

NAME_LIMIT = 160
ANCESTOR_DEPTH = 4


class ElementInspector:
    """Create and use on a single thread."""

    def __init__(self, timeout_ms: int = 400) -> None:
        import comtypes
        import comtypes.client

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia

        self._uia = uia
        try:
            self._auto = comtypes.client.CreateObject(uia.CUIAutomation8, interface=uia.IUIAutomation2)
            self._auto.ConnectionTimeout = timeout_ms
            self._auto.TransactionTimeout = timeout_ms
        except Exception:
            self._auto = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        self._walker = self._auto.ControlViewWalker

    def at_point(self, x: int, y: int) -> dict | None:
        point = self._uia.tagPOINT(x, y)
        return self._describe(self._auto.ElementFromPoint(point))

    def focused(self) -> dict | None:
        return self._describe(self._auto.GetFocusedElement())

    def browser_address(self, hwnd: int) -> str | None:
        """Text of a browser window's address bar: the first edit box in its interface."""
        root = self._auto.ElementFromHandle(hwnd)
        if not root:
            return None
        is_edit = self._auto.CreatePropertyCondition(30003, 50004)   # ControlType == Edit
        box = root.FindFirst(4, is_edit)                              # TreeScope_Descendants
        if not box:
            return None
        value = box.GetCurrentPropertyValue(30045)                    # Value.Value
        return str(value) if value else None

    def _describe(self, element) -> dict | None:
        if not element:
            return None
        rect = element.CurrentBoundingRectangle
        info = {
            "role": CONTROL_TYPES.get(element.CurrentControlType, str(element.CurrentControlType)),
            "name": (element.CurrentName or "")[:NAME_LIMIT],
            "bounds": [rect.left, rect.top, rect.right, rect.bottom],
            "automation_id": (element.CurrentAutomationId or "")[:80],
            "class": (element.CurrentClassName or "")[:80],
            "is_password": bool(element.CurrentIsPassword),
            "enabled": bool(element.CurrentIsEnabled),
            "pid": int(element.CurrentProcessId),
        }
        ancestors = []
        current = element
        try:
            for _ in range(ANCESTOR_DEPTH):
                current = self._walker.GetParentElement(current)
                if not current:
                    break
                ancestors.append({
                    "role": CONTROL_TYPES.get(current.CurrentControlType, str(current.CurrentControlType)),
                    "name": (current.CurrentName or "")[:60],
                })
        except Exception:
            pass
        info["ancestors"] = ancestors
        if info["is_password"]:
            info["name"] = ""
        return info
