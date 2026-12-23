"""Upgraded lean WebSocket bridge (ws://127.0.0.1:8765) for Jarvis Phase 1-4.

Keeps full compatibility with existing jarvis_api.py (:8095) AND routes all
new Phase 1-4 events (audio presets, brightness, hybrid AI router, uploads,
macros, briefing, WhatsApp calls, OBS recorder, 3D hologram lab, YouTube queue)
through jarvis_upgrades_server.py (:8096).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import urllib.parse
import urllib.request

import psutil

import jarvis_security
from jarvis_config import get_int
from jarvis_utils import get_logger

try:
    from websockets.asyncio.server import serve as ws_serve
except ImportError:
    from websockets import serve as ws_serve

HOST = "127.0.0.1"
WS_PORT = get_int("JARVIS_WS_PORT", 8765)
API_BASE = f"http://127.0.0.1:{get_int('JARVIS_API_PORT', 8095)}"
UPG_BASE = f"http://127.0.0.1:{get_int('UPGRADES_PORT', 8096)}"
LLAMA_PROPS_URL = "http://127.0.0.1:8080/props"

CLIENTS = set()
HAND_CLIENTS = set()
LAST_HAND_TS = 0.0
_BG_TASKS: set[asyncio.Task] = set()
_log = get_logger("JarvisBridge")

_SPAWN_3D_RE = re.compile(
    r"\b(?:make|show|open|launch|spawn|build|create)\b.*\b(?:3d\s*hologram|hologram\s*lab|robotic\s*arm|roboarm|3d\s*drone|arc\s*reactor)\b",
    re.IGNORECASE,
)

try:
    psutil.cpu_percent(interval=None)
except Exception:
    pass


def _http_json(method: str, url: str, payload: dict | None = None, timeout: float = 6.0) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if url.startswith((API_BASE, UPG_BASE)):
        headers.update(jarvis_security.auth_headers())
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _check_upgrades_online() -> bool:
    try:
        r = _http_json("GET", f"{UPG_BASE}/health", timeout=0.6)
        return bool(r.get("ok"))
    except Exception:
        return False


def _fetch_telemetry_sync() -> dict:
    try:
        data = _http_json("GET", f"{API_BASE}/hud/telemetry", timeout=6.0)
        data["bridge_online"] = True
        data["upgrades_online"] = _check_upgrades_online()
        data["hand_online"] = bool(HAND_CLIENTS) or (time.time() - LAST_HAND_TS) < 3.0 or bool(data.get("hand_online"))
        return data
    except Exception as e:
        _log.debug("/hud/telemetry fetch failed: %s", e)
        vm = psutil.virtual_memory()
        llama_online = False
        llama_sleeping = None
        try:
            props = _http_json("GET", LLAMA_PROPS_URL, timeout=0.5)
            llama_online = True
            if isinstance(props.get("is_sleeping"), bool):
                llama_sleeping = props["is_sleeping"]
        except Exception:
            pass
        return {
            "ram_used_gb": round((vm.total - vm.available) / (1024 ** 3), 2),
            "ram_total_gb": round(vm.total / (1024 ** 3), 2),
            "ram_percent": round(vm.percent, 1),
            "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
            "llama_online": llama_online,
            "llama_sleeping": llama_sleeping,
            "api_online": False,
            "neo4j_online": False,
            "procs": {},
            "counts": {},
            "bridge_online": True,
            "upgrades_online": _check_upgrades_online(),
            "hand_online": bool(HAND_CLIENTS) or (time.time() - LAST_HAND_TS) < 3.0,
            "ts": time.time(),
        }


async def _safe_send(ws, obj: dict):
    try:
        await ws.send(json.dumps(obj))
    except Exception as exc:
        _log.debug("WS send failed: %s", exc)


async def _broadcast(obj: dict, exclude=None):
    if not CLIENTS:
        return
    raw = json.dumps(obj)
    targets = [c for c in list(CLIENTS) if c is not exclude]
    if targets:
        await asyncio.gather(*(c.send(raw) for c in targets), return_exceptions=True)


def _track_task(task: asyncio.Task) -> None:
    _BG_TASKS.add(task)

    def _done(t: asyncio.Task) -> None:
        _BG_TASKS.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                _log.warning("Unhandled bridge task error: %s", exc)

    task.add_done_callback(_done)


async def _handle_message(ws, msg: dict):
    global LAST_HAND_TS
    mtype = str(msg.get("type") or "").strip().lower()

    if mtype == "ping":
        await _safe_send(ws, {"type": "pong", "ts": time.time()})
        return

    if mtype == "register_hand":
        HAND_CLIENTS.add(ws)
        LAST_HAND_TS = time.time()
        await _broadcast({"type": "hand_status", "online": True})
        return

    if mtype == "gesture":
        LAST_HAND_TS = time.time()
        evt = {"type": "gesture"}
        for k in ("dx", "dy", "zoomDelta", "explodeDelta", "swipe", "locked", "label"):
            if k in msg:
                evt[k] = msg[k]
        await _broadcast(evt, exclude=ws)
        return

    if mtype in ("open_pdfs", "open_chat", "set_panel", "voice_level", "spawn_3d", "open_briefing", "3d_cmd", "ring_light"):
        safe_msg = {"type": mtype}
        for k in ("model", "panel", "level", "text", "mode"):
            if k in msg and isinstance(msg[k], (str, int, float, bool)):
                safe_msg[k] = msg[k]
        await _broadcast(safe_msg, exclude=ws)
        return

    if mtype == "get_telemetry":
        data = await asyncio.to_thread(_fetch_telemetry_sync)
        await _safe_send(ws, {"type": "telemetry", "data": data})
        return

    if mtype == "get_graph":
        topic = urllib.parse.quote(str(msg.get("topic") or ""))
        try:
            limit = max(1, min(120, int(msg.get("limit") or 60)))
        except (TypeError, ValueError):
            limit = 60
        try:
            data = await asyncio.to_thread(_http_json, "GET", f"{API_BASE}/hud/graph?limit={limit}&topic={topic}", None, 5.0)
            await _safe_send(ws, {"type": "graph", "data": data})
        except Exception as e:
            await _safe_send(ws, {"type": "error", "error": f"Graph fetch failed: {e}"})
        return

    if mtype == "ask":
        raw_msgs = msg.get("messages")
        if isinstance(raw_msgs, list) and raw_msgs:
            messages = [m for m in raw_msgs if isinstance(m, dict)]
        else:
            messages = [{"role": "user", "content": str(msg.get("text") or "")}]
        prompt = str(msg.get("text") or (messages[-1].get("content") if messages else ""))
        provider = str(msg.get("provider") or "auto").lower()

        if _SPAWN_3D_RE.search(prompt):
            low = prompt.lower()
            model = "drone" if "drone" in low else ("reactor" if "reactor" in low else "roboarm")
            await _broadcast({"type": "spawn_3d", "model": model})
            await _broadcast({"type": "reply", "reply": f"Launching interactive 3D hologram: **{model}**.", "meta": "3D LAB", "force_panel": False})
            return

        await _broadcast({"type": "status", "thinking": True})
        try:
            upgrades_up = await asyncio.to_thread(_check_upgrades_online)
            if provider in ("gemini", "claude", "auto") and upgrades_up:
                res = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{UPG_BASE}/hud/route",
                    {"prompt": prompt, "provider": provider, "use_search": True, "messages": messages},
                    180.0,
                )
                if res.get("ok"):
                    meta = f"JARVIS // {str(res.get('provider', 'local')).upper()}"
                    await _broadcast({
                        "type": "reply",
                        "reply": res.get("reply_with_citations") or res.get("reply", ""),
                        "meta": meta,
                        "force_panel": len(res.get("reply", "")) > 240,
                    })
                    return

            res = await asyncio.to_thread(
                _http_json,
                "POST",
                f"{API_BASE}/v1/chat/completions",
                {"model": "jarvis-local", "stream": False, "messages": messages},
                180.0,
            )
            reply = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "(No reply)"
            await _broadcast({"type": "reply", "reply": reply, "meta": "JARVIS // LOCAL", "force_panel": False})
        except Exception as e:
            await _broadcast({"type": "reply", "reply": f"Jarvis API error: {e}", "meta": "ERROR", "force_panel": False})
        finally:
            await _broadcast({"type": "status", "thinking": False})
        return

    if mtype == "ask_pdf":
        path = str(msg.get("path") or "")
        prompt = str(msg.get("prompt") or "")
        name = os.path.basename(path) or "PDF"
        await _broadcast({"type": "status", "thinking": True})
        try:
            res = await asyncio.to_thread(
                _http_json,
                "POST",
                f"{API_BASE}/hud/ask_pdf",
                {"path": path, "prompt": prompt},
                180.0,
            )
            if res.get("ok"):
                meta = f"JARVIS // {name} ({res.get('chars_read', 0)} chars)"
                await _broadcast({"type": "reply", "reply": res.get("reply", ""), "meta": meta, "force_panel": True})
            else:
                await _broadcast({"type": "reply", "reply": f"PDF error: {res.get('error')}", "meta": "PDF ERROR", "force_panel": True})
        except Exception as e:
            await _broadcast({"type": "reply", "reply": f"PDF request failed: {e}", "meta": "PDF ERROR", "force_panel": True})
        finally:
            await _broadcast({"type": "status", "thinking": False})
        return

    if mtype == "audio_preset":
        try:
            res = await asyncio.to_thread(_http_json, "POST", f"{UPG_BASE}/hud/audio/preset", {"preset": msg.get("preset", "")}, 6.0)
            await _safe_send(ws, {"type": "audio_result", "data": res})
        except Exception as e:
            await _safe_send(ws, {"type": "error", "error": f"Audio preset error: {e}"})
        return

    if mtype == "macro":
        try:
            res = await asyncio.to_thread(_http_json, "POST", f"{UPG_BASE}/hud/macro", {"macro": msg.get("macro", "")}, 15.0)
            await _safe_send(ws, {"type": "macro_result", "data": res})
        except Exception as e:
            await _safe_send(ws, {"type": "error", "error": f"Macro error: {e}"})
        return


async def _handler(websocket, *args):
    req = getattr(websocket, "request", None)
    path = req.path if req is not None else getattr(websocket, "path", "")
    sent = (urllib.parse.parse_qs(urllib.parse.urlparse(path).query).get("token") or [""])[0]
    if not jarvis_security.token_ok(sent):
        await websocket.close(1008, "unauthorized")
        return
    CLIENTS.add(websocket)
    try:
        data = await asyncio.to_thread(_fetch_telemetry_sync)
        await _safe_send(websocket, {"type": "telemetry", "data": data})
        async for raw in websocket:
            try:
                msg = json.loads(raw)
                if isinstance(msg, dict):
                    _track_task(asyncio.create_task(_handle_message(websocket, msg)))
            except json.JSONDecodeError:
                _log.debug("Ignoring malformed WS JSON payload")
    except Exception as exc:
        _log.debug("WS connection closed with error: %s", exc)
    finally:
        CLIENTS.discard(websocket)
        if websocket in HAND_CLIENTS:
            HAND_CLIENTS.discard(websocket)
            if not HAND_CLIENTS:
                await _broadcast({"type": "hand_status", "online": False})


async def _telemetry_loop():
    while True:
        await asyncio.sleep(2.0)
        if not CLIENTS:
            continue
        data = await asyncio.to_thread(_fetch_telemetry_sync)
        await _broadcast({"type": "telemetry", "data": data})


async def main():
    _log.info("WebSocket bridge listening on ws://%s:%d (core %s | upgrades %s)", HOST, WS_PORT, API_BASE, UPG_BASE)
    async with ws_serve(
        _handler,
        HOST,
        WS_PORT,
        max_size=8 * 1024 * 1024,
        origins=list(jarvis_security.ALLOWED_ORIGINS),
    ):
        await _telemetry_loop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        _log.info("Stopped.")
