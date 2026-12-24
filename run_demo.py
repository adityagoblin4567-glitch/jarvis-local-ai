#!/usr/bin/env python3
"""Zero-setup interactive demo server for Jarvis Local AI.

Runs with ONLY the Python standard library — no GPU, no pip installs, no API keys,
no Neo4j, and no Windows desktop automation required.

Usage:
    python run_demo.py
    python run_demo.py --port 8097 --no-browser
"""
from __future__ import annotations

import argparse
import json
import math
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
HUD_HTML = ROOT / "hud" / "jarvis_hud.html"
HOLO_3D_HTML = ROOT / "hud" / "hologram_3d.html"

SAMPLE_MEMORIES = [
    {
        "title": "Capstone Demo — Friday 3:00 PM",
        "text": "Present Hybrid Vector + Neo4j GraphRAG recall and safety gates live.",
        "source": "MEMORY",
        "time_str": "2h ago",
        "type": "note",
    },
    {
        "title": "Privacy Default",
        "text": "Keep prompts local on Ollama/llama.cpp; only use @gemini or @claude explicitly.",
        "source": "MEMORY",
        "time_str": "1d ago",
        "type": "note",
    },
    {
        "title": "YouTube Draft Rule",
        "text": "Require approved=True before videos.insert; dedup via size + 8MB head/tail SHA-256.",
        "source": "MEMORY",
        "time_str": "2d ago",
        "type": "note",
    },
    {
        "title": "Study Focus Playlist",
        "text": "Lo-fi synthwave at 35% Spotify volume when switching to focus mode.",
        "source": "PREFERENCE",
        "time_str": "3d ago",
        "type": "note",
    },
]

SAMPLE_PDFS = [
    {
        "name": "GraphRAG_Architecture_Notes.pdf",
        "title": "GraphRAG_Architecture_Notes.pdf",
        "parent": "Documents/Research",
        "path": "demo://GraphRAG_Architecture_Notes.pdf",
        "size": "1.8 MB",
        "source": "PDF",
        "time_str": "today",
        "type": "pdf",
    },
    {
        "name": "Windows_Automation_Checklist.pdf",
        "title": "Windows_Automation_Checklist.pdf",
        "parent": "Documents/Jarvis",
        "path": "demo://Windows_Automation_Checklist.pdf",
        "size": "640 KB",
        "source": "PDF",
        "time_str": "yesterday",
        "type": "pdf",
    },
    {
        "name": "Capstone_Slides_v3.pdf",
        "title": "Capstone_Slides_v3.pdf",
        "parent": "Desktop/Demo",
        "path": "demo://Capstone_Slides_v3.pdf",
        "size": "4.2 MB",
        "source": "PDF",
        "time_str": "2d ago",
        "type": "pdf",
    },
]

SAMPLE_CHATS = [
    {
        "title": "Draft email to Prof. Sharma about Friday's demo",
        "text": "Draft prepared (CONFIRM_EMAIL=true — awaiting your approval before sending).",
        "source": "CHAT",
        "time_str": "18m ago",
        "type": "chat",
    },
    {
        "title": "@gemini latest Python 3.13 highlights",
        "text": "Routed to Gemini Search Grounding with citations; local memory untouched.",
        "source": "ROUTER",
        "time_str": "1h ago",
        "type": "chat",
    },
    {
        "title": "When is my capstone demo?",
        "text": "Recalled from SQLite + Neo4j 2-hop graph: Friday at 3:00 PM.",
        "source": "MEMORY",
        "time_str": "2h ago",
        "type": "chat",
    },
]

SAMPLE_CONTACTS = [
    {"title": "Rohan Verma", "text": "Teammate — Capstone Demo", "source": "CONTACT", "time_str": "saved", "type": "contact"},
    {"title": "Prof. Sharma", "text": "Project Advisor", "source": "CONTACT", "time_str": "saved", "type": "contact"},
    {"title": "Ananya Iyer", "text": "Design & Demo Review", "source": "CONTACT", "time_str": "saved", "type": "contact"},
]

