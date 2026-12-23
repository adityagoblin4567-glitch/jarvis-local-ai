"""Phase 2 (#11): Remote phone alerts & 2-way command bot.

Primary (free, zero extra pip packages, no extra SIM): Telegram Bot via Bot HTTP API.
Optional: Meta WhatsApp Cloud API outbound alerts (needs spare number + token).
Security: Incoming Telegram commands are strictly locked to TELEGRAM_ALLOWED_CHAT_ID.
"""
from __future__ import annotations

# JARVIS_TELEGRAM_IPV4_V1: Force IPv4 for api.telegram.org
import socket as _tg_sock
if not getattr(_tg_sock, '_jarvis_tg_ipv4_patched', False):
    _tg_orig_gai = _tg_sock.getaddrinfo
    def _tg_ipv4_gai(host, port, family=0, type=0, proto=0, flags=0):
        if isinstance(host, str) and host.lower().endswith('telegram.org'):
            family = _tg_sock.AF_INET
        return _tg_orig_gai(host, port, family, type, proto, flags)
    _tg_sock.getaddrinfo = _tg_ipv4_gai
    _tg_sock._jarvis_tg_ipv4_patched = True


import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Optional

from jarvis_config import get_env

_POLL_STOP = threading.Event()
_POLL_THREAD: Optional[threading.Thread] = None


def _post_json(url: str, payload: dict, headers: Optional[dict] = None, timeout: float = 15.0) -> dict:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_telegram(text: str, chat_id: Optional[str] = None) -> dict:
    token = get_env("TELEGRAM_BOT_TOKEN")
    cid = str(chat_id or get_env("TELEGRAM_ALLOWED_CHAT_ID")).strip()
    if not token or not cid:
        return {"ok": False, "error": "Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_CHAT_ID in .env."}
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # Telegram message limit is 4096 chars
    body = text[:4000]
    try:
        res = _post_json(url, {"chat_id": cid, "text": body})
        return {"ok": bool(res.get("ok")), "channel": "telegram", "message_id": (res.get("result") or {}).get("message_id")}
    except Exception as e:
        return {"ok": False, "channel": "telegram", "error": str(e)}


def send_whatsapp_cloud(text: str) -> dict:
    token = get_env("WHATSAPP_CLOUD_TOKEN")
    phone_id = get_env("WHATSAPP_PHONE_ID")
    to_num = get_env("WHATSAPP_TO_NUMBER")
    if not (token and phone_id and to_num):
        return {"ok": False, "error": "Set WHATSAPP_CLOUD_TOKEN, WHATSAPP_PHONE_ID, WHATSAPP_TO_NUMBER in .env."}
    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": to_num.replace("+", "").replace(" ", ""),
        "type": "text",
        "text": {"body": text[:4000]},
    }
    try:
        res = _post_json(url, payload, headers={"Authorization": f"Bearer {token}"})
        return {"ok": True, "channel": "whatsapp_cloud", "response": res}
    except Exception as e:
        return {"ok": False, "channel": "whatsapp_cloud", "error": str(e)}


def send_alert(title: str, body: str) -> dict:
    """Broadcast an alert to every configured phone channel."""
    msg = f"JARVIS // {title}\n\n{body}"
    results = {}
    if get_env("TELEGRAM_BOT_TOKEN") and get_env("TELEGRAM_ALLOWED_CHAT_ID"):
        results["telegram"] = send_telegram(msg)
    if get_env("WHATSAPP_CLOUD_TOKEN") and get_env("WHATSAPP_PHONE_ID") and get_env("WHATSAPP_TO_NUMBER"):
        results["whatsapp_cloud"] = send_whatsapp_cloud(msg)
    if not results:
        return {"ok": False, "error": "No phone notification channel configured in .env."}
    return {"ok": any(v.get("ok") for v in results.values()), "channels": results}


