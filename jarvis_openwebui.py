"""Open WebUI (:3000) API client for Jarvis Hologram HUD.

Used as the primary LOCAL chat backend in jarvis_router.py (with automatic
fallback to raw llama :8080 if :3000 is offline), while leaving direct Gemini
and Claude API routing untouched.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

try:
    from jarvis_config import get_env
except Exception:
    import os
    def get_env(k: str, default: str = "") -> str:
        return os.environ.get(k, default)


DEFAULT_URL = "http://127.0.0.1:3000"


def get_base_url() -> str:
    return (get_env("OPENWEBUI_URL", DEFAULT_URL) or DEFAULT_URL).strip().rstrip("/")


def get_api_key() -> str:
    return (get_env("OPENWEBUI_API_KEY", "") or "").strip()


def _headers() -> Dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    key = get_api_key()
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def is_online(timeout: float = 0.6) -> bool:
    """Fast TCP check on OPENWEBUI_URL host:port."""
    parsed = urlparse(get_base_url())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def list_models(timeout: float = 4.0) -> Dict[str, Any]:
    """Fetch available model IDs from Open WebUI /api/models."""
    base = get_base_url()
    if not is_online():
        return {"ok": False, "online": False, "models": [], "error": f"Open WebUI offline at {base}"}

    req = urllib.request.Request(f"{base}/api/models", headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        raw_list = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        models: List[str] = []
        for item in raw_list or []:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("model") or item.get("name")
                if mid:
                    models.append(str(mid))
            elif isinstance(item, str):
                models.append(item)
        return {"ok": True, "online": True, "url": base, "models": models}
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        hint = "Set OPENWEBUI_API_KEY in .env (Open WebUI -> Settings -> Account -> API Keys)." if e.code in (401, 403) else ""
        return {"ok": False, "online": True, "url": base, "models": [], "status": e.code, "error": f"HTTP {e.code} {hint} {body}".strip()}
    except Exception as e:
        return {"ok": False, "online": True, "url": base, "models": [], "error": str(e)}


def resolve_model(explicit_model: str = "") -> str:
    """Pick explicit model, else OPENWEBUI_MODEL from .env, else first live model from /api/models."""
    m = (explicit_model or get_env("OPENWEBUI_MODEL", "") or "").strip()
    if m:
        return m
    info = list_models()
    if info.get("ok") and info.get("models"):
        return info["models"][0]
    return ""


def ask_openwebui(
    prompt: str = "",
    system_prompt: str = "",
    history: Optional[List[Dict[str, str]]] = None,
    messages: Optional[List[Dict[str, str]]] = None,
    model: str = "",
    timeout: float = 90.0,
) -> Dict[str, Any]:
    """Send a chat completion request to Open WebUI (:3000/api/chat/completions)."""
    base = get_base_url()
    if not is_online():
        return {"ok": False, "provider": "openwebui", "error": f"Open WebUI is offline at {base}"}

    chosen_model = resolve_model(model)
    if not chosen_model:
        return {
            "ok": False,
            "provider": "openwebui",
            "error": "No Open WebUI model resolved. Set OPENWEBUI_API_KEY (if auth is enabled) or OPENWEBUI_MODEL in .env.",
        }

    msg_list: List[Dict[str, str]] = []
    if messages:
        msg_list = [dict(m) for m in messages if isinstance(m, dict)]
    else:
        if system_prompt:
            msg_list.append({"role": "system", "content": system_prompt})
        if history:
            for h in history:
                if isinstance(h, dict) and h.get("role") and h.get("content") is not None:
                    msg_list.append({"role": str(h["role"]), "content": str(h["content"])})
        if prompt:
            msg_list.append({"role": "user", "content": prompt})

    payload = {
        "model": chosen_model,
        "messages": msg_list,
        "stream": False,
    }
    req = urllib.request.Request(
        f"{base}/api/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        text = ""
        if choices:
            msg = choices[0].get("message") or {}
            text = (msg.get("content") or choices[0].get("text") or "").strip()
        if not text:
            return {"ok": False, "provider": "openwebui", "model": chosen_model, "error": "Empty response from Open WebUI"}
        return {
            "ok": True,
            "provider": f"openwebui:{chosen_model}",
            "model": chosen_model,
            "answer": text,
            "reply": text,
            "text": text,
        }
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:260]
        except Exception:
            pass
        hint = " (Check OPENWEBUI_API_KEY in .env)" if e.code in (401, 403) else ""
        return {"ok": False, "provider": "openwebui", "model": chosen_model, "error": f"Open WebUI HTTP {e.code}{hint}: {body}"}
    except Exception as e:
        return {"ok": False, "provider": "openwebui", "model": chosen_model, "error": str(e)}


def status() -> Dict[str, Any]:
    info = list_models(timeout=3.0)
    return {
        "ok": bool(info.get("ok")),
        "online": bool(info.get("online")),
        "url": get_base_url(),
        "api_key_set": bool(get_api_key()),
        "configured_model": get_env("OPENWEBUI_MODEL", "").strip(),
        "active_model": (get_env("OPENWEBUI_MODEL", "").strip() or (info["models"][0] if info.get("models") else "")),
        "models": info.get("models", [])[:20],
        "error": info.get("error", ""),
    }