SAMPLE_FILES = [
    {"title": "jarvis_security.py", "text": "Host, Origin, and Bearer token gate", "parent": "jarvis-local-ai", "source": "CODE", "time_str": "today", "type": "file"},
    {"title": "jarvis_memory.py", "text": "SQLite WAL + bge-small-en-v1.5", "parent": "jarvis-local-ai", "source": "CODE", "time_str": "today", "type": "file"},
    {"title": "jarvis_graph.py", "text": "Neo4j 2-hop knowledge graph", "parent": "jarvis-local-ai", "source": "CODE", "time_str": "today", "type": "file"},
    {"title": "start_jarvis_web.ps1", "text": "Two-stage SSD-aware launcher", "parent": "jarvis-local-ai", "source": "SCRIPT", "time_str": "today", "type": "file"},
]

SAMPLE_LINKS = [
    ("Jarvis Core", "system", "ROUTES_VIA", "Hybrid Router", "system"),
    ("Hybrid Router", "system", "DEFAULTS_TO", "Local LLM", "concept"),
    ("Hybrid Router", "system", "ESCALATES_TO", "Gemini / Claude", "concept"),
    ("Jarvis Core", "system", "STORES_IN", "SQLite WAL", "concept"),
    ("SQLite WAL", "concept", "SYNCS_WITH", "Neo4j Graph", "concept"),
    ("Jarvis Core", "system", "GUARDS_WITH", "Token Auth", "concept"),
    ("Capstone Demo", "event", "USES", "GraphRAG", "concept"),
    ("GraphRAG", "concept", "COMBINES", "SQLite WAL", "concept"),
    ("GraphRAG", "concept", "COMBINES", "Neo4j Graph", "concept"),
    ("Capstone Demo", "event", "PRESENTED_TO", "Prof. Sharma", "person"),
    ("Rohan Verma", "person", "WORKS_ON", "Capstone Demo", "event"),
    ("YouTube Queue", "system", "REQUIRES", "Explicit Approval", "concept"),
]


def build_demo_graph() -> Tuple[List[Dict[str, Any]], List[List[Any]]]:
    nodes_map: Dict[str, int] = {}
    nodes: List[Dict[str, Any]] = []
    edges: List[List[Any]] = []

    def get_idx(name: str, kind: str) -> int:
        key = name.lower()
        if key in nodes_map:
            return nodes_map[key]
        idx = len(nodes)
        nodes_map[key] = idx
        nodes.append({"id": idx, "label": name, "kind": kind, "degree": 0})
        return idx

    for src, st, rel, dst, dt in SAMPLE_LINKS:
        s_i = get_idx(src, st)
        d_i = get_idx(dst, dt)
        nodes[s_i]["degree"] += 1
        nodes[d_i]["degree"] += 1
        edges.append([s_i, d_i, rel])

    n = len(nodes)
    order = sorted(range(n), key=lambda i: -nodes[i]["degree"])
    for rank, idx in enumerate(order):
        if rank == 0:
            x = y = z = 0.0
        else:
            k = rank - 1
            m = n - 1
            phi = math.acos(1.0 - 2.0 * (k + 0.5) / m)
            theta = math.pi * (1.0 + math.sqrt(5.0)) * k
            rad = 68.0 + 78.0 * math.sqrt((k + 1.0) / m)
            x = math.sin(phi) * math.cos(theta) * rad
            y = math.cos(phi) * rad
            z = math.sin(phi) * math.sin(theta) * rad
        nodes[idx]["x"] = round(x, 1)
        nodes[idx]["y"] = round(y, 1)
        nodes[idx]["z"] = round(z, 1)
        nodes[idx]["r"] = round(min(7.0, 3.2 + nodes[idx]["degree"] * 0.6), 2)
    return nodes, edges


