"""Phase 4 (#15): Approval-gated YouTube Data API v3 manager.

Pipeline:
1. `create_draft(video_path, topic_hint)` -> checks file health (ffprobe if present),
   SHA-256 duplicate guard, drafts title/description/tags via jarvis_router, saves
   with status `PENDING_APPROVAL` in `logs/youtube_queue.json`.
2. User reviews inside Hologram HUD (YT Queue drawer) or Telegram.
3. ONLY `approve_and_upload(draft_id, privacy='unlisted')` runs `youtube.videos().insert(...)`
   using resumable `MediaFileUpload(chunksize=-1, resumable=True)` with retry backoff.

Quota note: Google reduced videos.insert cost from ~1,600 to ~100 units (Dec 2025),
and since June 2026 uploads use a dedicated bucket — check Google Cloud Console quota page.
"""
from __future__ import annotations

import hashlib
import json
import random
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from jarvis_config import JARVIS_DIR, LOGS_DIR, get_env
from jarvis_google_auth import get_google_service
from jarvis_utils import atomic_write_text, extract_json_object, get_logger

QUEUE_PATH = LOGS_DIR / "youtube_queue.json"
TOKEN_PATH = JARVIS_DIR / "youtube_token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
_QUEUE_LOCK = threading.Lock()
_log = get_logger("JarvisYouTube")


def _load_queue() -> List[dict]:
    if not QUEUE_PATH.exists():
        return []
    try:
        data = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        _log.warning("Failed reading YouTube queue: %s", exc)
        return []


def _save_queue(items: List[dict]) -> None:
    atomic_write_text(QUEUE_PATH, json.dumps(items, indent=2))


def _file_sha256(path: Path, sample_bytes: int = 8 * 1024 * 1024) -> str:
    """Fingerprint a video using its size plus head and tail chunks (fast & collision-resistant)."""
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(f"size:{size}:".encode("ascii"))
    with open(path, "rb") as f:
        head = f.read(sample_bytes)
        h.update(head)
        if size > sample_bytes:
            f.seek(max(sample_bytes, size - sample_bytes))
            h.update(f.read(sample_bytes))
    return h.hexdigest()[:24]


def _probe_video(path: Path) -> dict:
    if not shutil.which("ffprobe"):
        return {"probed": False, "note": "ffprobe not installed; skipping codec/duration check."}
    try:
        cmd = [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ]
        out = subprocess.check_output(cmd, timeout=15).decode("utf-8", "ignore")
        info = json.loads(out)
        dur = float((info.get("format") or {}).get("duration") or 0)
        v_stream = next((s for s in (info.get("streams") or []) if s.get("codec_type") == "video"), {})
        return {
            "probed": True,
            "duration_sec": round(dur, 1),
            "width": v_stream.get("width"),
            "height": v_stream.get("height"),
            "codec": v_stream.get("codec_name"),
        }
    except Exception as e:
        return {"probed": False, "error": str(e)}


def list_queue() -> List[dict]:
    with _QUEUE_LOCK:
        return _load_queue()


def create_draft(
    video_path: str,
    topic_hint: str = "",
    privacy: str = "unlisted",
    category_id: str = "20",  # 20 = Gaming, 22 = People & Blogs, 28 = Science & Tech
    use_ai_metadata: bool = True,
) -> dict:
    """Queue a video as PENDING_APPROVAL with safety checks & drafted metadata."""
    p = Path(video_path)
    if not p.exists():
        return {"ok": False, "error": f"Video file not found: {video_path}"}

    fp = _file_sha256(p)
    with _QUEUE_LOCK:
        queue = _load_queue()
        if any(item.get("fingerprint") == fp and item.get("status") == "UPLOADED" for item in queue):
            return {"ok": False, "error": "Duplicate upload blocked: this file fingerprint was already uploaded."}

    probe = _probe_video(p)
    title = p.stem.replace("_", " ").replace("-", " ").title()[:95]
    description = topic_hint or f"Uploaded via Jarvis Studio ({title})."
    tags: List[str] = []

    if use_ai_metadata and topic_hint:
        try:
            import jarvis_router
            prompt = (
                "Draft YouTube upload metadata as strict JSON only with keys "
                '{"title": "...", "description": "...", "tags": ["..."]}. '
                f"Video filename: {p.name}. Topic/notes: {topic_hint}. "
                "Keep title <= 90 chars, punchy & accurate. Include 5-10 relevant tags."
            )
            r = jarvis_router.route_query(prompt, provider="auto", skip_commands=True)
            parsed = extract_json_object(r.get("reply") or "")
            if parsed:
                title = str(parsed.get("title") or title)[:95]
                description = str(parsed.get("description") or description)[:4500]
                if isinstance(parsed.get("tags"), list):
                    tags = [str(t)[:30] for t in parsed["tags"][:15]]
        except Exception as exc:
            _log.debug("AI metadata drafting skipped: %s", exc)

    checklist = {
        "file_exists": True,
        "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
        "duplicate_free": True,
        "has_title": bool(title),
        "privacy_safe_default": privacy in ("unlisted", "private"),
        "duration_ok": (probe.get("duration_sec", 5) >= 3) if probe.get("probed") else None,
    }

    draft = {
        "id": uuid.uuid4().hex[:8],
        "status": "PENDING_APPROVAL",
        "video_path": str(p.resolve()),
        "fingerprint": fp,
        "title": title,
        "description": description,
        "tags": tags,
        "category_id": str(category_id),
        "privacy_status": privacy if privacy in ("private", "unlisted", "public") else "unlisted",
        "probe": probe,
        "checklist": checklist,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "video_id": None,
        "youtube_url": None,
    }
    with _QUEUE_LOCK:
        queue = _load_queue()
        queue.insert(0, draft)
        _save_queue(queue)

    try:
        import jarvis_notify
        jarvis_notify.send_alert(
            "YouTube Draft Ready",
            f"Draft {draft['id']} awaiting approval:\nTitle: {title}\nPrivacy: {draft['privacy_status']}",
        )
    except Exception as exc:
        _log.debug("Notification skipped: %s", exc)

    return {"ok": True, "draft": draft}


