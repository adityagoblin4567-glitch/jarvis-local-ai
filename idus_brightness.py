"""Phase 1 (#1): Laptop screen brightness helper via Windows WMI.

Safe to import anywhere; gracefully handles desktop monitors without WMI brightness.
"""
from __future__ import annotations

import platform
import subprocess
from typing import Optional

IS_WINDOWS = platform.system() == "Windows"
_SAVED_BRIGHTNESS: Optional[int] = None


def get_brightness() -> Optional[int]:
    if not IS_WINDOWS:
        return None
    try:
        cmd = [
            "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
            "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | "
            "Select-Object -First 1 -ExpandProperty CurrentBrightness)"
        ]
        out = subprocess.check_output(cmd, timeout=3, stderr=subprocess.DEVNULL).decode("utf-8", "ignore").strip()
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def set_brightness(level: int, save_previous: bool = False) -> dict:
    """Set laptop backlight (0-100). Optionally remember previous level for restore."""
    global _SAVED_BRIGHTNESS
    lvl = max(5, min(100, int(round(level))))
    if not IS_WINDOWS:
        return {"ok": False, "error": "WMI brightness requires Windows."}

    if save_previous and _SAVED_BRIGHTNESS is None:
        _SAVED_BRIGHTNESS = get_brightness()

    try:
        ps = (
            f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
            f"Select-Object -First 1; "
            f"if ($m) {{ Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={lvl}}} | Out-Null; 'OK' }} "
            f"else {{ 'NONE' }}"
        )
        out = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            timeout=4, stderr=subprocess.DEVNULL
        ).decode("utf-8", "ignore").strip()
        if "OK" in out:
            return {"ok": True, "brightness": lvl, "saved_previous": _SAVED_BRIGHTNESS}
        return {"ok": False, "error": "No WMI-controllable internal display found (HUD ring-light glow still works)."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def restore_brightness() -> dict:
    global _SAVED_BRIGHTNESS
    if _SAVED_BRIGHTNESS is None:
        return {"ok": True, "restored": False, "note": "No saved brightness level."}
    target = _SAVED_BRIGHTNESS
    _SAVED_BRIGHTNESS = None
    res = set_brightness(target, save_previous=False)
    res["restored"] = True
    return res
