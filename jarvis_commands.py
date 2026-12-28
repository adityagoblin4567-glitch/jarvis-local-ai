"""Natural Command Router for Idus Hologram Ask Bar.

Supports:
- WhatsApp media & live screenshots: videos, PDFs, images, documents, and live screen capture
- WhatsApp text messages (auto-send or draft)
- WhatsApp voice & video calls
- Master & per-app volume, workspace macros, 3D Lab, daily briefing, OBS recording, brightness/ring light

Non-command AI questions and explicit @gemini / @claude / @local overrides return {"handled": False}.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

_LAST_EXEC: Dict[str, Any] = {"key": "", "ts": 0.0, "result": None}

_EXT_TO_KIND = {
    ".pdf": "pdf",
    ".mp4": "video", ".mkv": "video", ".mov": "video", ".avi": "video", ".webm": "video",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image",
    ".docx": "document", ".doc": "document", ".pptx": "document", ".xlsx": "document", ".txt": "document", ".zip": "document",
}


def _strip_wake_prefix(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^(?:(?:hey|ok|okay|wake\s+up|open|hello)\s+idus|idus|please|can\s+you|could\s+you|bro)\b[\s,:-]*", "", t, flags=re.I)
    t = re.sub(r"^(?:please|just)\b[\s,:-]*", "", t, flags=re.I)
    return t.strip()


def _clean_contact(raw: str) -> str:
    c = (raw or "").strip().strip("\"'.,!?")
    c = re.sub(r"\b(?:on\s+whatsapp|via\s+whatsapp|in\s+whatsapp|whatsapp)\b", "", c, flags=re.I).strip()
    c = re.sub(r"^(?:to|my)\s+", "", c, flags=re.I).strip()
    return c.strip("\"'.,!? ")


def _clean_msg(raw: str) -> str:
    m = (raw or "").strip()
    m = re.sub(r"^(?:that|saying|say|with\s+caption|caption|:|-)\s+", "", m, flags=re.I).strip()
    if len(m) >= 2 and ((m[0] == '"' and m[-1] == '"') or (m[0] == "'" and m[-1] == "'")):
        m = m[1:-1].strip()
    return m


def _is_question_not_command(low: str) -> bool:
    if re.match(
        r"^(?:how\s+(?:do|to|can)|what\s+(?:is|are|does)|why\s+(?:is|does|do)|"
        r"should\s+i|can\s+i|where\s+is|when\s+is|remind\s+me\s+to|"
        r"explain|write\s+(?:a\s+)?(?:code|script|program)|compare|define)\b",
        low,
    ):
        if re.search(r"\b(calendar|schedule|classes|briefing|emails?|inbox|events?)\b", low):
            return False
        return True
    return False


def _default_auto_send() -> bool:
    from jarvis_config import get_bool
    return get_bool("JARVIS_AUTO_SEND_WHATSAPP", False)


def _fmt_phone(raw_phone: str) -> str:
    p = (raw_phone or "").strip()
    if not p:
        return ""
    return p if p.startswith("+") else f"+{p}"


def _extract_auto_send(text: str) -> tuple[str, bool]:
    """Strip explicit draft/preview prefix and decide auto_send without scanning message bodies."""
    t = text.strip()
    if re.match(r"^(?:draft|preview|don'?t\s+send|do\s+not\s+send)\b", t, flags=re.I):
        t = re.sub(r"^(?:draft\s+(?:a\s+)?|preview\s+|don'?t\s+send\s+|do\s+not\s+send\s+)", "", t, flags=re.I).strip()
        return t, False
    if re.search(r"\b(?:as\s+a?\s*draft|don'?t\s+auto[\s-]?send)\s*[.!?]*$", t, flags=re.I):
        t = re.sub(r"\s+\b(?:as\s+a?\s*draft|don'?t\s+auto[\s-]?send)\s*[.!?]*$", "", t, flags=re.I).strip()
        return t, False
    return t, _default_auto_send()


def _extract_caption(text: str) -> tuple[str, str]:
    """Split optional trailing 'saying ...' / 'with caption ...' from a media command."""
    m = re.search(r"\s+(?:saying|with\s+caption|caption)\s+(.+)$", text, flags=re.I)
    if m:
        return text[:m.start()].strip(), _clean_msg(m.group(1))
    return text, ""


def parse_whatsapp_media(text: str) -> Optional[Dict[str, Any]]:
    """Parse WhatsApp video / PDF / image / document / live screenshot commands."""
    t = _strip_wake_prefix(text)
    t_work, auto_send = _extract_auto_send(t)
    t_work, caption = _extract_caption(t_work)
    low_w = t_work.lower()

    # 0. Staged ("+ PICK FILE") File:
    m_staged = re.match(
        r"^(?:send|share|forward|whatsapp)\s+(?:the\s+|my\s+)?(this|it|that|this\s+(?:file|pdf|video|clip|image|photo|pic|picture|document|doc|attachment|one)|that\s+(?:file|pdf|video|image|photo|document|doc)|(?:selected|picked|chosen|attached|uploaded)\s+(?:file|pdf|video|image|photo|document|doc|one))\s+(?:to|with)\s+(.+?)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*$",
        t_work, flags=re.I,
    )
    if m_staged:
        contact = _clean_contact(m_staged.group(2))
        if contact:
            return {
                "contact": contact,
                "use_staged": True,
                "take_screenshot": False,
                "file_query": "",
                "media_kind": "any",
                "caption": caption,
                "auto_send": auto_send,
            }

    if re.fullmatch(
        r"(?:send|share)\s+(?:the\s+|my\s+)?(?:this|it|this\s+file|selected\s+file|picked\s+file)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*",
        low_w,
    ):
        return {"incomplete": True, "sample": t_work, "use_staged": True}

    # A. Live Screenshot
    m_scr = re.match(
        r"^(?:take\s+(?:a\s+)?screenshot\s+(?:and\s+)?(?:send|share)(?:\s+it)?\s+to|screenshot\s+(?:and\s+)?(?:send|share)(?:\s+it)?\s+to|(?:send|share)\s+(?:a\s+|my\s+)?(?:live\s+)?(?:screenshot|screen\s*shot|screen)\s+to)\s+(.+?)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*$",
        t_work, flags=re.I,
    )
    if m_scr:
        contact = _clean_contact(m_scr.group(1))
        if contact:
            return {
                "contact": contact,
                "take_screenshot": True,
                "file_query": "",
                "media_kind": "screenshot",
                "caption": caption,
                "auto_send": auto_send,
            }

    # B. Explicit local file path or filename with extension (e.g. "send notes.pdf to rahul on whatsapp")
    m_ext = re.match(
        r"^(?:send|share|whatsapp)\s+(?:the\s+|my\s+|file\s+|pdf\s+|video\s+|image\s+)?(.+?\.(?:pdf|mp4|mkv|mov|avi|webm|png|jpg|jpeg|webp|gif|docx|doc|pptx|xlsx|txt|csv|zip))\s+to\s+(.+?)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*$",
        t_work, flags=re.I,
    )
    if m_ext:
        fpath = m_ext.group(1).strip().strip("\"'")
        contact = _clean_contact(m_ext.group(2))
        ext = "." + fpath.rsplit(".", 1)[-1].lower()
        if contact:
            return {
                "contact": contact,
                "take_screenshot": False,
                "file_query": fpath,
                "media_kind": _EXT_TO_KIND.get(ext, "any"),
                "caption": caption,
                "auto_send": auto_send,
            }

    # C. Typed media commands (latest OR named)
    m_typed = re.match(
        r"^(?:send|share|whatsapp)\s+(?:the\s+|my\s+|a\s+|an\s+)?(.+?)\s+to\s+(.+?)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*$",
        t_work, flags=re.I,
    )
    if m_typed:
        subj = m_typed.group(1).strip()
        subj_low = subj.lower()
        contact = _clean_contact(m_typed.group(2))

        media_kw = re.search(
            r"\b(latest\s+screenshot|last\s+screenshot|recent\s+screenshot|pdf|video|clip|recording|image|photo|picture|pic|document|doc|file|attachment)\b",
            subj_low,
        )
        if media_kw and contact:
            kw = media_kw.group(1)
            if "screenshot" in kw:
                kind = "screenshot"
            elif kw == "pdf":
                kind = "pdf"
            elif kw in ("video", "clip", "recording"):
                kind = "video"
            elif kw in ("image", "photo", "picture", "pic"):
                kind = "image"
            elif kw in ("document", "doc"):
                kind = "document"
            else:
                kind = "any"

            return {
                "contact": contact,
                "take_screenshot": False,
                "file_query": subj,
                "media_kind": kind,
                "caption": caption,
                "auto_send": auto_send,
            }

    # D. Incomplete screenshot/media request
    if re.match(r"^(?:take\s+(?:a\s+)?screenshot\s+and\s+send|send\s+(?:a\s+|my\s+)?(?:screenshot|latest\s+(?:pdf|video|image|screenshot|file)))(?:\s+on\s+whatsapp)?[.!?]*$", low_w):
        return {"incomplete": True, "sample": t_work}

    return None


def parse_whatsapp_message(text: str) -> Optional[Dict[str, Any]]:
    """Parse natural WhatsApp text messaging commands into {contact, message, auto_send}."""
    t = _strip_wake_prefix(text)
    t_work, auto_send = _extract_auto_send(t)
    low = t_work.lower()

    # Never hijack email/calendar commands as WhatsApp messages
    if re.search(r"\b(?:e-?mail|gmail|mail|calendar|invite|meeting)\b", low) and "whatsapp" not in low:
        return None

    m = re.match(
        r"^(?:send|drop)\s+(?:a\s+)?(?:whatsapp\s+)?(?:message|msg|text)\s+to\s+(.+?)\s+(?:saying|that|:|-)\s+(.+)$",
        t_work, flags=re.I,
    )
    if m:
        contact = _clean_contact(m.group(1))
        msg = _clean_msg(m.group(2))
        if contact and msg:
            return {"contact": contact, "message": msg, "auto_send": auto_send}

    # Require explicit WhatsApp cue for generic "send <anything> to <contact>"
    m = re.match(
        r"^send\s+(.+?)\s+to\s+([a-zA-Z0-9_+.\-\s]{1,42}?)\s+(?:on|via|in)\s+whatsapp[.!?]*$",
        t_work, flags=re.I,
    )
    if m:
        raw_msg = m.group(1).strip()
        raw_contact = m.group(2).strip()
        if not re.fullmatch(r"(?:a\s+)?(?:whatsapp\s+)?(?:message|msg|text)", raw_msg, flags=re.I):
            contact = _clean_contact(raw_contact)
            msg = _clean_msg(raw_msg)
            if contact and msg:
                return {"contact": contact, "message": msg, "auto_send": auto_send}

    m = re.match(
        r"^(?:whatsapp|message|msg|text|dm|tell)\s+(?:to\s+)?([a-zA-Z0-9_+.\-]+(?:\s+[a-zA-Z0-9_+.\-]+)?)(?:\s+(?:on|via|in)\s+whatsapp)?(?:\s*[:,-]\s*|\s+(?:saying|that)\s+|\s+)(.+)$",
        t_work, flags=re.I,
    )
    if m:
        verb_is_tell = low.startswith("tell ")
        has_wa_hint = "whatsapp" in low
        if not verb_is_tell or has_wa_hint:
            raw_c = m.group(1).strip()
            raw_m = m.group(2).strip()
            parts = raw_c.split()
            if len(parts) == 2 and parts[1].lower() in (
                "hi", "hey", "hello", "hii", "yo", "ok", "okay", "yes", "no", "i", "i'm", "im", "i'll", "ill",
                "we", "please", "pls", "bro", "good", "call", "come", "coming", "reached", "home", "where",
                "when", "what", "are", "you", "happy", "sorry", "thanks", "thank", "on", "via", "that", "saying",
            ):
                raw_c = parts[0]
                raw_m = parts[1] + " " + raw_m
            raw_m = re.sub(r"^(?:on|via|in)\s+whatsapp\s*", "", raw_m, flags=re.I).strip()
            contact = _clean_contact(raw_c)
            msg = _clean_msg(raw_m)
            if contact and contact.lower() not in ("me", "us", "everyone", "someone", "anyone") and msg:
                return {"contact": contact, "message": msg, "auto_send": auto_send}

    m_inc = re.match(
        r"^(?:send\s+(?:a\s+)?(?:whatsapp\s+)?(?:message|msg|text)|send\s+(.{1,40})\s+on\s+whatsapp|send\s+(hi|hello|hey))$",
        t_work, flags=re.I,
    )
    if m_inc:
        sample = (m_inc.group(1) or m_inc.group(2) or "hi").strip()
        return {"incomplete": True, "sample_message": sample}

    return None


def parse_whatsapp_call(text: str) -> Optional[Dict[str, Any]]:
    t = _strip_wake_prefix(text)
    low = t.lower()
    if "ring light" in low or "brightness" in low:
        return None
    # Require an explicit WhatsApp, voice, or video call cue so "call back X" never auto-dials
    if not re.search(r"\b(?:whatsapp|video|voice|audio)\b", low):
        return None
    m = re.match(
        r"^(?:whatsapp\s+)?(?:make\s+a\s+|start\s+a\s+|place\s+a\s+|do\s+a\s+|put\s+a\s+)?(?:(?:call|dial)\s+)?(video|voice|audio)?\s*(?:call|dial)(?:\s+(?:to|with))?\s+(.+?)(?:\s+(?:on|via|in)\s+whatsapp)?[.!?]*$",
        t, flags=re.I,
    )
    if not m:
        return None
    mode_word = (m.group(1) or "").strip().lower()
    raw_contact = m.group(2).strip()
    video = mode_word == "video"
    if re.search(r"^(?:video\s+(?:call\s+)?(?:to\s+|with\s+)?)", raw_contact, flags=re.I):
        video = True
        raw_contact = re.sub(r"^(?:video\s+(?:call\s+)?(?:to\s+|with\s+)?)", "", raw_contact, flags=re.I).strip()
    elif re.search(r"\b(?:on\s+video|video\s+call|video)$", raw_contact, flags=re.I):
        video = True
        raw_contact = re.sub(r"\s*(?:on\s+video|video\s+call|video)$", "", raw_contact, flags=re.I).strip()
    elif re.search(r"^(?:voice|audio)\s+(?:call\s+)?(?:to\s+|with\s+)?", raw_contact, flags=re.I):
        raw_contact = re.sub(r"^(?:voice|audio)\s+(?:call\s+)?(?:to\s+|with\s+)?", "", raw_contact, flags=re.I).strip()

    contact = _clean_contact(raw_contact)
    if not contact or contact.lower() in ("me", "it", "this", "that", "back", "a function", "an api", "the api"):
        return None
    if len(contact.split()) > 4:
        return None
    return {"contact": contact, "video": video}


def _reply(ok: bool, text: str, action: str, data: Optional[dict] = None, ui_action: Optional[dict] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "handled": True,
        "ok": ok,
        "provider": "jarvis-command",
        "action": action,
        "reply": text,
        "citations": [],
    }
    if data is not None:
        out["data"] = data
    if ui_action is not None:
        out["ui_action"] = ui_action
    return out


def try_execute(prompt: str, provider: str = "auto") -> Dict[str, Any]:
    raw = (prompt or "").strip()
    if not raw:
        return {"handled": False}

    prov = (provider or "auto").strip().lower()
    if prov in ("gemini", "claude", "anthropic", "openwebui", "local_only"):
        return {"handled": False}
    if re.match(r"^@(?:gemini|claude|local|ai|ask|search)\b", raw, flags=re.I):
        return {"handled": False}

    t = _strip_wake_prefix(raw)
    low = t.lower()
    if _is_question_not_command(low):
        return {"handled": False}

    now = time.time()
    if _LAST_EXEC["key"] == low and (now - _LAST_EXEC["ts"]) < 1.5 and _LAST_EXEC["result"]:
        return _LAST_EXEC["result"]

    res: Optional[Dict[str, Any]] = None

    # 1. WhatsApp Media / PDF / Video / Screenshot (checked BEFORE plain text!)
    wa_media = parse_whatsapp_media(t)
    if wa_media is not None:
        if wa_media.get("incomplete"):
            if wa_media.get("use_staged"):
                return _reply(
                    True,
                    'Who should I send the selected file to? Say or type: "send this to mom on whatsapp"',
                    "whatsapp_media_need_contact",
                )
            return _reply(
                True,
                'Who should I send that to on WhatsApp? Try: "send screenshot to mom" or "send latest pdf to rahul"',
                "whatsapp_media_need_contact",
            )
        try:
            import jarvis_whatsapp_call
            r = jarvis_whatsapp_call.send_media(
                contact_query=wa_media["contact"],
                file_query=wa_media["file_query"],
                media_kind=wa_media["media_kind"],
                caption=wa_media["caption"],
                take_screenshot=wa_media["take_screenshot"],
                use_staged=bool(wa_media.get("use_staged", False)),
                auto_send=wa_media["auto_send"],
                dry_run=False,
            )
            if r.get("ok"):
                sel = r.get("selected") or {}
                cname = sel.get("name") or wa_media["contact"]
                fname = r.get("file_name") or "file"
                smb = r.get("size_mb", 0)
                if r.get("sent"):
                    msg_out = f"Sent {fname} ({smb} MB) to {cname} on WhatsApp."
                else:
                    msg_out = r.get("note") or f"Attached {fname} for {cname} in WhatsApp (review before sending)."
                res = _reply(True, msg_out, "whatsapp_send_media", data=r)
            else:
                res = _reply(False, f"WhatsApp file send failed: {r.get('error', 'Unknown error')}", "whatsapp_send_media", data=r)
        except Exception as e:
            res = _reply(False, f"WhatsApp media error: {e}", "whatsapp_send_media")

    # 2. WhatsApp Call (must run before WhatsApp Text Message so "whatsapp call to X" isn't parsed as contact="call to")
    if res is None:
        wa_call = parse_whatsapp_call(t)
        if wa_call is not None:
            try:
                import jarvis_whatsapp_call
                from jarvis_config import get_bool
                auto_call = get_bool("JARVIS_AUTO_CALL_WHATSAPP", False)
                r = jarvis_whatsapp_call.place_call(
                    contact_query=wa_call["contact"],
                    video=wa_call["video"],
                    dry_run=not auto_call,
                )
                sel = r.get("selected") or {}
                cname = sel.get("name") or wa_call["contact"]
                cphone = _fmt_phone(sel.get("phone") or "")
                phone_tag = f" ({cphone})" if cphone else ""
                kind = "video call" if wa_call["video"] else "voice call"
                if r.get("ok"):
                    verb = "Starting" if auto_call else "Prepared (dry run)"
                    res = _reply(True, f"{verb} WhatsApp {kind} with {cname}{phone_tag}.", "whatsapp_call", data=r)
                else:
                    res = _reply(False, f"WhatsApp {kind} issue ({cname}): {r.get('error', 'Failed')}", "whatsapp_call", data=r)
            except Exception as e:
                res = _reply(False, f"WhatsApp call error: {e}", "whatsapp_call")

    # 3. WhatsApp Text Message
    if res is None:
        wa_msg = parse_whatsapp_message(t)
        if wa_msg is not None:
            if wa_msg.get("incomplete"):
                sample = wa_msg.get("sample_message", "hi")
                return _reply(
                    True,
                    f'Who should I send "{sample}" to on WhatsApp? Try: send {sample} to mom on whatsapp',
                    "whatsapp_send_need_contact",
                )
            try:
                import jarvis_whatsapp_call
                r = jarvis_whatsapp_call.send_message(
                    contact_query=wa_msg["contact"],
                    message=wa_msg["message"],
                    auto_send=wa_msg["auto_send"],
                    dry_run=False,
                )
                if r.get("ok"):
                    sel = r.get("selected") or {}
                    cname = sel.get("name") or wa_msg["contact"]
                    cphone = _fmt_phone(sel.get("phone") or "")
                    phone_tag = f" ({cphone})" if cphone else ""
                    if r.get("sent"):
                        msg_out = f'Sent WhatsApp message to {cname}{phone_tag}: "{wa_msg["message"]}"'
                    else:
                        msg_out = f'Opened WhatsApp chat for {cname}{phone_tag} with "{wa_msg["message"]}" pre-filled. {r.get("note", "")}'.strip()
                    res = _reply(True, msg_out, "whatsapp_send", data=r)
                else:
                    res = _reply(False, f"WhatsApp message failed: {r.get('error', 'Unknown error')}", "whatsapp_send", data=r)
            except Exception as e:
                res = _reply(False, f"WhatsApp message error: {e}", "whatsapp_send")

    # 4. Audio Volume (Master or Per-App)
    if res is None:
        m_mute = re.fullmatch(r"(mute|unmute)(?:\s+(?:audio|sound|volume|master|pc))?", low)
        m_vol = re.match(
            r"^(?:set\s+)?(?:([a-zA-Z0-9._\-\s]{2,24}?)\s+)?(?:volume|vol|audio)\s+(?:to\s+)?(\d{1,3})\s*%?$",
            low,
        )
        if m_mute:
            try:
                import jarvis_audio
                want_mute = m_mute.group(1) == "mute"
                r = jarvis_audio.set_master_mute(want_mute)
                label = "Muted master audio." if want_mute else "Unmuted master audio."
                res = _reply(bool(r.get("ok", False)), label if r.get("ok") else f"Audio error: {r.get('error')}", "audio_volume", data=r)
            except Exception as e:
                res = _reply(False, f"Audio error: {e}", "audio_volume")
        elif m_vol:
            target = (m_vol.group(1) or "master").strip()
            level = max(0, min(100, int(m_vol.group(2))))
            try:
                import jarvis_audio
                if target in ("master", "system", "pc", "main", "general", "overall", ""):
                    r = jarvis_audio.set_master_volume(level)
                    res = _reply(bool(r.get("ok", False)), f"Master volume set to {level}%." if r.get("ok") else f"Audio error: {r.get('error')}", "audio_volume", data=r)
                else:
                    r = jarvis_audio.set_app_volume(target, level)
                    if r.get("ok"):
                        res = _reply(True, f"Set {target} volume to {level}%.", "audio_volume", data=r)
                    else:
                        res = _reply(False, f"Could not set {target} volume: {r.get('error', 'App session not active')}", "audio_volume", data=r)
            except Exception as e:
                res = _reply(False, f"Audio control error: {e}", "audio_volume")

    # 5. Workspace Macros & Audio Presets
    if res is None:
        m_mode = re.match(
            r"^(?:activate|start|enable|switch\s+to|run|launch|open)?\s*(gaming|valorant|valo|study|focus|coding|work|normal|default|night|chill)\s+mode$",
            low,
        )
        if m_mode:
            mode_word = m_mode.group(1)
            macro_map = {
                "gaming": "gaming_mode", "valorant": "gaming_mode", "valo": "gaming_mode",
                "study": "study_mode", "focus": "study_mode", "coding": "study_mode", "work": "study_mode",
                "normal": "normal_mode", "default": "normal_mode",
            }
            macro_name = macro_map.get(mode_word, f"{mode_word}_mode")
            try:
                import jarvis_macros
                r = jarvis_macros.run_macro(macro_name, dry_run=False)
                if r.get("ok"):
                    res = _reply(True, f"Activated {macro_name.replace('_', ' ').title()}.", "macro", data=r)
                else:
                    import jarvis_audio
                    pr = jarvis_audio.apply_preset(mode_word)
                    if pr.get("ok"):
                        res = _reply(True, f"Applied {mode_word} audio preset.", "audio_preset", data=pr)
                    else:
                        res = _reply(False, f"Mode '{mode_word}' failed: {r.get('error')}", "macro", data=r)
            except Exception as e:
                res = _reply(False, f"Macro error: {e}", "macro")

    # 6. 3D Hologram Lab
    if res is None:
        m_3d = re.search(
            r"\b(?:open|launch|show|start|build|make|create)\b.*\b(3d\s*lab|hologram\s*lab|3d\s*hologram|robotic\s*arm|robo\s*arm|roboarm|3d\s*drone|arc\s*reactor|3d\s*sandbox)\b",
            low,
        )
        if m_3d:
            what = m_3d.group(1)
            model = "drone" if "drone" in what else ("reactor" if "reactor" in what else ("sandbox" if "sandbox" in what else "roboarm"))
            res = _reply(
                True,
                f"Opening 3D Hologram Workbench ({model.upper()}).",
                "open_3d",
                ui_action={"type": "spawn_3d", "model": model},
            )

    # 7. Daily Briefing
    if res is None:
        if re.search(r"\b(?:daily\s+briefing|show\s+(?:my\s+)?briefing|open\s+briefing|my\s+classes\s+today|what(?:'s|\s+is|\s+are)\s+(?:on\s+)?my\s+(?:calendar|schedule|classes)|check\s+(?:my\s+)?(?:calendar|emails?|gmail|inbox)|unread\s+emails?)\b", low):
            try:
                import jarvis_briefing
                b = jarvis_briefing.get_briefing(force=True)
                evs = b.get("events") or []
                mails = b.get("emails") or []
                lines = [f"Briefing ({b.get('date', 'Today')}):"]
                if evs:
                    lines.append(f"Calendar ({len(evs)}):")
                    for ev in evs[:6]:
                        lines.append(f"  - {ev.get('time', '')} {ev.get('title', '')}")
                else:
                    lines.append("Calendar: No events scheduled today.")
                if mails:
                    lines.append(f"Unread Gmail ({len(mails)}):")
                    for em in mails[:4]:
                        lines.append(f"  - {em.get('subject', '(No subject)')} ({em.get('from', '')})")
                else:
                    lines.append("Unread Gmail: Inbox clear.")
                res = _reply(True, "\n".join(lines), "briefing", data=b, ui_action={"type": "open_briefing"})
            except Exception as e:
                res = _reply(False, f"Briefing error: {e}", "briefing")

    # 8. OBS Recording
    if res is None:
        if re.search(r"\b(start|begin)\s+(?:obs\s+)?recording\b", low):
            try:
                import jarvis_recorder
                r = jarvis_recorder.start_recording()
                res = _reply(bool(r.get("ok")), "Started OBS recording." if r.get("ok") else f"OBS error: {r.get('error')}", "obs_start", data=r)
            except Exception as e:
                res = _reply(False, f"OBS start error: {e}", "obs_start")
        elif re.search(r"\b(stop|end)\s+(?:obs\s+)?recording\b", low):
            try:
                import jarvis_recorder
                r = jarvis_recorder.stop_recording()
                res = _reply(bool(r.get("ok")), "Stopped OBS recording." if r.get("ok") else f"OBS error: {r.get('error')}", "obs_stop", data=r)
            except Exception as e:
                res = _reply(False, f"OBS stop error: {e}", "obs_stop")
        elif re.search(r"\b(save\s+replay|save\s+clip|clip\s+that)\b", low):
            try:
                import jarvis_recorder
                r = jarvis_recorder.save_replay()
                res = _reply(bool(r.get("ok")), "Saved OBS replay clip." if r.get("ok") else f"OBS replay error: {r.get('error')}", "obs_replay", data=r)
            except Exception as e:
                res = _reply(False, f"OBS replay error: {e}", "obs_replay")

    # 9. Screen Brightness / Ring Light
    if res is None:
        m_br = re.match(r"^(?:set\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*%?$", low)
        m_rl = re.match(r"^(?:turn\s+)?ring\s*light\s+(on|off)$|^(enable|disable|toggle)\s+ring\s*light$", low)
        if m_br:
            lvl = max(10, min(100, int(m_br.group(1))))
            try:
                import jarvis_brightness
                r = jarvis_brightness.set_brightness(lvl)
                res = _reply(bool(r.get("ok", True)), f"Screen brightness set to {lvl}%.", "brightness", data=r)
            except Exception as e:
                res = _reply(False, f"Brightness error: {e}", "brightness")
        elif m_rl:
            action_word = (m_rl.group(1) or m_rl.group(2) or "toggle").lower()
            enable = action_word in ("on", "enable")
            res = _reply(
                True,
                f"Ring light {'ON' if enable else ('OFF' if action_word in ('off', 'disable') else 'toggled')}.",
                "ring_light",
                ui_action={"type": "ring_light", "mode": action_word},
            )

    # 10. Staged Video Auto-Edit / AI Highlight Reel (uses clip uploaded via + FILE on Ask bar)
    if res is None:
        ve = parse_video_edit(t)
        if ve is not None:
            try:
                import jarvis_whatsapp_call
                staged = jarvis_whatsapp_call.get_staged_file() or {}
                vpath = str(staged.get("path") or "")
                vexts = {".mp4", ".mkv", ".mov", ".webm", ".avi"}
                if not vpath or Path(vpath).suffix.lower() not in vexts or not Path(vpath).exists():
                    res = _reply(
                        False,
                        'Attach a video clip with + FILE first, then say e.g. "make highlights" or "edit this as a short".',
                        "video_edit",
                    )
                elif ve["highlight"]:
                    import jarvis_highlight_editor
                    r = jarvis_highlight_editor.create_highlight_reel(
                        input_path=vpath,
                        mode=ve["mode"],
                        preset=ve["preset"],
                        burn_captions=ve["captions"],
                    )
                    if r.get("ok"):
                        n = len(r.get("segments") or [])
                        note = (" Note: " + "; ".join(r["warnings"])) if r.get("warnings") else ""
                        res = _reply(
                            True,
                            f"Highlight reel ready ({r.get('mode_used')}, {n} clips, {ve['preset']}): {r.get('output_path')}.{note}",
                            "video_highlight",
                            data=r,
                        )
                    else:
                        res = _reply(False, f"Highlight edit failed: {r.get('error', 'Unknown error')}", "video_highlight", data=r)
                else:
                    import jarvis_recorder
                    r = jarvis_recorder.auto_edit_clip(
                        input_path=vpath,
                        preset=ve["preset"],
                        start_sec=ve["start_sec"],
                        end_sec=ve["end_sec"],
                        speed=ve["speed"],
                    )
                    if r.get("ok"):
                        res = _reply(True, f"Edited clip saved ({ve['preset']}): {r.get('output_path')}", "video_edit", data=r)
                    else:
                        res = _reply(False, f"Video edit failed: {r.get('error', 'Unknown error')}", "video_edit", data=r)
            except Exception as e:
                res = _reply(False, f"Video edit error: {e}", "video_edit")

    if res is not None:
        _LAST_EXEC["key"] = low
        _LAST_EXEC["ts"] = now
        _LAST_EXEC["result"] = res
        return res

    return {"handled": False}


def parse_video_edit(text: str) -> Optional[Dict[str, Any]]:
    """Parse Ask-bar commands targeting a staged video clip (edit, short, highlight, slow-mo, trim, captions)."""
    t = _strip_wake_prefix(text)
    low = t.lower().strip()
    if not low:
        return None
    if re.match(r"^(?:how\s+(?:do|to|can)|what\s+(?:is|are)|why\s+|explain\b|define\b)", low):
        return None
    if not re.search(
        r"(?:^edit[.!?]*$|"
        r"\bedit\s+(?:it|this|that|the|my|for\s+me|video|clip|recording)\b|"
        r"\b(?:make|do|create|give\s+me)\s+(?:it\s+)?(?:a\s+|an\s+)?(?:good\s+|nice\s+|cool\s+|quick\s+|viral\s+|hype\s+)?(?:edit|highlight|highlights|reel|short|shorts|montage)\b|"
        r"\bauto[\s-]*(?:edit|highlight)\b|"
        r"\bhighlights?\b|"
        r"\bbest\s+moments?\b|"
        r"\bturn\s+(?:it|this|that|the|my)(?:\s+(?:video|clip|recording))?\s+into\s+(?:a\s+)?(?:youtube\s+)?(?:short|reel|video|montage)\b|"
        r"\bslow[\s-]*mo(?:tion)?\b|"
        r"\btrim\s+(?:it|this|that|the|my|\d)\b|"
        r"\b(?:add\s+)?(?:captions?|subtitles?)\b)",
        low,
    ):
        return None

    highlight = bool(re.search(r"\b(?:highlight|highlights|best\s+moments?|montage|reel|captions?)\b", low))
    captions = bool(re.search(r"\b(?:caption|captions|subtitle|subtitles)\b", low))
    preset = "clean"
    if re.search(r"\b(?:short|shorts|reel|reels|vertical|9:16|tiktok)\b", low):
        preset = "short"
    elif re.search(r"\b(?:youtube|16:9|landscape|widescreen)\b", low):
        preset = "youtube"
    elif highlight:
        preset = "short"

    mode = "auto"
    if re.search(r"\bgemini\b", low):
        mode = "gemini"
    elif re.search(r"\b(?:local|offline|audio)\b", low):
        mode = "local"

    speed = 1.0
    if re.search(r"\bslow[\s-]*mo(?:tion)?\b", low):
        speed = 0.5
    m_spd = re.search(r"\b(\d+(?:\.\d+)?)\s*x\b", low)
    if m_spd:
        val = float(m_spd.group(1))
        if 0.25 <= val <= 4.0:
            speed = val

    start_sec: Optional[float] = None
    end_sec: Optional[float] = None
    m_trim = re.search(r"(?:from\s+|trim\s+(?:this|the|my)?\s*(?:video|clip|recording)?\s*)(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)?\s*(?:to|-)\s*(\d+(?:\.\d+)?)", low)
    if m_trim:
        s0, e0 = float(m_trim.group(1)), float(m_trim.group(2))
        if e0 > s0 >= 0:
            start_sec, end_sec = s0, e0

    return {
        "highlight": highlight,
        "preset": preset,
        "mode": mode,
        "captions": captions,
        "speed": speed,
        "start_sec": start_sec,
        "end_sec": end_sec,
    }

