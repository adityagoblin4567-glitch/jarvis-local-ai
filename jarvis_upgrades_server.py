"""Companion HTTP microservice on 127.0.0.1:8096 serving ALL Phase 1-4 upgrades.

Design win: Zero modification needed to your existing `jarvis_api.py` (:8095).
Uses Python stdlib ThreadingHTTPServer (~20 MB RAM) with lazy module imports so
Phase 1 works even before Phase 2/3/4 optional pip packages are installed.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import re
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jarvis_security
from jarvis_config import HUD_DIR, JARVIS_DIR, UPLOADS_DIR, get_env, get_int
from jarvis_utils import (
    extract_pdf_text,
    get_logger,
    is_path_within,
    parse_content_length,
    prune_old_files,
)

HOST = get_env("UPGRADES_HOST", "127.0.0.1")
PORT = get_int("UPGRADES_PORT", 8096)
MAX_BODY_BYTES = 35 * 1024 * 1024
CLIPS_DIR = JARVIS_DIR / "clips"
_log = get_logger("JarvisUpgrades")


def _allowed_media_roots() -> list[Path]:
    import jarvis_recorder
    roots = [UPLOADS_DIR, CLIPS_DIR, jarvis_recorder.get_recordings_dir()]
    extra = get_env("JARVIS_MEDIA_DIRS", "")
    for item in extra.split(";"):
        if item.strip():
            roots.append(Path(item.strip()))
    return roots


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name or "upload.bin").name)
    return f"{int(time.time())}_{cleaned}"


def _handle_upload_and_ask(payload: dict) -> dict:
    """Handle Phase 1 (#8): Base64 image or PDF uploaded/pasted from the Hologram HUD."""
    filename = str(payload.get("filename") or "upload.bin")
    data_b64 = str(payload.get("data_base64") or "")
    prompt = str(payload.get("prompt") or "").strip()
    provider = str(payload.get("provider") or "auto")
    mime = str(payload.get("mime_type") or "")

    if not data_b64:
        return {"ok": False, "error": "Missing data_base64."}
    if "," in data_b64 and data_b64.startswith("data:"):
        hdr, data_b64 = data_b64.split(",", 1)
        if not mime and ";" in hdr:
            mime = hdr[5:].split(";", 1)[0]

    try:
        raw = base64.b64decode(data_b64)
    except Exception as e:
        return {"ok": False, "error": f"Invalid base64 payload: {e}"}

    if len(raw) > 25 * 1024 * 1024:
        return {"ok": False, "error": "File exceeds 25 MB limit."}

    dest = UPLOADS_DIR / _safe_filename(filename)
    dest.write_bytes(raw)
    ext = dest.suffix.lower()
    if not mime:
        mime = mimetypes.guess_type(str(dest))[0] or "application/octet-stream"

    import jarvis_router

    if ext == ".pdf" or mime == "application/pdf":
        text = extract_pdf_text(dest, max_chars=24000)
        q = prompt or "Summarize this PDF clearly and solve any problems/questions shown."
        full_prompt = f"Document ({filename}):\n---\n{text}\n---\n\nUser request: {q}"
        res = jarvis_router.route_query(full_prompt, provider=provider, use_search=False, skip_commands=True)
        res["file"] = {"name": filename, "saved": str(dest), "chars_read": len(text), "kind": "pdf"}
        return res

    if mime.startswith("image/") or ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        q = prompt or "Analyze this image in detail. If it contains a math/engineering problem, solve it step by step."
        res = jarvis_router.route_query(
            q,
            provider=provider,
            use_search=False,
            image_bytes=raw,
            image_mime=mime if mime.startswith("image/") else "image/png",
            skip_commands=True,
        )
        res["file"] = {"name": filename, "saved": str(dest), "size_bytes": len(raw), "kind": "image"}
        return res

    # Plain text / code fallback
    try:
        txt = raw.decode("utf-8", errors="ignore")[:24000]
        q = prompt or "Analyze this file and explain key points."
        res = jarvis_router.route_query(
            f"File ({filename}):\n```\n{txt}\n```\n\n{q}",
            provider=provider,
            use_search=False,
            skip_commands=True,
        )
        res["file"] = {"name": filename, "saved": str(dest), "chars_read": len(txt), "kind": "text"}
        return res
    except Exception as e:
        return {"ok": False, "error": f"Unsupported file type ({mime}): {e}"}


# --- 3D Lab Offline Voice Control (:8096) ---
_VOICE3D_LOCK = threading.Lock()
_VOICE3D_PROC = None
_CMD3D_SEQ = 0
_CMD3D_QUEUE: list[dict] = []


def _voice3d_running() -> bool:
    global _VOICE3D_PROC
    return _VOICE3D_PROC is not None and _VOICE3D_PROC.poll() is None


def _set_voice3d(enabled: bool) -> dict:
    global _VOICE3D_PROC
    script = Path(__file__).resolve().parent / "jarvis_3d_voice.ps1"
    with _VOICE3D_LOCK:
        if enabled:
            if not script.exists():
                return {"ok": False, "error": f"Missing {script.name}"}
            if not _voice3d_running():
                _VOICE3D_PROC = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return {"ok": True, "running": True, "seq": _CMD3D_SEQ}
        if _voice3d_running():
            try:
                _VOICE3D_PROC.terminate()
            except OSError as exc:
                _log.debug("Failed terminating voice3d process: %s", exc)
        _VOICE3D_PROC = None
        return {"ok": True, "running": False, "seq": _CMD3D_SEQ}


def _push_cmd3d(text: str) -> dict:
    global _CMD3D_SEQ
    with _VOICE3D_LOCK:
        _CMD3D_SEQ += 1
        item = {"seq": _CMD3D_SEQ, "text": text, "ts": time.time()}
        _CMD3D_QUEUE.append(item)
        if len(_CMD3D_QUEUE) > 40:
            del _CMD3D_QUEUE[:-40]
    return {"ok": True, "item": item}


def _get_cmds3d(since: int) -> dict:
    with _VOICE3D_LOCK:
        items = [x for x in _CMD3D_QUEUE if x["seq"] > since]
        return {"ok": True, "running": _voice3d_running(), "seq": _CMD3D_SEQ, "commands": items}


class UpgradesHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # quiet logs
        return

    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        jarvis_security.send_cors(self)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_path: Path):
        if not html_path.exists():
            self._send_json({"ok": False, "error": f"Not found: {html_path.name}"}, 404)
            return
        body = jarvis_security.inject_token(html_path.read_bytes())
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        jarvis_security.send_cors(self)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = parse_content_length(self.headers, MAX_BODY_BYTES)
        if length <= 0:
            return {}
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
        return data

    def do_OPTIONS(self):
        if not jarvis_security.check_request(self):
            return
        self.send_response(204)
        jarvis_security.send_cors(self)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.end_headers()

    def do_GET(self):
        if not jarvis_security.check_request(self):
            return
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if p in ("/", "/health"):
                return self._send_json({"ok": True, "service": "jarvis_upgrades", "port": PORT, "ts": time.time()})

            if p == "/hud/3d_voice":
                return self._send_json({"ok": True, "running": _voice3d_running(), "seq": _CMD3D_SEQ})

            if p == "/hud/3d_cmd":
                since = int((qs.get("since") or ["0"])[0] or 0)
                return self._send_json(_get_cmds3d(since))

            if p == "/hud/openwebui":
                import jarvis_openwebui
                return self._send_json(jarvis_openwebui.status())

            if p == "/hud/3d":
                return self._send_html(HUD_DIR / "hologram_3d.html")

            if p == "/hud/audio":
                import jarvis_audio
                return self._send_json(jarvis_audio.get_audio_state())

            if p == "/hud/brightness":
                import jarvis_brightness
                return self._send_json({"ok": True, "brightness": jarvis_brightness.get_brightness()})

            if p == "/hud/briefing":
                import jarvis_briefing
                force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
                return self._send_json(jarvis_briefing.get_briefing(force=force))

            if p == "/hud/macros":
                import jarvis_macros
                return self._send_json({"ok": True, "macros": jarvis_macros.load_macros()})

            if p == "/hud/recorder":
                import jarvis_recorder
                return self._send_json(jarvis_recorder.get_status())

            if p == "/hud/staged_file":
                import jarvis_whatsapp_call
                return self._send_json({"ok": True, "staged": jarvis_whatsapp_call.get_staged_file()})

            if p == "/hud/find_file":
                import jarvis_whatsapp_call
                q_f = (qs.get("q") or [""])[0]
                kind_f = (qs.get("kind") or ["any"])[0]
                return self._send_json({"ok": True, "files": jarvis_whatsapp_call.find_local_file(query=q_f, kind=kind_f)})

            if p == "/hud/contacts":
                import jarvis_whatsapp_call
                q = qs.get("q", [""])[0]
                return self._send_json({"ok": True, "matches": jarvis_whatsapp_call.search_contacts(q)})

            if p == "/hud/youtube/queue":
                import jarvis_youtube
                return self._send_json({"ok": True, "queue": jarvis_youtube.list_queue()})

            return self._send_json({"ok": False, "error": f"Unknown GET route: {p}"}, 404)
        except Exception as e:
            return self._send_json({"ok": False, "error": str(e)}, 500)

    def do_POST(self):
        if not jarvis_security.check_request(self):
            return
        if self.path.split("?", 1)[0] == "/hud/stage_file":
            try:
                import jarvis_whatsapp_call
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                max_stage_bytes = 500 * 1024 * 1024
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/json" in ctype:
                    cl = parse_content_length(self.headers, MAX_BODY_BYTES)
                    raw = self.rfile.read(cl) if cl > 0 else b""
                    jb = json.loads(raw.decode("utf-8") or "{}")
                    if jb.get("clear"):
                        return self._send_json(jarvis_whatsapp_call.clear_staged_file())
                    if jb.get("file_path"):
                        return self._send_json({"ok": False, "error": "Upload the file; local paths are not accepted over HTTP."}, 403)
                    if jb.get("file_b64") and jb.get("filename"):
                        return self._send_json(jarvis_whatsapp_call.stage_file_bytes(str(jb["filename"]), base64.b64decode(str(jb["file_b64"]))))
                    return self._send_json({"ok": False, "error": "Provide file bytes or clear=true"}, 400)
                cl = parse_content_length(self.headers, max_stage_bytes)
                if cl <= 0:
                    return self._send_json({"ok": False, "error": "Selected file is empty."}, 400)
                fname = (q.get("filename") or ["selected_file.bin"])[0]
                orig_name = Path(str(fname)).name
                safe_name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", orig_name).strip() or "selected_file.bin"
                dest = jarvis_whatsapp_call._staged_dir() / f"{int(time.time())}_{safe_name}"
                remaining = cl
                with dest.open("wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
                if remaining > 0:  # never stage (and later send) a half-uploaded file
                    dest.unlink(missing_ok=True)
                    return self._send_json({"ok": False, "error": "Upload was interrupted. Please try again."}, 400)
                if dest.stat().st_size == 0:
                    dest.unlink(missing_ok=True)
                    return self._send_json({"ok": False, "error": "Uploaded file was empty."}, 400)
                return self._send_json(jarvis_whatsapp_call.stage_file_path(str(dest), display_name=orig_name))
            except ValueError as err:
                status = 413 if "exceeds" in str(err).lower() else 400
                return self._send_json({"ok": False, "error": str(err)}, status=status)
            except Exception as err:
                return self._send_json({"ok": False, "error": str(err)}, status=500)

        p = urllib.parse.urlparse(self.path).path.rstrip("/")
        try:
            body = self._read_json()

            if p == "/hud/3d_voice":
                return self._send_json(_set_voice3d(bool(body.get("enabled", False))))

            if p == "/hud/3d_cmd":
                return self._send_json(_push_cmd3d(str(body.get("text") or "")))

            if p == "/hud/upload_and_ask":
                return self._send_json(_handle_upload_and_ask(body))

            if p == "/hud/audio/preset":
                import jarvis_audio
                return self._send_json(jarvis_audio.apply_preset(str(body.get("preset") or "")))

            if p == "/hud/audio/set":
                import jarvis_audio
                target = str(body.get("app") or "master").strip().lower()
                vol = float(body.get("volume", 50))
                mute = body.get("mute")
                if target == "master":
                    return self._send_json(jarvis_audio.set_master_volume(vol, mute=mute))
                return self._send_json(jarvis_audio.set_app_volume(target, vol, mute=mute))

            if p == "/hud/brightness":
                import jarvis_brightness
                if body.get("restore"):
                    return self._send_json(jarvis_brightness.restore_brightness())
                return self._send_json(
                    jarvis_brightness.set_brightness(int(body.get("level", 100)), save_previous=bool(body.get("save_previous", True)))
                )

            if p == "/hud/command":
                import jarvis_commands
                return self._send_json(jarvis_commands.try_execute(
                    prompt=str(body.get("prompt") or body.get("text") or ""),
                    provider=str(body.get("provider") or "auto"),
                ))

            if p == "/hud/route":
                if not body.get("skip_commands"):
                    import jarvis_commands
                    cmd_res = jarvis_commands.try_execute(
                        prompt=str(body.get("prompt") or body.get("text") or ""),
                        provider=str(body.get("provider") or "auto"),
                    )
                    if cmd_res.get("handled"):
                        return self._send_json(cmd_res)
                import jarvis_router
                return self._send_json(jarvis_router.route_query(
                    prompt=str(body.get("prompt") or ""),
                    provider=str(body.get("provider") or "auto"),
                    use_search=bool(body.get("use_search", True)),
                    messages=body.get("messages"),
                    skip_commands=True,
                ))

            if p == "/hud/notify":
                import jarvis_notify
                return self._send_json(jarvis_notify.send_alert(
                    str(body.get("title") or "Jarvis Alert"),
                    str(body.get("body") or ""),
                ))

            if p == "/hud/macro":
                import jarvis_macros
                return self._send_json(jarvis_macros.run_macro(
                    str(body.get("macro") or ""),
                    dry_run=bool(body.get("dry_run", False)),
                ))

            if p == "/hud/whatsapp_send_media":
                import jarvis_whatsapp_call
                fp = str(body.get("file_path") or "")
                if body.get("file_b64") and body.get("filename"):
                    raw_media = base64.b64decode(str(body["file_b64"]))
                    if len(raw_media) > 25 * 1024 * 1024:
                        return self._send_json({"ok": False, "error": "Media exceeds 25 MB limit."}, 413)
                    up_dir = UPLOADS_DIR / "whatsapp_out"
                    up_dir.mkdir(parents=True, exist_ok=True)
                    safe = re.sub(r"[^A-Za-z0-9._\- ]+", "_", Path(str(body["filename"])).name) or "upload.bin"
                    out = up_dir / f"{int(time.time())}_{safe}"
                    out.write_bytes(raw_media)
                    fp = str(out)
                if fp and not is_path_within(fp, [UPLOADS_DIR]):
                    return self._send_json({"ok": False, "error": "Only files inside uploads/ are allowed."}, 403)
                return self._send_json(jarvis_whatsapp_call.send_media(
                    contact_query=str(body.get("contact") or ""),
                    file_path=fp,
                    file_query=str(body.get("file_query") or ""),
                    media_kind=str(body.get("media_kind") or "any"),
                    caption=str(body.get("caption") or ""),
                    take_screenshot=bool(body.get("take_screenshot", False)),
                    use_staged=bool(body.get("use_staged", False)),
                    auto_send=bool(body.get("auto_send", False)),
                    dry_run=bool(body.get("dry_run", False)),
                ))

            if p == "/hud/whatsapp_send":
                import jarvis_whatsapp_call
                return self._send_json(jarvis_whatsapp_call.send_message(
                    contact_query=str(body.get("contact") or ""),
                    message=str(body.get("message") or ""),
                    auto_send=bool(body.get("auto_send", False)),
                    dry_run=bool(body.get("dry_run", False)),
                ))

            if p == "/hud/whatsapp_call":
                import jarvis_whatsapp_call
                return self._send_json(jarvis_whatsapp_call.place_call(
                    contact_query=str(body.get("contact") or ""),
                    video=bool(body.get("video", False)),
                    dry_run=bool(body.get("dry_run", True)),
                ))

            if p == "/hud/recorder":
                import jarvis_recorder
                action = str(body.get("action") or "status").lower()
                if action == "start":
                    return self._send_json(jarvis_recorder.start_recording())
                if action == "stop":
                    return self._send_json(jarvis_recorder.stop_recording())
                if action == "start_replay":
                    return self._send_json(jarvis_recorder.start_replay_buffer())
                if action == "save_replay":
                    return self._send_json(jarvis_recorder.save_replay())
                if action == "trim":
                    in_path = str(body.get("input_path") or "")
                    if not in_path or not is_path_within(in_path, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Input video must be inside uploads/ or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    return self._send_json(jarvis_recorder.trim_clip(
                        in_path,
                        float(body.get("start_sec", 0)),
                        float(body.get("end_sec", 10)),
                        reencode=bool(body.get("reencode", False)),
                    ))
                if action == "list_videos":
                    return self._send_json({"ok": True, "videos": jarvis_recorder.list_media_files()})
                if action == "auto_edit":
                    in_path = str(body.get("input_path") or "")
                    if not in_path or not is_path_within(in_path, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Input video must be inside recordings/, uploads/, or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    music_raw = str(body.get("music_path") or "").strip()
                    if music_raw and not is_path_within(music_raw, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Music file must be inside recordings/, uploads/, or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    start_raw = body.get("start_sec")
                    end_raw = body.get("end_sec")
                    return self._send_json(jarvis_recorder.auto_edit_clip(
                        input_path=in_path,
                        preset=str(body.get("preset") or "short"),
                        start_sec=float(start_raw) if start_raw not in (None, "") else None,
                        end_sec=float(end_raw) if end_raw not in (None, "") else None,
                        speed=float(body.get("speed", 1.0)),
                        fade_sec=float(body.get("fade_sec", 0.4)),
                        normalize_audio=bool(body.get("normalize_audio", True)),
                        color_boost=bool(body.get("color_boost", True)),
                        music_path=music_raw or None,
                        music_volume=float(body.get("music_volume", 0.2)),
                    ))
                if action == "detect_highlights":
                    import jarvis_highlight_editor
                    in_path = str(body.get("input_path") or "")
                    if not in_path or not is_path_within(in_path, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Input video must be inside recordings/, uploads/, or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    return self._send_json(jarvis_highlight_editor.detect_highlights(
                        video_path=in_path,
                        mode=str(body.get("mode") or "auto"),
                        max_clips=int(body.get("max_clips", 5)),
                        pre_pad=float(body.get("pre_pad", 3.0)),
                        post_pad=float(body.get("post_pad", 3.0)),
                        prompt_hint=str(body.get("prompt_hint") or ""),
                    ))
                if action == "auto_highlight":
                    import jarvis_highlight_editor
                    in_path = str(body.get("input_path") or "")
                    if not in_path or not is_path_within(in_path, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Input video must be inside recordings/, uploads/, or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    music_raw = str(body.get("music_path") or "").strip()
                    if music_raw and not is_path_within(music_raw, _allowed_media_roots()):
                        return self._send_json({"ok": False, "error": "Music file must be inside recordings/, uploads/, or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                    segs = body.get("segments") if isinstance(body.get("segments"), list) else None
                    return self._send_json(jarvis_highlight_editor.create_highlight_reel(
                        input_path=in_path,
                        mode=str(body.get("mode") or "auto"),
                        preset=str(body.get("preset") or "short"),
                        max_clips=int(body.get("max_clips", 5)),
                        pre_pad=float(body.get("pre_pad", 3.0)),
                        post_pad=float(body.get("post_pad", 3.0)),
                        color_boost=bool(body.get("color_boost", True)),
                        normalize_audio=bool(body.get("normalize_audio", True)),
                        burn_captions=bool(body.get("burn_captions", False)),
                        music_path=music_raw or None,
                        music_volume=float(body.get("music_volume", 0.18)),
                        prompt_hint=str(body.get("prompt_hint") or ""),
                        segments=segs,
                    ))
                if action == "edit_plan":
                    return self._send_json(jarvis_recorder.suggest_edit_plan(str(body.get("notes") or "")))
                return self._send_json(jarvis_recorder.get_status())

            if p == "/hud/youtube/draft":
                import jarvis_youtube
                vid_path = str(body.get("video_path") or "")
                if not vid_path or not is_path_within(vid_path, _allowed_media_roots()):
                    return self._send_json({"ok": False, "error": "Video file must be inside uploads/ or clips/ (or JARVIS_MEDIA_DIRS)."}, 403)
                return self._send_json(jarvis_youtube.create_draft(
                    video_path=vid_path,
                    topic_hint=str(body.get("topic_hint") or ""),
                    privacy=str(body.get("privacy") or "unlisted"),
                    category_id=str(body.get("category_id") or "20"),
                ))

            if p == "/hud/youtube/approve":
                import jarvis_youtube
                return self._send_json(jarvis_youtube.approve_and_upload(
                    draft_id=str(body.get("id") or ""),
                    approved=bool(body.get("approved", False)),
                    privacy_override=body.get("privacy_status"),
                ))

            if p == "/hud/youtube/reject":
                import jarvis_youtube
                return self._send_json(jarvis_youtube.reject_draft(str(body.get("id") or "")))

            return self._send_json({"ok": False, "error": f"Unknown POST route: {p}"}, 404)
        except ValueError as e:
            status = 413 if "exceeds" in str(e).lower() else 400
            return self._send_json({"ok": False, "error": str(e)}, status)
        except Exception as e:
            return self._send_json({"ok": False, "error": str(e)}, 500)


def start_background_watchers():
    # Prune stale uploads (>14 days) so uploads/ does not grow unbounded.
    try:
        removed = prune_old_files(UPLOADS_DIR, max_age_days=14.0)
        removed += prune_old_files(UPLOADS_DIR / "whatsapp_out", max_age_days=14.0)
        if removed:
            _log.info("Pruned %d stale upload(s).", removed)
    except Exception as exc:
        _log.debug("Upload cleanup skipped: %s", exc)

    for label, mod_name, fn_name in (
        ("audio watcher", "jarvis_audio", "start_auto_watcher"),
        ("OBS recorder watcher", "jarvis_recorder", "start_auto_watcher"),
        ("Telegram bot", "jarvis_notify", "start_telegram_bot"),
    ):
        try:
            mod = __import__(mod_name)
            getattr(mod, fn_name)()
        except Exception as exc:
            _log.warning("Failed to start %s: %s", label, exc)


def main():
    start_background_watchers()
    srv = ThreadingHTTPServer((HOST, PORT), UpgradesHandler)
    _log.info("Phase 1-4 companion server listening on http://%s:%d", HOST, PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        _log.info("Stopped.")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
