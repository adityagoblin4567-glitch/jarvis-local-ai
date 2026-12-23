"""Phase 3 (#9): Multi-app workspace orchestration & macro runner.

Executes named macros from `config/macros.json`:
- Switches Windows per-app volume presets (via jarvis_audio)
- Opens apps / VS Code / folders / URLs / PDFs
- Optionally snaps windows (left/right/max) via pywinauto/Win32
- Optionally toggles OBS recording (via jarvis_recorder)
- Sends optional phone notification when finished (via jarvis_notify)
"""
from __future__ import annotations

import os
import platform
import subprocess
import webbrowser
from typing import Dict, List

from jarvis_config import load_json_config

IS_WINDOWS = platform.system() == "Windows"

DEFAULT_MACROS: Dict[str, dict] = {
    "study_mode": {
        "label": "Study Mode",
        "description": "Low volume preset, open VS Code + HUD PDFs + browser notes.",
        "audio_preset": "study",
        "apps": ["code"],
        "urls": ["http://127.0.0.1:8095/hud"],
        "kill_apps": [],
        "obs_action": None,
        "notify": False,
    },
    "gaming_mode": {
        "label": "Gaming Mode (Valorant)",
        "description": "Gaming volume preset (Master 45 / Valorant 23 / YouTube 88) + optional OBS recording.",
        "audio_preset": "gaming",
        "apps": [],
        "urls": [],
        "kill_apps": [],
        "obs_action": "start_replay_buffer",
        "notify": False,
    },
    "coding_mode": {
        "label": "Coding Mode",
        "description": "Study audio, open VS Code + terminal in Jarvis folder.",
        "audio_preset": "study",
        "apps": ["code", "wt"],
        "urls": ["https://github.com/"],
        "kill_apps": [],
        "obs_action": None,
        "notify": False,
    },
    "creator_mode": {
        "label": "Creator / YouTube Mode",
        "description": "Balanced audio, open YouTube Studio + OBS Studio + Jarvis clips folder.",
        "audio_preset": "movie",
        "apps": ["obs64"],
        "urls": ["https://studio.youtube.com/"],
        "kill_apps": [],
        "obs_action": None,
        "notify": False,
    },
    "chill_mode": {
        "label": "Chill / Movie Mode",
        "description": "Movie audio preset (Master 80 / Browser 95).",
        "audio_preset": "movie",
        "apps": [],
        "urls": [],
        "kill_apps": [],
        "obs_action": "stop_record",
        "notify": False,
    },
}

# Safe allow-list aliases so macros stay readable & don't invoke arbitrary shell text
APP_MAP = {
    "code": ["code"],
    "wt": ["wt.exe"],
    "explorer": ["explorer.exe"],
    "notepad": ["notepad.exe"],
    "calc": ["calc.exe"],
    "obs64": ["obs64.exe"],
    "brave": ["brave.exe"],
    "chrome": ["chrome.exe"],
    "edge": ["msedge.exe"],
}


def load_macros() -> Dict[str, dict]:
    data = load_json_config("macros.json", None)
    if isinstance(data, dict) and data:
        return data
    return DEFAULT_MACROS


