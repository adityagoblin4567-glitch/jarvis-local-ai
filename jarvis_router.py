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
    "latest news", "today's news", "breaking news", "search the web",
    "google search", "grounded", "deep research", "weather",
    "who won", "stock price", "release date", "changelog",
)

CLAUDE_HEAVY_KEYWORDS = (
    "refactor", "video edit", "ffmpeg script", "edit plan", "architecture",
    "debug this", "review code", "complex derivation",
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


def _format_history_prompt(prompt: str, messages: Optional[List[dict]]) -> str:
    if not messages or len(messages) <= 1:
        return prompt
    lines = []
    for m in messages[-8:-1]:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            txt = str(m.get("content") or "").strip()
            if txt:
                lines.append(f"{m['role'].capitalize()}: {txt}")
    if not lines:
        return prompt
    return "Conversation context:\n" + "\n".join(lines) + f"\n\nLatest request: {prompt}"


def _http_post_json(url: str, payload: dict, timeout: float = 120.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            **(jarvis_security.auth_headers() if re.match(r"http://(127\.0\.0\.1|localhost):809[56]/", url) else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_local(prompt: str, system: str = "", messages: Optional[List[dict]] = None) -> dict:
    # Prefer Open WebUI (:3000) only when configured to a non-self model to prevent recursion into :8095
    try:
        import jarvis_openwebui as owui
        configured_model = get_env("OPENWEBUI_MODEL", "").strip()
        if configured_model and configured_model != "jarvis-local" and owui.is_online():
            ow = owui.ask_openwebui(
                prompt=prompt,
                system_prompt=system,
                messages=messages,
                model=configured_model,
            )
            if ow.get("ok") and ow.get("reply"):
                return {
                    "ok": True,
                    "provider": ow.get("provider", "openwebui"),
                    "model": ow.get("model", configured_model),
                    "reply": ow["reply"],
                    "citations": [],
                }
    except Exception:
        pass

    api_base = get_env("JARVIS_API_BASE", "http://127.0.0.1:8095").rstrip("/")
    llama_base = get_env("LLAMA_API_BASE", "http://127.0.0.1:8080").rstrip("/")
    local_model = get_env("LLAMA_MODEL", "").strip() or "local"
    msg_list = list(messages or [])
    if not msg_list:
        if system:
            msg_list.append({"role": "system", "content": system})
        msg_list.append({"role": "user", "content": prompt})

    last_err = None
    for endpoint, model_name in (
        (f"{api_base}/v1/chat/completions", "jarvis-local"),
        (f"{llama_base}/v1/chat/completions", local_model),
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
    return {"ok": False, "provider": "local", "error": f"Local Jarvis/llama unreachable: {last_err}", "citations": []}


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
    messages: Optional[List[dict]] = None,
) -> dict:
    api_key = get_env("GEMINI_API_KEY") or get_env("GOOGLE_API_KEY")
    if not api_key:
        return {"ok": False, "provider": "gemini", "error": "Set GEMINI_API_KEY in .env first.", "citations": []}

    model = get_env("GEMINI_MODEL", "gemini-helium")
    full_prompt = _format_history_prompt(prompt, messages)
    try:
        from google import genai
        client = genai.Client(api_key=api_key)

        if image_bytes:
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            inp = [
                {"type": "text", "text": full_prompt or "Analyze this image carefully."},
                {"type": "image", "data": b64, "mime_type": image_mime},
            ]
        else:
            inp = full_prompt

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
        return {"ok": False, "provider": "gemini", "error": 'Missing SDK. Run: pip install -U "google-genai>=3.2.0"', "citations": []}
    except Exception as e:
        return {"ok": False, "provider": "gemini", "error": str(e), "citations": []}


def _call_claude(
    prompt: str,
    system: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/png",
    messages: Optional[List[dict]] = None,
) -> dict:
    api_key = get_env("ANTHROPIC_API_KEY")
    if not api_key:
        return {"ok": False, "provider": "claude", "error": "Set ANTHROPIC_API_KEY in .env first.", "citations": []}

    model = get_env("CLAUDE_MODEL", "claude-sonnet-5-6")
    try:
        from anthropic import Anthropic
        client = Anthropic(api_key=api_key)

        claude_msgs = []
        if messages:
            for m in messages[-8:]:
                if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
                    claude_msgs.append({"role": m["role"], "content": str(m.get("content") or "")})

        if image_bytes:
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            content = [
                {"type": "image", "source": {"type": "base64", "media_type": image_mime, "data": b64}},
                {"type": "text", "text": prompt or "Analyze this image carefully."},
            ]
            claude_msgs = [*claude_msgs[:-1], {"role": "user", "content": content}] if claude_msgs else [{"role": "user", "content": content}]
        elif not claude_msgs:
            claude_msgs = [{"role": "user", "content": prompt}]

        # IMPORTANT: No temperature/top_p/top_k (removed in Claude API 2026-10-21 / anthropic v2+)
        kwargs = {
            "model": model,
            "max_tokens": 4096,
            "messages": claude_msgs,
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
        return {"ok": False, "provider": "claude", "error": "Missing SDK. Run: pip install -U anthropic", "citations": []}
    except Exception as e:
        return {"ok": False, "provider": "claude", "error": str(e), "citations": []}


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
    skip_commands: bool = False,
) -> dict:
    """Route a text or image prompt to Local llama, Gemini (Search Grounded), or Claude."""
    if not skip_commands:
        try:
            import jarvis_commands
            cmd_res = jarvis_commands.try_execute(str(prompt or ""), provider=str(provider or "auto"))
            if cmd_res.get("handled"):
                return cmd_res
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
        res = _call_gemini(
            clean_prompt,
            system=sys_msg,
            use_search=use_search,
            image_bytes=image_bytes,
            image_mime=image_mime or "image/png",
            messages=messages,
        )
    elif chosen == "claude":
        res = _call_claude(
            clean_prompt,
            system=sys_msg,
            image_bytes=image_bytes,
            image_mime=image_mime or "image/png",
            messages=messages,
        )
    else:
        res = _call_local(clean_prompt, system=sys_msg, messages=messages)

    if not res.get("ok") and chosen != "local" and fallback_local and not image_bytes:
        fb = _call_local(clean_prompt, system=sys_msg, messages=messages)
        if fb.get("ok"):
            fb["note"] = f"Fell back from {chosen} ({res.get('error')})"
            fb["route_reason"] = reason
            fb["reply_with_citations"] = fb.get("reply", "")
            return fb

    res["route_reason"] = reason
    if res.get("citations"):
        c_lines = "\n".join(f"- [{c['title']}]({c['url']})" for c in res["citations"][:8])
        res["reply_with_citations"] = f"{res.get('reply', '').rstrip()}\n\n**Sources:**\n{c_lines}"
    elif res.get("ok"):
        res["reply_with_citations"] = res.get("reply", "")
    return res
