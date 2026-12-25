"""Phase 3 (#7): Low-overhead game recorder via OBS Studio WebSocket v5 + FFmpeg clipper.

Why OBS instead of Python screen capture:
OBS uses your GPU hardware encoder (NVENC / QuickSync / AMF) for minimal FPS impact
(typically ~1-3%). Enable WebSocket in OBS: Tools -> WebSocket Server Settings (port 4455).

Install: pip install obsws-python
FFmpeg (optional, for clip trimming): winget install Gyan.FFmpeg
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from jarvis_config import JARVIS_DIR, get_bool, get_env, get_int

_WATCH_STOP = threading.Event()
_WATCH_THREAD: Optional[threading.Thread] = None
_STATE = {
    "auto_recording": False,
    "game_active": False,
    "last_file": None,
    "valorant_only_active": False,
    "previous_scene": None,
}

DEFAULT_VALORANT_SCENE = "Jarvis Valorant Only"
DEFAULT_VALORANT_SOURCE = "Valorant Game Capture"
VALORANT_WINDOW_TARGET = "VALORANT  :UnrealWindow:VALORANT-Win64-Shipping.exe"


def _valorant_scene_name() -> str:
    return get_env("OBS_VALORANT_SCENE", DEFAULT_VALORANT_SCENE).strip() or DEFAULT_VALORANT_SCENE


def _valorant_capture_settings() -> dict:
    """OBS game_capture settings that capture ONLY the Valorant window (never desktop/other apps)."""
    return {
        "capture_mode": "window",
        "window": VALORANT_WINDOW_TARGET,
        "priority": 2,  # Match by executable name (VALORANT-Win64-Shipping.exe)
        "anti_cheat_hook": True,
        "capture_cursor": False,
    }


def _find_obs_executable() -> Optional[Path]:
    custom = get_env("OBS_PATH", "").strip()
    if custom:
        p = Path(custom)
        return p if p.exists() else None
    for candidate in (
        Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
        Path(r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"),
    ):
        if candidate.exists():
            return candidate
    found = shutil.which("obs64") or shutil.which("obs")
    return Path(found) if found else None


def _ensure_obs_running(wait_sec: float = 20.0) -> bool:
    """Return True if OBS WebSocket is reachable; auto-launch minimized when OBS_AUTO_LAUNCH is enabled."""
    try:
        _obs_client().get_version()
        return True
    except Exception:
        pass
    if not get_bool("OBS_AUTO_LAUNCH", True):
        return False
    exe = _find_obs_executable()
    if exe is None:
        return False
    try:
        subprocess.Popen(
            [str(exe), "--minimize-to-tray", "--disable-shutdown-check"],
            cwd=str(exe.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    deadline = time.time() + max(2.0, wait_sec)
    while time.time() < deadline and not _WATCH_STOP.is_set():
        try:
            _obs_client().get_version()
            return True
        except Exception:
            time.sleep(1.0)
    return False


def ensure_valorant_only_scene(cl, scene_name: Optional[str] = None, source_name: str = DEFAULT_VALORANT_SOURCE) -> dict:
    """Ensure a dedicated scene exists with ONLY a game_capture source targeting Valorant, then switch to it."""
    target_scene = (scene_name or _valorant_scene_name()).strip()
    prev_scene = None
    try:
        cur = cl.get_current_program_scene()
        prev_scene = getattr(cur, "current_program_scene_name", None) or getattr(cur, "scene_name", None)
    except Exception:
        prev_scene = None

    scenes_resp = cl.get_scene_list()
    existing_scenes = {
        (s.get("sceneName") if isinstance(s, dict) else getattr(s, "scene_name", ""))
        for s in (getattr(scenes_resp, "scenes", None) or [])
    }
    if target_scene not in existing_scenes:
        cl.create_scene(target_scene)

    settings = _valorant_capture_settings()
    items_resp = cl.get_scene_item_list(target_scene)
    scene_items = getattr(items_resp, "scene_items", None) or []
    existing_sources = {
        (it.get("sourceName") if isinstance(it, dict) else getattr(it, "source_name", ""))
        for it in scene_items
    }
    if source_name not in existing_sources:
        cl.create_input(
            sceneName=target_scene,
            inputName=source_name,
            inputKind="game_capture",
            inputSettings=settings,
            sceneItemEnabled=True,
        )
    else:
        cl.set_input_settings(name=source_name, settings=settings, overlay=True)

    cl.set_current_program_scene(target_scene)
    return {"ok": True, "scene": target_scene, "source": source_name, "previous_scene": prev_scene}


def _obs_client():
    import obsws_python as obs
    host = get_env("OBS_HOST", "localhost")
    port = get_int("OBS_PORT", 4455)
    pw = get_env("OBS_PASSWORD", "")
    return obs.ReqClient(host=host, port=port, password=pw, timeout=4)


def get_status() -> dict:
    out = {
        "ok": True,
        "obs_online": False,
        "recording": False,
        "replay_buffer": False,
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "auto_watch": _STATE["auto_recording"],
        "game_active": _STATE["game_active"],
        "valorant_only_active": _STATE["valorant_only_active"],
        "valorant_scene": _valorant_scene_name(),
        "last_file": _STATE["last_file"],
    }
    try:
        cl = _obs_client()
        ver = cl.get_version()
        rec = cl.get_record_status()
        out["obs_online"] = True
        out["obs_version"] = getattr(ver, "obs_version", "")
        out["recording"] = bool(getattr(rec, "output_active", False))
        try:
            rb = cl.get_replay_buffer_status()
            out["replay_buffer"] = bool(getattr(rb, "output_active", False))
        except Exception:
            pass
    except ImportError:
        out["ok"] = False
        out["error"] = "Missing obsws-python. Run: pip install obsws-python"
    except Exception as e:
        out["obs_error"] = str(e)
    return out


def start_recording(valorant_only: bool = False) -> dict:
    try:
        if valorant_only and not _ensure_obs_running():
            return {"ok": False, "error": "OBS WebSocket is offline and could not be auto-launched."}
        cl = _obs_client()
        scene_info = None
        if valorant_only:
            scene_info = ensure_valorant_only_scene(cl)
            if scene_info.get("previous_scene") and scene_info["previous_scene"] != scene_info["scene"]:
                _STATE["previous_scene"] = scene_info["previous_scene"]
            _STATE["valorant_only_active"] = True
        st = cl.get_record_status()
        if getattr(st, "output_active", False):
            return {"ok": True, "already_recording": True, "valorant_only": valorant_only}
        cl.start_record()
        out = {"ok": True, "recording": True, "valorant_only": valorant_only}
        if scene_info:
            out["scene"] = scene_info["scene"]
        return out
    except Exception as e:
        return {"ok": False, "error": str(e)}


def stop_recording(restore_scene: bool = False) -> dict:
    try:
        cl = _obs_client()
        resp = cl.stop_record()
        out_path = getattr(resp, "output_path", None)
        if out_path:
            _STATE["last_file"] = out_path
        prev = _STATE.get("previous_scene")
        if restore_scene and prev:
            try:
                cl.set_current_program_scene(prev)
            except Exception:
                pass
            _STATE["previous_scene"] = None
        if restore_scene:
            _STATE["valorant_only_active"] = False
        return {"ok": True, "recording": False, "output_path": out_path}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def start_replay_buffer() -> dict:
    try:
        cl = _obs_client()
        cl.start_replay_buffer()
        return {"ok": True, "replay_buffer": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def save_replay() -> dict:
    try:
        cl = _obs_client()
        cl.save_replay_buffer()
        return {"ok": True, "saved": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def build_ffmpeg_trim_cmd(input_path: str, start_sec: float, end_sec: float, output_path: Optional[str] = None, reencode: bool = False) -> list[str]:
    """Build safe FFmpeg clip-trim command (stream copy by default = instant, lossless)."""
    src = Path(input_path)
    if start_sec < 0:
        raise ValueError("start_sec must be >= 0")
    if end_sec <= start_sec:
        raise ValueError("end_sec must be greater than start_sec")
    duration = round(end_sec - start_sec, 3)
    if output_path:
        dst = Path(output_path)
    else:
        clips_dir = JARVIS_DIR / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        dst = clips_dir / f"{src.stem}_clip_{int(start_sec)}_{int(end_sec)}{src.suffix or '.mp4'}"

    cmd = ["ffmpeg", "-y", "-ss", str(start_sec), "-i", str(src), "-t", str(duration)]
    if reencode:
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac"]
    else:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    cmd.append(str(dst))
    return cmd


def trim_clip(input_path: str, start_sec: float, end_sec: float, output_path: Optional[str] = None, reencode: bool = False) -> dict:
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "FFmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"}
    if not Path(input_path).exists():
        return {"ok": False, "error": f"Input video not found: {input_path}"}
    try:
        cmd = build_ffmpeg_trim_cmd(input_path, start_sec, end_sec, output_path=output_path, reencode=reencode)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[-800:]}
        return {"ok": True, "output_path": cmd[-1]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def suggest_edit_plan(video_notes: str) -> dict:
    """Use hybrid router (prefers Claude/Gemini if keys set) to craft an FFmpeg edit plan."""
    import jarvis_router
    prompt = (
        "Create a concise YouTube/Shorts video edit plan with exact FFmpeg commands "
        "(cut list, transitions/captions ideas, audio normalization) based on these clip notes:\n\n"
        f"{video_notes}"
    )
    return jarvis_router.route_query(prompt, provider="auto")


def _valorant_running() -> bool:
    from jarvis_utils import is_game_running
    return is_game_running()


def _watch_loop(poll_sec: float = 4.0):
    recording_for_game = False
    while not _WATCH_STOP.is_set():
        running = _valorant_running()
        _STATE["game_active"] = running
        if running and not recording_for_game:
            res = start_recording(valorant_only=True)
            if res.get("ok"):
                recording_for_game = True
                import jarvis_notify
                jarvis_notify.send_alert(
                    "Valorant Recording Started",
                    f"Game detected — recording ONLY Valorant on OBS scene '{res.get('scene', _valorant_scene_name())}'.",
                )
        elif not running and recording_for_game:
            res = stop_recording(restore_scene=True)
            recording_for_game = False
            if res.get("ok") and res.get("output_path"):
                import jarvis_notify
                jarvis_notify.send_alert("Valorant Recording Saved", f"Clip saved: {res['output_path']}")
        _WATCH_STOP.wait(poll_sec)


def start_auto_watcher() -> bool:
    global _WATCH_THREAD
    if not get_bool("AUTO_OBS_RECORD", False):
        return False
    if _WATCH_THREAD and _WATCH_THREAD.is_alive():
        return True
    _STATE["auto_recording"] = True
    _WATCH_STOP.clear()
    _WATCH_THREAD = threading.Thread(target=_watch_loop, daemon=True, name="JarvisOBSAutoRec")
    _WATCH_THREAD.start()
    return True


def stop_auto_watcher():
    _STATE["auto_recording"] = False
    _WATCH_STOP.set()
