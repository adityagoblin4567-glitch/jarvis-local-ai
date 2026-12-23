"""Phase 1 (#2-#5): Per-app Windows audio volume control & presets via pycaw.

Supports both pycaw 2025/2026 (`device.EndpointVolume` / `volume_percent`)
and legacy pycaw (`device.Activate(IAudioEndpointVolume._iid_, ...)`).
Includes optional background watcher that auto-applies `gaming` preset
when Valorant launches and restores the previous preset on exit.
"""
from __future__ import annotations

import platform
import threading
import time
from typing import Dict, List, Optional

from jarvis_config import CONFIG_DIR, get_bool, load_json_config

IS_WINDOWS = platform.system() == "Windows"

DEFAULT_PRESETS: Dict[str, dict] = {
    "gaming": {
        "label": "Gaming",
        "master": 45,
        "apps": {
            "VALORANT-Win64-Shipping.exe": 23,
            "brave.exe": 88,
            "chrome.exe": 88,
            "msedge.exe": 88,
            "Discord.exe": 70,
        },
    },
    "study": {
        "label": "Study",
        "master": 35,
        "apps": {
            "brave.exe": 50,
            "chrome.exe": 50,
            "msedge.exe": 50,
            "Code.exe": 15,
            "VALORANT-Win64-Shipping.exe": 0,
        },
    },
    "movie": {
        "label": "Movie",
        "master": 80,
        "apps": {
            "brave.exe": 95,
            "chrome.exe": 95,
            "vlc.exe": 100,
        },
    },
    "quiet": {
        "label": "Quiet / Night",
        "master": 18,
        "apps": {
            "brave.exe": 40,
            "chrome.exe": 40,
            "msedge.exe": 40,
        },
    },
}

_STATE = {
    "active_preset": None,
    "previous_preset": None,
    "last_applied_ts": 0.0,
    "auto_game_mode": False,
}
_LOCK = threading.Lock()
_WATCH_STOP = threading.Event()
_WATCH_THREAD: Optional[threading.Thread] = None


def load_presets() -> Dict[str, dict]:
    data = load_json_config("volume_presets.json", None)
    if isinstance(data, dict) and data:
        return data
    return DEFAULT_PRESETS


def _clamp_pct(val: float) -> int:
    return max(0, min(100, int(round(float(val)))))


def _get_pycaw():
    if not IS_WINDOWS:
        raise RuntimeError("Windows Core Audio (pycaw) requires Windows.")
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, ISimpleAudioVolume
    return CLSCTX_ALL, AudioUtilities, IAudioEndpointVolume, ISimpleAudioVolume


def _ensure_com_init():
    if IS_WINDOWS:
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass


def _get_endpoint_volume(AudioUtilities, IAudioEndpointVolume, CLSCTX_ALL):
    speakers = AudioUtilities.GetSpeakers()
    if hasattr(speakers, "EndpointVolume"):
        return speakers, speakers.EndpointVolume
    from ctypes import POINTER, cast
    iface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return speakers, cast(iface, POINTER(IAudioEndpointVolume))


def get_audio_state() -> dict:
    """Return master volume, active sessions, and configured presets."""
    presets = load_presets()
    out = {
        "ok": True,
        "platform_supported": IS_WINDOWS,
        "active_preset": _STATE["active_preset"],
        "auto_game_mode": _STATE["auto_game_mode"],
        "presets": presets,
        "master": None,
        "muted": None,
        "sessions": [],
    }
    if not IS_WINDOWS:
        out["note"] = "Audio control runs on Windows (pycaw)."
        return out

    try:
        _ensure_com_init()
        CLSCTX_ALL, AudioUtilities, IAudioEndpointVolume, ISimpleAudioVolume = _get_pycaw()
        speakers, ep = _get_endpoint_volume(AudioUtilities, IAudioEndpointVolume, CLSCTX_ALL)
        if hasattr(speakers, "volume_percent"):
            out["master"] = int(round(speakers.volume_percent))
        else:
            out["master"] = int(round(ep.GetMasterVolumeLevelScalar() * 100))
        out["muted"] = bool(ep.GetMute())

        sessions: List[dict] = []
        for s in AudioUtilities.GetAllSessions():
            try:
                proc_name = s.Process.name() if s.Process else "System Sounds"
                vol_iface = s.SimpleAudioVolume if hasattr(s, "SimpleAudioVolume") else s._ctl.QueryInterface(ISimpleAudioVolume)
                sessions.append({
                    "app": proc_name,
                    "pid": s.Process.pid if s.Process else 0,
                    "volume": int(round(vol_iface.GetMasterVolume() * 100)),
                    "muted": bool(vol_iface.GetMute()),
                })
            except Exception:
                continue
        out["sessions"] = sorted(sessions, key=lambda x: x["app"].lower())
    except ImportError:
        out["ok"] = False
        out["error"] = "Missing pycaw. Run: pip install pycaw comtypes"
    except Exception as e:
        out["ok"] = False
        out["error"] = str(e)
    return out


