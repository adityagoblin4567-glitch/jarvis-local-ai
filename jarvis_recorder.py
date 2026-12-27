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
_STATE = {"auto_recording": False, "game_active": False, "last_file": None}


def _obs_client():
    import obsws_python as obs
    host = get_env("OBS_HOST", "localhost")
    port = get_int("OBS_PORT", 4455)
    pw = get_env("OBS_PASSWORD", "")
    return obs.ReqClient(host=host, port=port, password=pw, timeout=4)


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


def _is_obs_process_running() -> bool:
    """Return True if an OBS Studio process is already running (avoids duplicate-instance popup)."""
    try:
        import psutil
        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").lower()
            if name in {"obs64.exe", "obs32.exe", "obs.exe", "obs"}:
                return True
    except Exception:
        pass
    return False


def _obs_offline_error() -> str:
    if _is_obs_process_running():
        return (
            "OBS is already running, but WebSocket (:4455) is unreachable. "
            "In OBS: Tools -> WebSocket Server Settings -> Enable WebSocket server "
            "and check OBS_PASSWORD in .env."
        )
    return "OBS WebSocket is offline and could not be auto-launched. Check OBS_PATH or open OBS Studio."


def _ensure_obs_running(wait_sec: float = 20.0) -> bool:
    """Return True if OBS WebSocket is reachable; auto-launch minimized if not already running."""
    try:
        _obs_client().get_version()
        return True
    except Exception:
        pass
    if _is_obs_process_running():
        # OBS is already running (possibly still starting up or WebSocket disabled):
        # wait briefly for WebSocket instead of spawning a second OBS instance.
        deadline = time.time() + min(5.0, max(1.0, wait_sec))
        while time.time() < deadline and not _WATCH_STOP.is_set():
            try:
                _obs_client().get_version()
                return True
            except Exception:
                time.sleep(1.0)
        return False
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


def get_recordings_dir() -> Path:
    """Return the dedicated OBS recordings folder (created automatically if missing)."""
    raw = get_env("OBS_RECORDINGS_DIR", "").strip()
    target = Path(raw).expanduser() if raw else (JARVIS_DIR / "recordings")
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def ensure_record_directory(cl=None) -> dict:
    """Create the recordings folder and point OBS Studio to save all recordings there."""
    target = str(get_recordings_dir())
    try:
        client = cl or _obs_client()
        client.set_record_directory(target)
        return {"ok": True, "recordings_dir": target}
    except Exception as e:
        return {"ok": False, "recordings_dir": target, "error": str(e)}