def _launch_app(token: str) -> dict:
    key = token.strip().lower()
    if not IS_WINDOWS:
        return {"app": token, "ok": False, "note": "App launch runs on Windows."}
    try:
        if key in APP_MAP:
            subprocess.Popen(APP_MAP[key], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
            return {"app": token, "ok": True}
        if os.path.exists(token):
            os.startfile(token)  # type: ignore[attr-defined]
            return {"app": token, "ok": True}
        return {"app": token, "ok": False, "error": "App not in allow-list or path does not exist."}
    except Exception as e:
        return {"app": token, "ok": False, "error": str(e)}


def _close_app(proc_name: str) -> dict:
    try:
        import psutil
        killed = 0
        target = proc_name.strip().lower()
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() == target:
                p.terminate()
                killed += 1
        return {"app": proc_name, "ok": True, "closed": killed}
    except Exception as e:
        return {"app": proc_name, "ok": False, "error": str(e)}


def snap_window(title_contains: str, side: str = "left") -> dict:
    """Snap a window matching title_contains to left, right, or max on Windows."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "Window snapping requires Windows."}
    try:
        import ctypes
        import win32con
        import win32gui

        user32 = ctypes.windll.user32
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1) - 48  # leave taskbar margin

        matched_hwnd = None

        def _cb(hwnd, _):
            nonlocal matched_hwnd
            if matched_hwnd or not win32gui.IsWindowVisible(hwnd):
                return
            t = win32gui.GetWindowText(hwnd) or ""
            if title_contains.lower() in t.lower():
                matched_hwnd = hwnd

        win32gui.EnumWindows(_cb, None)
        if not matched_hwnd:
            return {"ok": False, "error": f"No visible window matching '{title_contains}'."}

        s = side.lower()
        if s == "max":
            win32gui.ShowWindow(matched_hwnd, win32con.SW_MAXIMIZE)
        elif s == "right":
            win32gui.ShowWindow(matched_hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(matched_hwnd, sw // 2, 0, sw // 2, sh, True)
        else:
            win32gui.ShowWindow(matched_hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(matched_hwnd, 0, 0, sw // 2, sh, True)
        win32gui.SetForegroundWindow(matched_hwnd)
        return {"ok": True, "hwnd": matched_hwnd, "side": s}
    except ImportError:
        return {"ok": False, "error": "Missing pywin32. Run: pip install pywin32"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def run_macro(macro_name: str, dry_run: bool = False) -> dict:
    macros = load_macros()
    key = macro_name.strip().lower().replace(" ", "_")
    if key not in macros:
        return {"ok": False, "error": f"Unknown macro '{macro_name}'. Available: {list(macros.keys())}"}

    cfg = macros[key]
    if dry_run:
        return {"ok": True, "dry_run": True, "macro": key, "plan": cfg}

    report: Dict[str, object] = {"ok": True, "macro": key, "label": cfg.get("label", key), "steps": {}}

    preset = cfg.get("audio_preset")
    if preset:
        import jarvis_audio
        report["steps"]["audio"] = jarvis_audio.apply_preset(preset)  # type: ignore[index]

    if cfg.get("kill_apps"):
        report["steps"]["closed"] = [_close_app(n) for n in cfg["kill_apps"]]  # type: ignore[index]

    if cfg.get("apps"):
        report["steps"]["apps"] = [_launch_app(a) for a in cfg["apps"]]  # type: ignore[index]

    if cfg.get("urls"):
        opened = []
        for u in cfg["urls"]:
            try:
                webbrowser.open(u)
                opened.append({"url": u, "ok": True})
            except Exception as e:
                opened.append({"url": u, "ok": False, "error": str(e)})
        report["steps"]["urls"] = opened  # type: ignore[index]

    if cfg.get("snap"):
        snapped = []
        for s in cfg["snap"]:
            snapped.append(snap_window(s.get("title", ""), s.get("side", "left")))
        report["steps"]["snap"] = snapped  # type: ignore[index]

    obs_act = cfg.get("obs_action")
    if obs_act:
        import jarvis_recorder
        if obs_act == "start_record":
            report["steps"]["obs"] = jarvis_recorder.start_recording()  # type: ignore[index]
        elif obs_act == "stop_record":
            report["steps"]["obs"] = jarvis_recorder.stop_recording()  # type: ignore[index]
        elif obs_act == "start_replay_buffer":
            report["steps"]["obs"] = jarvis_recorder.start_replay_buffer()  # type: ignore[index]

    if cfg.get("notify"):
        import jarvis_notify
        report["steps"]["notify"] = jarvis_notify.send_alert(  # type: ignore[index]
            f"Macro: {cfg.get('label', key)}", "Workspace macro completed."
        )

    return report