def get_demo_telemetry(start_ts: float) -> Dict[str, Any]:
    elapsed = time.time() - start_ts
    cpu = round(18.0 + 11.0 * (0.5 + 0.5 * math.sin(elapsed * 0.55)), 1)
    ram_used = round(6.8 + 0.6 * math.sin(elapsed * 0.25), 2)
    ram_total = 16.0
    return {
        "ram_used_gb": ram_used,
        "ram_total_gb": ram_total,
        "ram_percent": round(ram_used / ram_total * 100, 1),
        "cpu_percent": cpu,
        "llama_online": True,
        "llama_sleeping": False,
        "api_online": True,
        "neo4j_online": True,
        "demo_mode": True,
        "procs": {
            "llama": {"mb": 2140.0, "count": 1},
            "open_webui": {"mb": 420.0, "count": 1},
            "jarvis_api": {"mb": 92.0, "count": 1},
            "neo4j": {"mb": 680.0, "count": 1},
            "wispr": {"mb": 145.0, "count": 1},
        },
        "counts": {
            "pdfs": len(SAMPLE_PDFS),
            "files": len(SAMPLE_FILES),
            "notes": len(SAMPLE_MEMORIES),
            "chats": len(SAMPLE_CHATS),
            "contacts": len(SAMPLE_CONTACTS),
        },
        "hand_online": False,
        "gesture_seq": 0,
        "ts": time.time(),
    }


def make_demo_reply(prompt: str) -> str:
    low = (prompt or "").lower().strip()
    if low.startswith("@gemini"):
        return (
            "[DEMO • routed → Gemini Search Grounding]\n"
            "In live mode, this prompt would query Gemini with Google Search citations while keeping "
            "your local memory private."
        )
    if low.startswith("@claude"):
        return (
            "[DEMO • routed → Claude]\n"
            "In live mode, heavy coding/refactoring prompts route to Claude when ANTHROPIC_API_KEY is set."
        )
    if "capstone" in low or "demo" in low or "remember" in low or "memory" in low:
        return (
            "[DEMO • local GraphRAG recall]\n"
            "Found in sample memory (#1): Capstone Demo is on Friday at 3:00 PM — presenting Hybrid Vector + "
            "Neo4j GraphRAG recall and safety gates to Prof. Sharma."
        )
    if "whatsapp" in low or "email" in low or "message" in low:
        return (
            "[DEMO • safe draft mode]\n"
            "Draft created (nothing sent). Live defaults keep CONFIRM_WHATSAPP=true, CONFIRM_EMAIL=true, "
            "and JARVIS_AUTO_SEND_WHATSAPP=false until you explicitly approve."
        )
    if "cpu" in low or "ram" in low or "stat" in low:
        return (
            "[DEMO • live telemetry]\n"
            "Showing simulated host metrics so anyone can explore the HUD without installing dependencies. "
            "Run Setup-Jarvis.bat (or `python setup_wizard.py`) to connect your real machine."
        )
    if "youtube" in low:
        return (
            "[DEMO • approval-gated queue]\n"
            "YouTube uploads always start as drafts fingerprinted with size + 8MB head/tail SHA-256 and "
            "stay blocked until `approved=True` is explicitly confirmed."
        )
    return (
        "[DEMO MODE — sample response]\n"
        f"You asked: \"{prompt}\"\n"
        "Try clicking the orbiting nodes (PDFs, NOTES, CHATS, FILES, CONTACTS), opening 3D Hologram, "
        "or typing: \"When is my capstone demo?\", \"@gemini latest news\", or \"Draft a WhatsApp message to Rohan\"."
    )