def _default_command_handler(text: str) -> str:
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/start", "/help"):
        return (
            "Jarvis Remote Commands:\n"
            "/status - PC RAM/CPU + service status\n"
            "/preset <gaming|study|movie|quiet> - Switch audio preset\n"
            "/macro <name> - Run workspace macro\n"
            "/record <start|stop|replay> - Control OBS recording\n"
            "/brief - Today's calendar + unread mail\n"
            "/ask <question> - Ask Jarvis (auto-routed)\n"
            "/call <name> - Launch WhatsApp Desktop call (dry-run note)"
        )
    if cmd == "/status":
        import psutil
        vm = psutil.virtual_memory()
        return (
            f"RAM: {(vm.total - vm.available)/(1024**3):.2f} / {vm.total/(1024**3):.2f} GB ({vm.percent:.0f}%)\n"
            f"CPU: {psutil.cpu_percent(interval=0.2):.0f}%"
        )
    if cmd == "/preset" and arg:
        import jarvis_audio
        return json.dumps(jarvis_audio.apply_preset(arg), indent=2)[:1500]
    if cmd == "/macro" and arg:
        import jarvis_macros
        return json.dumps(jarvis_macros.run_macro(arg), indent=2)[:1500]
    if cmd == "/record":
        import jarvis_recorder
        action = arg.lower() or "status"
        if action == "start":
            return str(jarvis_recorder.start_recording())
        if action == "stop":
            return str(jarvis_recorder.stop_recording())
        if action == "replay":
            return str(jarvis_recorder.save_replay())
        return json.dumps(jarvis_recorder.get_status(), indent=2)
    if cmd == "/brief":
        import jarvis_briefing
        b = jarvis_briefing.get_briefing(force=True)
        ev = "\n".join(f"- {e.get('time','')} {e.get('title','')}" for e in b.get("events", [])[:8]) or "(No events)"
        ml = "\n".join(f"- {m.get('from','')}: {m.get('subject','')}" for m in b.get("emails", [])[:6]) or "(No unread mail)"
        return f"TODAY:\n{ev}\n\nMAIL:\n{ml}"
    if cmd == "/ask" and arg:
        import jarvis_router
        res = jarvis_router.route_query(arg)
        return res.get("reply_with_citations") or res.get("error") or "No reply."
    if cmd == "/call" and arg:
        import jarvis_whatsapp_call
        # Safety: remote call defaults to dry_run unless user explicitly appends "!now"
        confirm = arg.endswith("!now")
        target = arg[:-4].strip() if confirm else arg
        return json.dumps(jarvis_whatsapp_call.place_call(target, dry_run=not confirm), indent=2)[:1500]
    return "Unknown command. Send /help for options."


def _poll_loop(handler: Callable[[str], str]):
    token = get_env("TELEGRAM_BOT_TOKEN")
    allowed_id = str(get_env("TELEGRAM_ALLOWED_CHAT_ID")).strip()
    if not token or not allowed_id:
        return

    offset = 0
    while not _POLL_STOP.is_set():
        try:
            url = f"https://api.telegram.org/bot{token}/getUpdates?timeout=25&offset={offset}"
            with urllib.request.urlopen(url, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for upd in data.get("result") or []:
                offset = int(upd["update_id"]) + 1
                msg = upd.get("message") or {}
                cid = str((msg.get("chat") or {}).get("id", ""))
                text = (msg.get("text") or "").strip()
                if not text or cid != allowed_id:
                    continue
                reply = handler(text)
                send_telegram(reply, chat_id=allowed_id)
        except Exception:
            time.sleep(4)


def start_telegram_bot(handler: Optional[Callable[[str], str]] = None) -> bool:
    global _POLL_THREAD
    if not (get_env("TELEGRAM_BOT_TOKEN") and get_env("TELEGRAM_ALLOWED_CHAT_ID")):
        return False
    if _POLL_THREAD and _POLL_THREAD.is_alive():
        return True
    _POLL_STOP.clear()
    _POLL_THREAD = threading.Thread(
        target=_poll_loop, args=(handler or _default_command_handler,),
        daemon=True, name="JarvisTelegramBot"
    )
    _POLL_THREAD.start()
    return True


def stop_telegram_bot():
    _POLL_STOP.set()


if __name__ == "__main__":
    print(send_alert("Test Alert", "Jarvis remote notification link is working!"))