def set_master_volume(percent: float, mute: Optional[bool] = None) -> dict:
    pct = _clamp_pct(percent)
    if not IS_WINDOWS:
        return {"ok": False, "error": "Not on Windows."}
    try:
        _ensure_com_init()
        CLSCTX_ALL, AudioUtilities, IAudioEndpointVolume, _ = _get_pycaw()
        speakers, ep = _get_endpoint_volume(AudioUtilities, IAudioEndpointVolume, CLSCTX_ALL)
        ep.SetMasterVolumeLevelScalar(pct / 100.0, None)
        if mute is not None:
            ep.SetMute(int(bool(mute)), None)
        return {"ok": True, "master": pct, "muted": mute}
    except ImportError:
        return {"ok": False, "error": "Missing pycaw. Run: pip install pycaw comtypes"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_app_volume(app_match: str, percent: float, mute: Optional[bool] = None) -> dict:
    """Match running audio session by case-insensitive substring (e.g. 'valorant', 'brave')."""
    pct = _clamp_pct(percent)
    needle = app_match.strip().lower()
    if len(needle) < 2:
        return {"ok": False, "error": "App name must be at least 2 characters."}
    if not IS_WINDOWS:
        return {"ok": False, "error": "Not on Windows."}

    try:
        _ensure_com_init()
        _, AudioUtilities, _, ISimpleAudioVolume = _get_pycaw()
        changed = []
        for s in AudioUtilities.GetAllSessions():
            try:
                proc_name = s.Process.name() if s.Process else "System Sounds"
                if needle in proc_name.lower():
                    vol_iface = s.SimpleAudioVolume if hasattr(s, "SimpleAudioVolume") else s._ctl.QueryInterface(ISimpleAudioVolume)
                    vol_iface.SetMasterVolume(pct / 100.0, None)
                    if mute is not None:
                        vol_iface.SetMute(int(bool(mute)), None)
                    changed.append(proc_name)
            except Exception:
                continue
        if not changed:
            return {"ok": False, "matched": [], "volume": pct, "count": 0, "error": f"No active audio session matching '{app_match}'."}
        return {"ok": True, "matched": changed, "volume": pct, "count": len(changed)}
    except ImportError:
        return {"ok": False, "error": "Missing pycaw. Run: pip install pycaw comtypes"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_master_mute(muted: bool) -> dict:
    """Mute or unmute master audio without overwriting the user's volume level."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "Not on Windows."}
    try:
        _ensure_com_init()
        CLSCTX_ALL, AudioUtilities, IAudioEndpointVolume, _ = _get_pycaw()
        _, ep = _get_endpoint_volume(AudioUtilities, IAudioEndpointVolume, CLSCTX_ALL)
        ep.SetMute(int(bool(muted)), None)
        return {"ok": True, "muted": bool(muted)}
    except ImportError:
        return {"ok": False, "error": "Missing pycaw. Run: pip install pycaw comtypes"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def apply_preset(preset_name: str) -> dict:
    presets = load_presets()
    key = preset_name.strip().lower()
    if key not in presets:
        return {"ok": False, "error": f"Unknown preset '{preset_name}'. Available: {list(presets.keys())}"}

    cfg = presets[key]
    results = {"preset": key, "label": cfg.get("label", key), "master": None, "apps": {}}

    if "master" in cfg:
        results["master"] = set_master_volume(cfg["master"])

    for app_name, level in (cfg.get("apps") or {}).items():
        results["apps"][app_name] = set_app_volume(app_name, level)

    with _LOCK:
        if _STATE["active_preset"] != key:
            _STATE["previous_preset"] = _STATE["active_preset"]
        _STATE["active_preset"] = key
        _STATE["last_applied_ts"] = time.time()

    return {"ok": True, **results}


def _valorant_running() -> bool:
    from jarvis_utils import is_game_running
    return is_game_running()


def _auto_watch_loop(poll_sec: float = 4.0):
    was_running = False
    saved_master: Optional[int] = None
    while not _WATCH_STOP.is_set():
        running = _valorant_running()
        if running and not was_running:
            st = get_audio_state()
            saved_master = st.get("master") if isinstance(st.get("master"), int) else None
            apply_preset("gaming")
        elif not running and was_running:
            prev = _STATE.get("previous_preset")
            if prev:
                apply_preset(prev)
            elif saved_master is not None:
                set_master_volume(saved_master)
                saved_master = None
        was_running = running
        _WATCH_STOP.wait(poll_sec)


def start_auto_watcher():
    global _WATCH_THREAD
    if not IS_WINDOWS or not get_bool("AUTO_AUDIO_GAMING", True):
        return False
    if _WATCH_THREAD and _WATCH_THREAD.is_alive():
        return True
    _STATE["auto_game_mode"] = True
    _WATCH_STOP.clear()
    _WATCH_THREAD = threading.Thread(target=_auto_watch_loop, daemon=True, name="JarvisAudioWatcher")
    _WATCH_THREAD.start()
    return True


def stop_auto_watcher():
    _STATE["auto_game_mode"] = False
    _WATCH_STOP.set()


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2:
        print(apply_preset(sys.argv[1]))
    else:
        print(get_audio_state())
