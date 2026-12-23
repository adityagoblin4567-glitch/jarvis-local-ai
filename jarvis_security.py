"""Local API protection: Host check, origin allow-list and a shared secret token."""
from __future__ import annotations

import hmac
import json
import secrets
from urllib.parse import parse_qs, urlparse

from jarvis_config import CONFIG_DIR, get_env, get_int

TOKEN_FILE = CONFIG_DIR / "api_token.txt"
API_PORT = get_int("JARVIS_API_PORT", 8095)
UPGRADES_PORT = get_int("UPGRADES_PORT", 8096)
WS_PORT = get_int("JARVIS_WS_PORT", 8765)
ALLOWED_ORIGINS = [
    f"http://{h}:{p}"
    for h in ("127.0.0.1", "localhost")
    for p in dict.fromkeys((API_PORT, UPGRADES_PORT))
]
PUBLIC_PATHS = {"/", "/health", "/hud", "/hud/3d"}  # GET only, no private data


def get_token() -> str:
    token = get_env("JARVIS_TOKEN").strip()
    if token:
        return token
    try:
        with open(TOKEN_FILE, "x", encoding="utf-8") as f:  # "x": only one process creates it
            f.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError(f"{TOKEN_FILE} is empty. Delete it and restart.")
    return token


def auth_headers() -> dict:
    return {"Authorization": f"Bearer {get_token()}"}


def token_ok(sent: str) -> bool:
    return hmac.compare_digest((sent or "").encode(), get_token().encode())


def check_request(handler) -> bool:
    """Return True if allowed; otherwise send 403 and return False."""
    port = handler.server.server_address[1]
    url = urlparse(handler.path)
    path = url.path.rstrip("/") or "/"
    origin = handler.headers.get("Origin")
    ok = handler.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")
    ok = ok and (origin is None or origin in ALLOWED_ORIGINS)
    if ok and not (handler.command == "OPTIONS" or (handler.command == "GET" and path in PUBLIC_PATHS)):
        auth = handler.headers.get("Authorization", "")
        sent = auth[7:] if auth.startswith("Bearer ") else (parse_qs(url.query).get("token") or [""])[0]
        ok = token_ok(sent)
    if not ok:
        handler.close_connection = True
        handler.send_response(403)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
    return ok


def send_cors(handler) -> None:
    origin = handler.headers.get("Origin")
    if origin in ALLOWED_ORIGINS:
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")


def inject_token(html: bytes) -> bytes:
    """Make our own HUD pages send the token. Other websites cannot read this page."""
    tok_js = json.dumps(get_token()).replace("</", "<\\/")
    ports_js = json.dumps([str(API_PORT), str(UPGRADES_PORT), str(WS_PORT)])
    js = (
        f"<script>(()=>{{const T={tok_js};const P={ports_js};"
        "const ours=u=>{const x=new URL(u,location.href);"
        "return ['127.0.0.1','localhost'].includes(x.hostname)&&P.includes(x.port)};"
        "const add=u=>{const x=new URL(u,location.href);x.searchParams.set('token',T);return x.href};"
        "const f=window.fetch;window.fetch=(u,o={})=>{"
        "const url=u instanceof Request?u.url:u;"
        "if(typeof url==='string'||url instanceof URL){if(ours(url)){"
        "const h=new Headers((u instanceof Request?u.headers:undefined)||o.headers||{});"
        "h.set('Authorization','Bearer '+T);"
        "if(u instanceof Request){u=new Request(u,{headers:h})}else{o={...o,headers:h}}}}"
        "return f(u,o)};"
        "const W=window.WebSocket;window.WebSocket=class extends W{constructor(u,p){super(ours(u)?add(u):u,p)}};"
        "const b=navigator.sendBeacon.bind(navigator);navigator.sendBeacon=(u,d)=>b(ours(u)?add(u):u,d);"
        "})();</script>"
    )
    text = html.decode("utf-8-sig")
    i = text.lower().find("<head>")
    i = i + 6 if i >= 0 else 0
    return (text[:i] + js + text[i:]).encode("utf-8")