def inject_demo_shim(html_bytes: bytes, is_3d: bool = False) -> bytes:
    """Inject a lightweight client shim so real HUDs run standalone against this demo server."""
    banner_html = ""
    if not is_3d:
        banner_html = (
            '<div id="demoBanner" style="position:fixed;top:92px;left:50%;transform:translateX(-50%);'
            'z-index:35;background:rgba(245,158,11,0.16);border:1px solid rgba(251,191,36,0.65);'
            'color:#fde68a;padding:3px 10px;border-radius:999px;font:9px Consolas,monospace;'
            'letter-spacing:0.08em;backdrop-filter:blur(6px);pointer-events:none;white-space:nowrap;">'
            'DEMO MODE &bull; SAMPLE DATA &bull; NO GPU OR API KEYS'
            '</div>'
        )
    shim = (
        "<script>(()=>{"
        "window.__JARVIS_DEMO__=true;"
        "const origFetch=window.fetch.bind(window);"
        "window.fetch=(u,o)=>{"
        "if(typeof u==='string'&&u.startsWith('http://127.0.0.1:8096')){"
        "u=location.origin+u.slice('http://127.0.0.1:8096'.length);"
        "}"
        "return origFetch(u,o);};"
        "const OrigWS=window.WebSocket;"
        "window.WebSocket=class MockWS{"
        "constructor(url){"
        "if(String(url).includes('127.0.0.1:8765')){"
        "this.readyState=1;this.url=url;"
        "this.send=()=>{};this.close=()=>{};"
        "this.addEventListener=()=>{};this.removeEventListener=()=>{};"
        "setTimeout(()=>{if(this.onopen)this.onopen({type:'open'});},50);"
        "return;}"
        "return new OrigWS(url);}};"
        "})();</script>"
    )
    text = html_bytes.decode("utf-8-sig")
    hi = text.lower().find("<head>")
    hi = hi + 6 if hi >= 0 else 0
    text = text[:hi] + shim + text[hi:]
    if banner_html:
        bi = text.lower().find("</body>")
        if bi >= 0:
            text = text[:bi] + banner_html + text[bi:]
    return text.encode("utf-8")


def _module_items(mod: str, q: str) -> Dict[str, Any]:
    mapping = {
        "pdfs": SAMPLE_PDFS,
        "notes": SAMPLE_MEMORIES,
        "chats": SAMPLE_CHATS,
        "contacts": SAMPLE_CONTACTS,
        "files": SAMPLE_FILES,
    }
    items = mapping.get(mod, SAMPLE_FILES)
    ql = q.strip().lower()
    if ql:
        items = [it for it in items if ql in json.dumps(it).lower()]
    return {"ok": True, "module": mod, "items": items, "demo": True}