def get_status() -> dict:
    rec_dir = str(get_recordings_dir())
    out = {
        "ok": True,
        "obs_online": False,
        "recording": False,
        "replay_buffer": False,
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "auto_watch": _STATE["auto_recording"],
        "game_active": _STATE["game_active"],
        "recordings_dir": rec_dir,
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
            rd = cl.get_record_directory()
            out["obs_record_dir"] = getattr(rd, "record_directory", "")
        except Exception:
            pass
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


def start_recording() -> dict:
    try:
        if not _ensure_obs_running():
            return {"ok": False, "error": _obs_offline_error()}
        cl = _obs_client()
        rec_dir = ensure_record_directory(cl).get("recordings_dir")
        st = cl.get_record_status()
        if getattr(st, "output_active", False):
            return {"ok": True, "already_recording": True, "recordings_dir": rec_dir}
        cl.start_record()
        return {"ok": True, "recording": True, "recordings_dir": rec_dir}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def stop_recording() -> dict:
    try:
        cl = _obs_client()
        resp = cl.stop_record()
        out_path = getattr(resp, "output_path", None)
        if out_path:
            _STATE["last_file"] = out_path
        return {"ok": True, "recording": False, "output_path": out_path}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def start_replay_buffer() -> dict:
    try:
        if not _ensure_obs_running():
            return {"ok": False, "error": _obs_offline_error()}
        cl = _obs_client()
        rec_dir = ensure_record_directory(cl).get("recordings_dir")
        cl.start_replay_buffer()
        return {"ok": True, "replay_buffer": True, "recordings_dir": rec_dir}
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


def _atempo_chain(speed: float) -> list[str]:
    """Chain FFmpeg atempo filters (each stage must be within 0.5..2.0)."""
    stages: list[str] = []
    remaining = float(speed)
    while remaining > 2.0:
        stages.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        stages.append("atempo=0.5")
        remaining /= 0.5
    stages.append(f"atempo={remaining:.4f}".rstrip("0").rstrip("."))
    return stages


def list_media_files(limit: int = 25) -> list[dict]:
    """List recent video files from recordings/, clips/, and uploads/."""
    exts = {".mp4", ".mkv", ".mov", ".webm", ".avi"}
    dirs = [get_recordings_dir(), JARVIS_DIR / "clips", JARVIS_DIR / "uploads"]
    items: list[tuple[float, dict]] = []
    for d in dirs:
        if not d.exists():
            continue
        for p in d.iterdir():
            if not p.is_file() or p.suffix.lower() not in exts:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            items.append((
                st.st_mtime,
                {
                    "name": p.name,
                    "path": str(p.resolve()),
                    "folder": d.name,
                    "size_mb": round(st.st_size / (1024 * 1024), 2),
                },
            ))
    items.sort(key=lambda x: x[0], reverse=True)
    return [entry for _, entry in items[: max(1, int(limit))]]


def build_ffmpeg_auto_edit_cmd(
    input_path: str,
    preset: str = "short",
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
    speed: float = 1.0,
    fade_sec: float = 0.4,
    normalize_audio: bool = True,
    color_boost: bool = True,
    music_path: Optional[str] = None,
    music_volume: float = 0.2,
    output_path: Optional[str] = None,
) -> list[str]:
    """Build an FFmpeg auto-edit command (9:16 Short crop, 16:9 YouTube, slow-mo, fades, loudnorm, color grade, music)."""
    src = Path(input_path)
    preset_key = (preset or "short").strip().lower()
    if preset_key not in ("short", "youtube", "clean"):
        raise ValueError("preset must be one of: short, youtube, clean")

    spd = float(speed)
    if spd < 0.25 or spd > 4.0:
        raise ValueError("speed must be between 0.25 and 4.0")

    fade = float(fade_sec)
    if fade < 0.0 or fade > 5.0:
        raise ValueError("fade_sec must be between 0 and 5")

    mvol = float(music_volume)
    if mvol < 0.0 or mvol > 1.0:
        raise ValueError("music_volume must be between 0 and 1")

    duration: Optional[float] = None
    if start_sec is not None:
        if start_sec < 0:
            raise ValueError("start_sec must be >= 0")
    if end_sec is not None:
        s0 = float(start_sec or 0.0)
        if end_sec <= s0:
            raise ValueError("end_sec must be greater than start_sec")
        duration = round(float(end_sec) - s0, 3)

    if output_path:
        dst = Path(output_path)
    else:
        clips_dir = JARVIS_DIR / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        suffix_tag = preset_key
        if abs(spd - 1.0) > 1e-3:
            suffix_tag += f"_{spd:.2g}x"
        dst = clips_dir / f"{src.stem}_{suffix_tag}.mp4"

    cmd = ["ffmpeg", "-y"]
    if start_sec is not None and start_sec > 0:
        cmd += ["-ss", str(float(start_sec))]
    if duration is not None:
        cmd += ["-t", str(duration)]
    cmd += ["-i", str(src)]

    try:
        from jarvis_highlight_editor import has_audio_stream, probe_duration
        src_has_audio = has_audio_stream(str(src))
        raw_dur = duration if duration is not None else probe_duration(str(src))
        if duration is None and raw_dur is not None and start_sec:
            raw_dur = max(0.1, raw_dur - float(start_sec))
    except Exception:
        src_has_audio = True
        raw_dur = duration
    out_dur = (raw_dur / spd) if raw_dur is not None else None

    has_music = bool(music_path and str(music_path).strip())
    if has_music:
        cmd += ["-stream_loop", "-1"]
        if out_dur is not None and out_dur > 0:
            cmd += ["-t", f"{out_dur:.3f}"]
        cmd += ["-i", str(Path(str(music_path).strip()))]

    vfilters: list[str] = []
    if preset_key == "short":
        vfilters.append("scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920")
    elif preset_key == "youtube":
        vfilters.append("scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2")

    if abs(spd - 1.0) > 1e-3:
        vfilters.append(f"setpts=PTS/{spd:.4f}")
    if color_boost:
        vfilters.append("eq=contrast=1.08:saturation=1.18:brightness=0.02")
    if fade > 0:
        vfilters.append(f"fade=t=in:st=0:d={fade:.2f}")
        if duration is not None:
            out_dur = duration / spd
            if out_dur > fade:
                vfilters.append(f"fade=t=out:st={max(0.0, out_dur - fade):.2f}:d={fade:.2f}")

    afilters: list[str] = []
    if src_has_audio:
        if abs(spd - 1.0) > 1e-3:
            afilters.extend(_atempo_chain(spd))
        if normalize_audio:
            afilters.append("loudnorm=I=-14:TP=-1.5:LRA=11")
        if fade > 0:
            afilters.append(f"afade=t=in:st=0:d={fade:.2f}")
            if duration is not None:
                out_dur = duration / spd
                if out_dur > fade:
                    afilters.append(f"afade=t=out:st={max(0.0, out_dur - fade):.2f}:d={fade:.2f}")

    if has_music:
        v_chain = ",".join(vfilters) if vfilters else "null"
        if src_has_audio:
            a_main = ",".join(afilters) if afilters else "anull"
            fc = (
                f"[0:v]{v_chain}[vout];"
                f"[0:a]{a_main},aresample=44100,aformat=channel_layouts=stereo[a0];"
                f"[1:a]volume={mvol:.2f},aresample=44100,aformat=channel_layouts=stereo[a1];"
                f"[a0][a1]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
            )
        else:
            fc = f"[0:v]{v_chain}[vout];[1:a]volume={mvol:.2f},aresample=44100,aformat=channel_layouts=stereo[aout]"
        cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "[aout]"]
    else:
        if vfilters:
            cmd += ["-vf", ",".join(vfilters)]
        if afilters:
            cmd += ["-af", ",".join(afilters)]

    cmd += [
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
    ]
    if src_has_audio or has_music:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd


