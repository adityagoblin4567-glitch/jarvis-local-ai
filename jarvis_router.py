"""Phase 2 (#14): Grounded hybrid AI router (Local llama + Gemini + Claude).

Uses verified Dec 2026 SDK APIs:
- Local llama: OpenAI-compatible HTTP (`http://127.0.0.1:8080/v1/chat/completions` or via :8095)
- Gemini (`google-genai>=3.2.0`): `client.interactions.create(model=..., input=..., tools=[{"type": "google_search"}])`
- Claude (`anthropic>=2.0`, API version `2026-10-21`): `client.messages.create(...)`
  (NOTE: temperature/top_p/top_k removed in Claude API 2026-10-21 — omitted cleanly!)
"""
from __future__ import annotations

import jarvis_security

import base64
import json
import mimetypes
import re
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from jarvis_config import get_env

CLOUD_WEB_KEYWORDS = (
    "latest", "today", "news", "price", "current", "search the web",
    "google search", "grounded", "deep research", "2026", "weather",
    "who won", "stock", "release date", "changelog", "docs",
)

CLAUDE_HEAVY_KEYWORDS = (
    "refactor", "video edit", "ffmpeg script", "edit plan", "architecture",
    "debug this", "write a full", "review code", "complex derivation",
)


def classify_provider(prompt: str, requested: str = "auto", has_image: bool = False) -> Tuple[str, str]:
    """Return (provider, reason): 'local' | 'gemini' | 'claude'."""
    req = (requested or "auto").strip().lower()
    if req in ("local", "gemini", "claude"):
        return req, f"explicit:{req}"

    low = (prompt or "").strip().lower()
    if low.startswith("@gemini"):
        return "gemini", "prefix:@gemini"
    if low.startswith("@claude"):
        return "claude", "prefix:@claude"
    if low.startswith("@local"):
        return "local", "prefix:@local"

    has_gemini_key = bool(get_env("GEMINI_API_KEY") or get_env("GOOGLE_API_KEY"))
    has_claude_key = bool(get_env("ANTHROPIC_API_KEY"))

    if has_image:
        if has_gemini_key:
            return "gemini", "image_input"
        if has_claude_key:
            return "claude", "image_input"
        return "local", "image_no_cloud_key"

    if has_gemini_key and any(k in low for k in CLOUD_WEB_KEYWORDS):
        return "gemini", "grounded_web_research"

    if has_claude_key and any(k in low for k in CLAUDE_HEAVY_KEYWORDS):
        return "claude", "heavy_coding_or_edit_plan"

    return "local", "default_private_local"


def _strip_prefix(prompt: str) -> str:
    return re.sub(r"^@(gemini|claude|local)\s+", "", prompt.strip(), flags=re.IGNORECASE)


def _http_post_json(url: str, payload: dict, timeout: float = 120.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json",
                 **(jarvis_security.auth_headers() if re.match(r"http://(127\.0\.0\.1|localhost):809[56]/", url) else {})}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_local(prompt: str, system: str = "", messages: Optional[List[dict]] = None) -> dict:
    # OPENWEBUI_LOCAL_HOOK_V1: Prefer Open WebUI (:3000) for local queries; fallback to llama (:8080)
    try:
        import jarvis_openwebui as _j_owui
        if _j_owui.is_online():
            _ow = _j_owui.ask_openwebui(messages=messages)
            if _ow.get('ok') and _ow.get('answer'):
                return {
                    'ok': True,
                    'provider': _ow.get('provider', 'openwebui'),
                    'model': _ow.get('model', ''),
                    'answer': _ow['answer'],
                    'reply': _ow['answer'],
                    'text': _ow['answer'],
                    'sources': [],
                }
    except Exception:
        pass
    api_base = get_env("JARVIS_API_BASE", "http://127.0.0.1:8095").rstrip("/")
    llama_base = get_env("LLAMA_API_BASE", "http://127.0.0.1:8080").rstrip("/")
    msg_list = list(messages or [])
    if not msg_list:
        if system:
            msg_list.append({"role": "system", "content": system})
        msg_list.append({"role": "user", "content": prompt})

    last_err = None
    for endpoint, model_name in (
        (f"{api_base}/v1/chat/completions", "jarvis-local"),
        (f"{llama_base}/v1/chat/completions", "local"),
    ):
        try:
            res = _http_post_json(
                endpoint,
                {"model": model_name, "stream": False, "messages": msg_list},
                timeout=180.0,
            )
            text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            return {"ok": True, "provider": "local", "model": model_name, "reply": text, "citations": []}
        except Exception as e:
            last_err = e
    return {"ok": False, "provider": "local", "error": f"Local Jarvis/llama unreachable: {last_err}"}


def _extract_gemini_citations(interaction) -> List[dict]:
    citations: List[dict] = []
    seen = set()
    for step in getattr(interaction, "steps", None) or []:
        if getattr(step, "type", None) != "model_output":
            continue
        for block in getattr(step, "content", None) or []:
            for ann in getattr(block, "annotations", None) or []:
                url = getattr(ann, "url", None) or (ann.get("url") if isinstance(ann, dict) else None)
                title = getattr(ann, "title", None) or (ann.get("title") if isinstance(ann, dict) else "")
                if url and url not in seen:
                    seen.add(url)
                    citations.append({"title": title or url, "url": url})
    return citations