def update_draft(draft_id: str, **fields) -> dict:
    with _QUEUE_LOCK:
        queue = _load_queue()
        for item in queue:
            if item.get("id") == draft_id:
                if item.get("status") == "UPLOADED":
                    return {"ok": False, "error": "Cannot modify an already uploaded item."}
                for k in ("title", "description", "tags", "privacy_status", "category_id"):
                    if k in fields and fields[k] is not None:
                        item[k] = fields[k]
                _save_queue(queue)
                return {"ok": True, "draft": item}
    return {"ok": False, "error": f"Draft '{draft_id}' not found."}


def reject_draft(draft_id: str) -> dict:
    with _QUEUE_LOCK:
        queue = _load_queue()
        for item in queue:
            if item.get("id") == draft_id:
                item["status"] = "REJECTED"
                _save_queue(queue)
                return {"ok": True, "draft": item}
    return {"ok": False, "error": f"Draft '{draft_id}' not found."}


def _get_youtube_service(allow_interactive: bool = False):
    secrets_file = Path(get_env("YOUTUBE_CLIENT_SECRETS", str(JARVIS_DIR / "client_secret_youtube.json")))
    return get_google_service(
        "youtube",
        "v3",
        token_path=TOKEN_PATH,
        scopes=SCOPES,
        client_secrets_path=secrets_file,
        allow_interactive=allow_interactive,
    )


def approve_and_upload(draft_id: str, approved: bool = False, privacy_override: Optional[str] = None) -> dict:
    """Strictly requires approved=True before calling YouTube Data API v3 videos.insert."""
    if not approved:
        return {"ok": False, "error": "Upload blocked: explicit approved=True confirmation is required."}

    with _QUEUE_LOCK:
        queue = _load_queue()
        draft = next((x for x in queue if x.get("id") == draft_id), None)
        if not draft:
            return {"ok": False, "error": f"Draft '{draft_id}' not found."}
        if draft.get("status") == "UPLOADED":
            return {"ok": True, "already_uploaded": True, "draft": draft}
        if draft.get("status") == "REJECTED":
            return {"ok": False, "error": "Draft was rejected. Create a new draft to upload."}

    video_path = Path(draft["video_path"])
    if not video_path.exists():
        return {"ok": False, "error": f"Video missing: {video_path}"}

    privacy = privacy_override or draft.get("privacy_status", "unlisted")
    if privacy not in ("private", "unlisted", "public"):
        privacy = "unlisted"

    try:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        youtube = _get_youtube_service(allow_interactive=False)
        body = {
            "snippet": {
                "title": draft["title"][:100],
                "description": draft.get("description", ""),
                "tags": draft.get("tags", []),
                "categoryId": str(draft.get("category_id", "20")),
            },
            "status": {
                "privacyStatus": privacy,
            },
        }
        request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=MediaFileUpload(str(video_path), chunksize=UPLOAD_CHUNK_BYTES, resumable=True),
        )

        response = None
        retry = 0
        while response is None:
            try:
                _status, response = request.next_chunk()
            except HttpError as e:
                if e.resp.status in (500, 502, 503, 504) and retry < 5:
                    retry += 1
                    time.sleep(random.uniform(1, 2 ** retry))
                    continue
                raise

        vid_id = response.get("id")
        with _QUEUE_LOCK:
            queue = _load_queue()
            target = next((x for x in queue if x.get("id") == draft_id), None)
            if target is not None:
                target["status"] = "UPLOADED"
                target["privacy_status"] = privacy
                target["video_id"] = vid_id
                target["youtube_url"] = f"https://youtu.be/{vid_id}" if vid_id else None
                target["uploaded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _save_queue(queue)
                draft = target

        try:
            import jarvis_notify
            jarvis_notify.send_alert("YouTube Upload Complete", f"{draft['title']}\n{draft['youtube_url']}")
        except Exception as exc:
            _log.debug("Notification skipped: %s", exc)
        return {"ok": True, "draft": draft}
    except ImportError:
        return {"ok": False, "error": "Missing deps. Run: pip install google-api-python-client google-auth-oauthlib google-auth-httplib2"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