def auto_edit_clip(
    input_path: str,
    preset: str = "short",
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
    speed: float = 1.0,
    fade_sec: float = 0.4,
    normalize_audio: bool = True,
    color_boost: bool = True,
    music_path: Optional[str] = None,
    music_volume: float = 0.2,
    output_path: Optional[str] = None,
) -> dict:
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "FFmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"}
    if not Path(input_path).exists():
        return {"ok": False, "error": f"Input video not found: {input_path}"}
    if music_path and not Path(music_path).exists():
        return {"ok": False, "error": f"Music file not found: {music_path}"}
    try:
        cmd = build_ffmpeg_auto_edit_cmd(
            input_path=input_path,
            preset=preset,
            start_sec=start_sec,
            end_sec=end_sec,
            speed=speed,
            fade_sec=fade_sec,
            normalize_audio=normalize_audio,
            color_boost=color_boost,
            music_path=music_path,
            music_volume=music_volume,
            output_path=output_path,
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[-800:]}
        return {"ok": True, "output_path": cmd[-1], "preset": preset}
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
    was_running = False
    while not _WATCH_STOP.is_set():
        running = _valorant_running()
        _STATE["game_active"] = running
        if running and not was_running:
            res = start_recording()
            if res.get("ok"):
                import jarvis_notify
                jarvis_notify.send_alert("Recording Started", "Game detected — OBS hardware recording active.")
        elif not running and was_running:
            res = stop_recording()
            if res.get("ok") and res.get("output_path"):
                import jarvis_notify
                jarvis_notify.send_alert("Recording Saved", f"Clip saved: {res['output_path']}")
        was_running = running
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