def _call_gemini(
    prompt: str,
    system: str = "",
    use_search: bool = True,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/png",
) -> dict:
    api_key = get_env("GEMINI_API_KEY") or get_env("GOOGLE_API_KEY")
    if not api_key:
        return {"ok": False, "provider": "gemini", "error": "Set GEMINI_API_KEY in .env first."}

    model = get_env("GEMINI_MODEL", "gemini-helium")
    try:
        from google import genai
        client = genai.Client(api_key=api_key)

        if image_bytes:
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            inp = [
                {"type": "text", "text": prompt or "Analyze this image carefully."},
                {"type": "image", "data": b64, "mime_type": image_mime},
            ]
        else:
            inp = prompt

        kwargs = {"model": model, "input": inp}
        if system:
            kwargs["system_instruction"] = system
        if use_search:
            kwargs["tools"] = [{"type": "google_search"}]

        interaction = client.interactions.create(**kwargs)
        reply = getattr(interaction, "output_text", None) or ""
        citations = _extract_gemini_citations(interaction)
        return {
            "ok": True,
            "provider": "gemini",
            "model": model,
            "grounded": bool(use_search),
            "reply": reply,
            "citations": citations,
        }
    except ImportError:
        return {"ok": False, "provider": "gemini", "error": 'Missing SDK. Run: pip install -U "google-genai>=3.2.0"'}
    except Exception as e:
        return {"ok": False, "provider": "gemini", "error": str(e)}


def _call_claude(
    prompt: str,
    system: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/png",
) -> dict:
    api_key = get_env("ANTHROPIC_API_KEY")
    if not api_key:
        return {"ok": False, "provider": "claude", "error": "Set ANTHROPIC_API_KEY in .env first."}

    model = get_env("CLAUDE_MODEL", "claude-sonnet-5-6")
    try:
        from anthropic import Anthropic
        client = Anthropic(api_key=api_key)

        if image_bytes:
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            content = [
                {"type": "image", "source": {"type": "base64", "media_type": image_mime, "data": b64}},
                {"type": "text", "text": prompt or "Analyze this image carefully."},
            ]
        else:
            content = prompt

        # IMPORTANT: No temperature/top_p/top_k (removed in Claude API 2026-10-21 / anthropic v2+)
        kwargs = {
            "model": model,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": content}],
        }
        if system:
            kwargs["system"] = system

        msg = client.messages.create(**kwargs)
        parts = [b.text for b in getattr(msg, "content", []) if getattr(b, "type", "") == "text"]
        return {
            "ok": True,
            "provider": "claude",
            "model": model,
            "reply": "\n".join(parts).strip(),
            "citations": [],
        }
    except ImportError:
        return {"ok": False, "provider": "claude", "error": "Missing SDK. Run: pip install -U anthropic"}
    except Exception as e:
        return {"ok": False, "provider": "claude", "error": str(e)}


def route_query(
    prompt: str,
    provider: str = "auto",
    system: str = "",
    use_search: bool = True,
    image_path: Optional[str] = None,
    image_bytes: Optional[bytes] = None,
    image_mime: Optional[str] = None,
    messages: Optional[List[dict]] = None,
    fallback_local: bool = True,
) -> dict:
    """Route a text or image prompt to Local llama, Gemini (Search Grounded), or Claude."""
    # JARVIS_CMD_ROUTER_V1: Execute direct desktop commands before LLM routing
    try:
        import jarvis_commands as _j_cmd
        _cr = _j_cmd.try_execute(str(prompt or ''), provider=str(provider or 'auto'))
        if _cr.get('handled'):
            return _cr
    except Exception:
        pass
    clean_prompt = _strip_prefix(prompt or "")

    if image_path and not image_bytes:
        p = Path(image_path)
        if p.exists():
            image_bytes = p.read_bytes()
            image_mime = image_mime or (mimetypes.guess_type(str(p))[0] or "image/png")

    chosen, reason = classify_provider(prompt or "", requested=provider, has_image=bool(image_bytes))
    sys_msg = system or "You are Jarvis, a concise, analytical desktop AI assistant."

    if chosen == "gemini":
        res = _call_gemini(clean_prompt, system=sys_msg, use_search=use_search,
                           image_bytes=image_bytes, image_mime=image_mime or "image/png")
    elif chosen == "claude":
        res = _call_claude(clean_prompt, system=sys_msg,
                           image_bytes=image_bytes, image_mime=image_mime or "image/png")
    else:
        res = _call_local(clean_prompt, system=sys_msg, messages=messages)

    if not res.get("ok") and chosen != "local" and fallback_local and not image_bytes:
        fb = _call_local(clean_prompt, system=sys_msg, messages=messages)
        if fb.get("ok"):
            fb["note"] = f"Fell back from {chosen} ({res.get('error')})"
            fb["route_reason"] = reason
            return fb

    res["route_reason"] = reason
    if res.get("citations"):
        c_lines = "\n".join(f"- [{c['title']}]({c['url']})" for c in res["citations"][:8])
        res["reply_with_citations"] = f"{res.get('reply', '').rstrip()}\n\n**Sources:**\n{c_lines}"
    else:
        res["reply_with_citations"] = res.get("reply", "")
    return res
# === JARVIS_ROUTER_COMPAT_V1: Legacy imports kept for jarvis_brain.py ===
def enrich_with_clipboard_context(text: str, *args, **kwargs) -> str:
    return text

def plan_natural_intent(text: str, *args, **kwargs):
    return None

def dispatch_single_intent(*args, **kwargs):
    return None

def execute_chained_steps(*args, **kwargs):
    return None