def create_demo_server(host: str = "127.0.0.1", port: int = 8097) -> ThreadingHTTPServer:
    start_ts = time.time()
    graph_nodes, graph_edges = build_demo_graph()

    class DemoHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_cors(self) -> None:
            origin = self.headers.get("Origin")
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Vary", "Origin")

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html: bytes) -> None:
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def _read_json(self) -> Dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return {}
            if length <= 0 or length > 2 * 1024 * 1024:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8", errors="ignore"))
            except Exception:
                return {}

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)

            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path in ("/", "/hud"):
                self._send_html(inject_demo_shim(HUD_HTML.read_bytes(), is_3d=False))
                return
            if path == "/hud/3d":
                self._send_html(inject_demo_shim(HOLO_3D_HTML.read_bytes(), is_3d=True))
                return
            if path == "/health":
                self._send_json(200, {"ok": True, "service": "jarvis_demo", "demo_mode": True, "ts": time.time()})
                return
            if path == "/hud/telemetry":
                self._send_json(200, get_demo_telemetry(start_ts))
                return
            if path == "/hud/graph":
                self._send_json(200, {
                    "online": True,
                    "nodes": graph_nodes,
                    "edges": graph_edges,
                    "node_count": len(graph_nodes),
                    "edge_count": len(graph_edges),
                    "demo": True,
                })
                return
            if path == "/hud/pdfs":
                q = (qs.get("q") or [""])[0]
                self._send_json(200, _module_items("pdfs", q))
                return
            if path == "/hud/module":
                mod = (qs.get("name") or ["pdfs"])[0]
                q = (qs.get("q") or [""])[0]
                self._send_json(200, _module_items(mod, q))
                return
            if path == "/hud/gesture":
                self._send_json(200, {"events": [], "seq": 0})
                return
            if path == "/hud/audio":
                self._send_json(200, {
                    "ok": True,
                    "demo": True,
                    "presets": ["focus", "gaming", "meeting", "night"],
                    "sessions": [{"app": "Spotify", "volume": 35}, {"app": "Chrome", "volume": 70}],
                })
                return
            if path == "/hud/briefing":
                self._send_json(200, {
                    "ok": True,
                    "demo": True,
                    "summary": "Demo Briefing: 1 Capstone Demo (Fri 3:00 PM), 2 unread emails (draft-first), all 5 mock services online.",
                })
                return
            if path == "/hud/macros":
                self._send_json(200, {
                    "ok": True,
                    "demo": True,
                    "macros": [
                        {"name": "focus", "description": "Mute alerts, Spotify 35%, open notes"},
                        {"name": "valorant", "description": "Switch to game-mode power & audio preset"},
                        {"name": "morning", "description": "Daily briefing + calendar check"},
                    ],
                })
                return
            if path == "/hud/recorder":
                self._send_json(200, {"ok": True, "demo": True, "connected": False, "recording": False, "note": "OBS optional (demo mode)"})
                return
            if path == "/hud/youtube/queue":
                self._send_json(200, {
                    "ok": True,
                    "demo": True,
                    "queue": [
                        {"id": "demo-01", "title": "Jarvis Local AI — Demo Clip", "status": "draft", "privacy": "unlisted"},
                    ],
                })
                return
            if path == "/hud/staged_file":
                self._send_json(200, {"ok": True, "file": None, "demo": True})
                return
            if path == "/hud/3d_cmd":
                self._send_json(200, {"commands": [], "seq": 0})
                return
            if path == "/hud/openwebui":
                self._send_json(200, {"ok": False, "demo": True, "note": "Open WebUI runs on :3000 in live mode."})
                return
            if path == "/v1/models":
                self._send_json(200, {"object": "list", "data": [{"id": "jarvis-demo", "object": "model", "owned_by": "jarvis-local-ai"}]})
                return
            self._send_json(404, {"error": f"Demo route not found: {path}"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/")
            body = self._read_json()

            if path == "/v1/chat/completions":
                msgs = body.get("messages") or []
                prompt = str((msgs[-1] if msgs else {}).get("content") or "")
                reply = make_demo_reply(prompt)
                self._send_json(200, {
                    "id": "chatcmpl-demo",
                    "object": "chat.completion",
                    "model": "jarvis-demo",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                })
                return
            if path in ("/hud/command", "/hud/route"):
                prompt = str(body.get("prompt") or "")
                self._send_json(200, {
                    "ok": True,
                    "handled": True,
                    "demo": True,
                    "provider": "demo",
                    "answer": make_demo_reply(prompt),
                    "reply": make_demo_reply(prompt),
                })
                return
            if path == "/hud/ask_pdf":
                q = str(body.get("question") or body.get("prompt") or "")
                self._send_json(200, {"ok": True, "answer": make_demo_reply(q), "demo": True})
                return
            if path == "/hud/open":
                self._send_json(200, {"ok": True, "demo": True, "note": "File open disabled in demo mode."})
                return
            if path in ("/hud/audio/preset", "/hud/audio/set", "/hud/brightness", "/hud/macro"):
                self._send_json(200, {"ok": True, "demo": True, "message": "Simulated in demo mode."})
                return
            if path == "/hud/recorder":
                self._send_json(200, {"ok": False, "demo": True, "error": "OBS is disabled in demo mode."})
                return
            if path == "/hud/youtube/approve":
                self._send_json(200, {"ok": False, "demo": True, "error": "Uploads are disabled in demo mode."})
                return
            if path in ("/hud/youtube/draft", "/hud/youtube/reject", "/hud/3d_voice", "/hud/gesture"):
                self._send_json(200, {"ok": True, "demo": True})
                return
            self._send_json(200, {"ok": True, "demo": True, "note": "Action simulated in demo mode."})

    return ThreadingHTTPServer((host, port), DemoHandler)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-setup interactive Jarvis HUD demo server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the browser")
    args = parser.parse_args(argv)

    server = create_demo_server(host=args.host, port=args.port)
    url = f"http://{args.host}:{args.port}/hud"
    url_3d = f"http://{args.host}:{args.port}/hud/3d"
    print("\n=== Jarvis Local AI — Zero-Setup Demo Mode ===")
    print(f"  HUD Dashboard   : {url}")
    print(f"  3D Hologram     : {url_3d}")
    print("  Press Ctrl+C to stop.\n")

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDemo stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
