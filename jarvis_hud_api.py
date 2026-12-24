import datetime
import json
import math
import os
import sqlite3
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psutil

import jarvis_security
from jarvis_config import CONFIG_DIR, get_env
from jarvis_utils import extract_pdf_text, get_logger, is_path_within, parse_content_length

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HUD_HTML_PATH = os.path.join(BASE_DIR, "hud", "jarvis_hud.html")
LLAMA_PROPS_URL = "http://127.0.0.1:8080/props"
MAX_HUD_BODY_BYTES = 1 * 1024 * 1024
_log = get_logger("JarvisHUDAPI")

SEMANTIC_DB = os.path.join(BASE_DIR, "semantic_memory.db")
MEMORY_DB = os.path.join(BASE_DIR, "jarvis_memory.db")
FILE_INDEX_DB = os.path.join(BASE_DIR, "file_index.db")
_WEBUI_DATA_DIR = get_env("DATA_DIR", os.path.join(os.path.expanduser("~"), ".open-webui"))
WEBUI_DB = os.path.join(_WEBUI_DATA_DIR, "webui.db")

SAFE_OPEN_EXTS = {".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".wav",
                  ".mp4", ".mkv", ".docx", ".xlsx", ".pptx", ".csv"}
_BLOCKED_SEGMENTS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", "appdata"}
_BLOCKED_NAMES = {".env", "credentials.json", "gmail_token.json", "calendar_token.json", "youtube_token.json", "api_token.txt"}

_lock = threading.Lock()
_telemetry_cache = {"ts": 0.0, "data": None}
_proc_cache = {"ts": 0.0, "data": None}
_counts_cache = {"ts": 0.0, "data": None}
_neo_cache = {"ts": 0.0, "online": False}
_graph_cache = {"ts": 0.0, "data": None}

_gesture_events = deque(maxlen=60)
_gesture_seq = 0
_last_hand_ts = 0.0

try:
    psutil.cpu_percent(interval=None)
except Exception:
    pass


def _ro_connect(db_path: str) -> sqlite3.Connection | None:
    if not os.path.exists(db_path):
        return None
    try:
        uri = "file:" + db_path.replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.5)
        con.row_factory = sqlite3.Row
        return con
    except Exception:
        try:
            con = sqlite3.connect(db_path, timeout=1.5)
            con.row_factory = sqlite3.Row
            return con
        except Exception:
            return None


def _norm_ts(val) -> float:
    try:
        t = float(val or 0)
        return t / 1000.0 if t > 1e12 else t
    except (TypeError, ValueError):
        return 0.0


def _fmt_ts(ts: float) -> str:
    if ts <= 0:
        return ""
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M")
    except Exception:
        return ""


def _fmt_size(n: int) -> str:
    val = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return ""


def _is_sensitive_path(real_path: str, home_path: str | None = None) -> bool:
    p = Path(real_path)
    name_low = p.name.lower()
    if name_low in _BLOCKED_NAMES or name_low.startswith(".env.") or name_low.endswith((".key", ".pem")):
        return True
    if is_path_within(real_path, [CONFIG_DIR]):
        return True
    check_parts = p.parts
    if home_path:
        try:
            check_parts = p.relative_to(Path(home_path)).parts
        except ValueError:
            check_parts = p.parts
    parts_low = {part.lower() for part in check_parts}
    if parts_low & _BLOCKED_SEGMENTS:
        return True
    return False


def _is_path_allowed(norm_path: str) -> bool:
    real = os.path.realpath(norm_path)
    home_real = os.path.realpath(os.path.expanduser("~"))
    if _is_sensitive_path(real, home_path=home_real):
        return False
    real_low = real.lower()
    home_low = home_real.lower()
    if real_low == home_low or real_low.startswith(home_low.rstrip(os.sep) + os.sep):
        return True
    con = _ro_connect(FILE_INDEX_DB)
    if con is not None:
        try:
            hit = con.execute(
                "SELECT 1 FROM files WHERE lower(full_path) = ? LIMIT 1",
                (real_low,),
            ).fetchone()
            return hit is not None
        finally:
            con.close()
    return False


def get_hud_html() -> bytes | None:
    if not os.path.exists(HUD_HTML_PATH):
        return None
    with open(HUD_HTML_PATH, "rb") as f:
        return f.read()


def _check_llama_props() -> tuple[bool, bool | None]:
    base = get_env("LLAMA_API_BASE", "http://127.0.0.1:8080").rstrip("/")
    for url, is_ollama in ((f"{base}/props", False), (f"{base}/api/tags", True)):
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=0.6) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if is_ollama:
                return ("models" in payload), False
            sleeping = payload.get("is_sleeping")
            return True, (sleeping if isinstance(sleeping, bool) else None)
        except Exception:
            continue
    return False, None


def _get_proc_summary() -> dict:
    now = time.time()
    if _proc_cache["data"] is not None and (now - _proc_cache["ts"]) < 8.0:
        return _proc_cache["data"]

    buckets = {
        "llama": {"mb": 0.0, "count": 0},
        "open_webui": {"mb": 0.0, "count": 0},
        "jarvis_api": {"mb": 0.0, "count": 0},
        "neo4j": {"mb": 0.0, "count": 0},
        "wispr": {"mb": 0.0, "count": 0},
    }
    try:
        for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
            try:
                name = (p.info.get("name") or "").lower()
                cmd = " ".join(p.info.get("cmdline") or []).lower()
                mem = p.info.get("memory_info")
                mb = (mem.rss / (1024 * 1024)) if mem else 0.0

                key = None
                if name.startswith("llama"):
                    key = "llama"
                elif name.startswith("java") and "neo4j" in cmd:
                    key = "neo4j"
                elif "python" in name and "open-webui" in cmd:
                    key = "open_webui"
                elif "python" in name and "jarvis_api.py" in cmd:
                    key = "jarvis_api"
                elif "wispr" in name:
                    key = "wispr"

                if key:
                    buckets[key]["mb"] += mb
                    if mb >= 5.0 or key == "llama":
                        buckets[key]["count"] += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass

    for b in buckets.values():
        b["mb"] = round(b["mb"], 1)

    _proc_cache["ts"] = now
    _proc_cache["data"] = buckets
    return buckets


def _get_module_counts() -> dict:
    now = time.time()
    if _counts_cache["data"] is not None and (now - _counts_cache["ts"]) < 20.0:
        return _counts_cache["data"]

    counts = {"pdfs": 0, "files": 0, "notes": 0, "chats": 0, "contacts": 0}
    queries = (
        (FILE_INDEX_DB, "SELECT COUNT(*) FROM files WHERE ext_lower IN ('.pdf','pdf') OR name_lower LIKE '%.pdf'", "pdfs"),
        (FILE_INDEX_DB, "SELECT COUNT(*) FROM files", "files"),
        (SEMANTIC_DB, "SELECT COUNT(*) FROM memories", "notes"),
        (SEMANTIC_DB, "SELECT COUNT(*) FROM chat_history WHERE role='user'", "chats"),
        (MEMORY_DB, "SELECT COUNT(*) FROM entities", "contacts"),
    )
    for db_path, sql, key in queries:
        con = _ro_connect(db_path)
        if con is not None:
            try:
                counts[key] = int(con.execute(sql).fetchone()[0])
            except Exception:
                pass
            finally:
                con.close()

    _counts_cache["ts"] = now
    _counts_cache["data"] = counts
    return counts


def _check_neo4j_online() -> bool:
    now = time.time()
    with _lock:
        if (now - _neo_cache["ts"]) < 15.0:
            return _neo_cache["online"]
    import socket
    online = False
    try:
        from jarvis_config import load_env
        import jarvis_graph
        uri = load_env().get("NEO4J_URI", "bolt://127.0.0.1:7687")
        u = urlparse(uri)
        host = u.hostname or "127.0.0.1"
        port = u.port or 7687
        with socket.create_connection((host, port), timeout=0.25):
            pass
        online = bool(jarvis_graph.is_graph_available())
    except Exception:
        online = False
    with _lock:
        _neo_cache["ts"] = now
        _neo_cache["online"] = online
    return online


def get_telemetry() -> dict:
    now = time.time()
    with _lock:
        if _telemetry_cache["data"] is not None and (now - _telemetry_cache["ts"]) < 1.8:
            cached = dict(_telemetry_cache["data"])
            cached["hand_online"] = (now - _last_hand_ts) < 3.0
            cached["gesture_seq"] = _gesture_seq
            return cached

    vm = psutil.virtual_memory()
    try:
        cpu = round(psutil.cpu_percent(interval=None), 1)
    except Exception:
        cpu = 0.0

    llama_online, llama_sleeping = _check_llama_props()
    data = {
        "ram_used_gb": round((vm.total - vm.available) / (1024 ** 3), 2),
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "ram_percent": round(vm.percent, 1),
        "cpu_percent": cpu,
        "llama_online": llama_online,
        "llama_sleeping": llama_sleeping,
        "api_online": True,
        "neo4j_online": _check_neo4j_online(),
        "procs": _get_proc_summary(),
        "counts": _get_module_counts(),
        "hand_online": (now - _last_hand_ts) < 3.0,
        "gesture_seq": _gesture_seq,
        "ts": now,
    }
    with _lock:
        _telemetry_cache["ts"] = now
        _telemetry_cache["data"] = data
    return data


def list_pdfs(query: str = "", limit: int = 80) -> dict:
    q_low = (query or "").strip().lower()
    limit = max(1, min(200, int(limit or 80)))
    items = []
    con = _ro_connect(FILE_INDEX_DB)
    if con is None:
        return {"ok": False, "items": [], "count": 0, "error": "file_index.db not found"}

    try:
        where = ["(ext_lower IN ('.pdf', 'pdf') OR name_lower LIKE '%.pdf')"]
        params = []
        if q_low:
            where.append("(name_lower LIKE ? OR lower(parent) LIKE ?)")
            like = f"%{q_low}%"
            params.extend([like, like])

        sql = (
            "SELECT name, parent, full_path, size_bytes, mtime FROM files "
            f"WHERE {' AND '.join(where)} ORDER BY mtime DESC LIMIT ?"
        )
        params.append(limit)
        for r in con.execute(sql, params).fetchall():
            ts = _norm_ts(r["mtime"])
            items.append({
                "type": "pdf",
                "name": r["name"],
                "title": r["name"],
                "parent": r["parent"],
                "path": r["full_path"],
                "text": r["full_path"],
                "source": "PDF",
                "size": _fmt_size(r["size_bytes"]),
                "ts": ts,
                "time_str": _fmt_ts(ts),
            })
    finally:
        con.close()

    return {"ok": True, "query": query, "count": len(items), "items": items}


def list_module_items(module: str, query: str = "", limit: int = 60) -> dict:
    mod = (module or "").strip().lower()
    q_low = (query or "").strip().lower()
    limit = max(1, min(150, int(limit or 60)))

    if mod in ("pdf", "pdfs"):
        res = list_pdfs(query=query, limit=limit)
        res["module"] = "PDFs"
        return res

    items = []
    if mod in ("files", "file"):
        con = _ro_connect(FILE_INDEX_DB)
        if con is not None:
            try:
                if q_low:
                    like = f"%{q_low}%"
                    rows = con.execute(
                        "SELECT name, parent, full_path, ext_lower, size_bytes, mtime FROM files "
                        "WHERE name_lower LIKE ? OR lower(parent) LIKE ? ORDER BY mtime DESC LIMIT ?",
                        (like, like, limit),
                    ).fetchall()
                else:
                    rows = con.execute(
                        "SELECT name, parent, full_path, ext_lower, size_bytes, mtime FROM files "
                        "ORDER BY mtime DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                for r in rows:
                    ext = (r["ext_lower"] or "").lstrip(".").upper() or "FILE"
                    is_pdf = ext == "PDF" or str(r["name"]).lower().endswith(".pdf")
                    ts = _norm_ts(r["mtime"])
                    items.append({
                        "type": "pdf" if is_pdf else "file",
                        "name": r["name"],
                        "title": r["name"],
                        "parent": r["parent"],
                        "path": r["full_path"],
                        "text": r["full_path"],
                        "source": ext,
                        "size": _fmt_size(r["size_bytes"]),
                        "ts": ts,
                        "time_str": _fmt_ts(ts),
                    })
            finally:
                con.close()
        return {"ok": True, "module": "FILES", "count": len(items), "items": items}

    if mod in ("notes", "memory", "memories"):
        con = _ro_connect(SEMANTIC_DB)
        if con is not None:
            try:
                rows = con.execute(
                    "SELECT content, category, tags, created_at, updated_at FROM memories ORDER BY updated_at DESC LIMIT 100"
                ).fetchall()
                for r in rows:
                    content = str(r["content"] or "").strip()
                    cat = str(r["category"] or "note")
                    tags = str(r["tags"] or "")
                    if q_low and (q_low not in content.lower() and q_low not in tags.lower() and q_low not in cat.lower()):
                        continue
                    ts = _norm_ts(r["updated_at"] or r["created_at"])
                    items.append({
                        "type": "note",
                        "title": content[:80],
                        "text": content,
                        "source": f"MEMORY [{cat}]",
                        "size": tags,
                        "ts": ts,
                        "time_str": _fmt_ts(ts),
                    })
            finally:
                con.close()
        return {"ok": True, "module": "NOTES & MEMORY", "count": len(items), "items": items[:limit]}

    if mod in ("chats", "chat", "openui"):
        seen = set()
        con = _ro_connect(SEMANTIC_DB)
        if con is not None:
            try:
                rows = con.execute(
                    "SELECT role, content, created_at FROM chat_history WHERE role='user' ORDER BY created_at DESC LIMIT 120"
                ).fetchall()
                for r in rows:
                    content = str(r["content"] or "").strip()
                    if not content or (q_low and q_low not in content.lower()):
                        continue
                    ts = _norm_ts(r["created_at"])
                    key = (content.lower()[:80], int(ts // 60))
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append({
                        "type": "chat",
                        "title": content[:80],
                        "text": content,
                        "source": "JARVIS CHAT",
                        "ts": ts,
                        "time_str": _fmt_ts(ts),
                    })
            finally:
                con.close()

        wcon = _ro_connect(WEBUI_DB)
        if wcon is not None:
            try:
                tables = {r[0] for r in wcon.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "chat" in tables:
                    cols = {r[1] for r in wcon.execute("PRAGMA table_info(chat)")}
                    sel = [c for c in ("title", "chat", "updated_at", "created_at") if c in cols]
                    order_col = "updated_at" if "updated_at" in cols else "rowid"
                    for row in wcon.execute(f"SELECT {', '.join(sel)} FROM chat ORDER BY {order_col} DESC LIMIT 60").fetchall():
                        title = str(row["title"] or "").strip() if "title" in cols else ""
                        chat_ts = _norm_ts(row["updated_at"] if "updated_at" in cols else (row["created_at"] if "created_at" in cols else 0))
                        raw = row["chat"] if "chat" in cols else ""
                        msgs = []
                        try:
                            parsed = json.loads(raw) if isinstance(raw, str) else {}
                            if isinstance(parsed.get("history"), dict) and isinstance(parsed["history"].get("messages"), dict):
                                msgs = list(parsed["history"]["messages"].values())
                            elif isinstance(parsed.get("messages"), list):
                                msgs = parsed["messages"]
                        except Exception:
                            msgs = []
                        for m in msgs:
                            if not isinstance(m, dict) or m.get("role") != "user":
                                continue
                            c = m.get("content", "")
                            if isinstance(c, list):
                                c = " ".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
                            text = str(c or "").strip()
                            if not text or (q_low and q_low not in text.lower() and q_low not in title.lower()):
                                continue
                            m_ts = _norm_ts(m.get("timestamp")) or chat_ts
                            key = (text.lower()[:80], int(m_ts // 60))
                            if key in seen:
                                continue
                            seen.add(key)
                            items.append({
                                "type": "chat",
                                "title": title or text[:80],
                                "text": text,
                                "source": "OPEN WEBUI",
                                "ts": m_ts,
                                "time_str": _fmt_ts(m_ts),
                            })
            except Exception:
                pass
            finally:
                wcon.close()

        items.sort(key=lambda x: x["ts"], reverse=True)
        return {"ok": True, "module": "CHATS", "count": len(items[:limit]), "items": items[:limit]}

    if mod in ("contacts", "people"):
        con = _ro_connect(MEMORY_DB)
        if con is not None:
            try:
                if q_low:
                    like = f"%{q_low}%"
                    rows = con.execute(
                        "SELECT name, nickname, phone, email, notes, profile_text, use_count, last_used FROM entities "
                        "WHERE lower(name) LIKE ? OR lower(nickname) LIKE ? OR lower(notes) LIKE ? "
                        "ORDER BY use_count DESC, last_used DESC, name ASC LIMIT ?",
                        (like, like, like, limit),
                    ).fetchall()
                else:
                    rows = con.execute(
                        "SELECT name, nickname, phone, email, notes, profile_text, use_count, last_used FROM entities "
                        "ORDER BY use_count DESC, last_used DESC, id ASC LIMIT ?",
                        (limit,),
                    ).fetchall()
                for r in rows:
                    bits = [x for x in (r["nickname"], r["phone"], r["email"], r["notes"], r["profile_text"]) if x]
                    ts = _norm_ts(r["last_used"])
                    items.append({
                        "type": "contact",
                        "title": r["name"],
                        "text": " • ".join(bits) if bits else "Saved entity in Jarvis memory",
                        "source": f"CONTACT ({r['use_count']}x)" if r["use_count"] else "CONTACT",
                        "ts": ts,
                        "time_str": _fmt_ts(ts),
                    })
            finally:
                con.close()
        return {"ok": True, "module": "CONTACTS", "count": len(items), "items": items}

    return {"ok": True, "module": mod.upper(), "count": 0, "items": []}


def _extract_pdf_text(pdf_path: str, max_chars: int = 28000) -> str:
    return extract_pdf_text(pdf_path, max_chars=max_chars, page_labels=True)


def ask_about_pdf(path_str: str, prompt: str, brain_lock=None) -> dict:
    raw = (path_str or "").strip()
    user_prompt = (prompt or "").strip() or "Summarize this PDF clearly and list the main points."
    if not raw:
        return {"ok": False, "error": "No PDF path provided"}

    norm = os.path.abspath(raw)
    if not os.path.exists(norm):
        return {"ok": False, "error": f"PDF not found on disk: {norm}"}
    if not _is_path_allowed(norm):
        return {"ok": False, "error": "PDF is outside your indexed user folders"}

    filename = os.path.basename(norm)
    extracted = _extract_pdf_text(norm)

    import jarvis_brain
    import jarvis_pdf

    def _run():
        if len(extracted.strip()) >= 40 and hasattr(jarvis_pdf, "answer_uploaded_context"):
            doc_ctx = f"<source>{filename} ({norm})</source>\n<context>\n{extracted}\n</context>"
            return jarvis_pdf.answer_uploaded_context(user_prompt, doc_ctx)
        # Fallback for scanned/image PDFs or custom routing
        return jarvis_brain.handle(f'Read the PDF "{filename}" at "{norm}" and {user_prompt}')

    try:
        if brain_lock is not None:
            with brain_lock:
                reply = _run()
        else:
            reply = _run()
        return {
            "ok": True,
            "file": filename,
            "path": norm,
            "chars_read": len(extracted),
            "reply": str(reply or "(No response)"),
        }
    except Exception as e:
        return {"ok": False, "error": f"Jarvis PDF error (make sure llama :8080 is running): {e}"}


def open_local_file(path_str: str, reveal: bool = False) -> dict:
    raw = (path_str or "").strip()
    if not raw:
        return {"ok": False, "error": "Empty file path"}
    norm = os.path.abspath(raw)
    if not os.path.exists(norm):
        return {"ok": False, "error": "File no longer exists on disk"}
    if not _is_path_allowed(norm):
        return {"ok": False, "error": "Path is outside your indexed user folders"}

    ext = os.path.splitext(norm)[1].lower()
    if reveal or ext not in SAFE_OPEN_EXTS:
        subprocess.Popen(["explorer", f"/select,{norm}"])
        return {"ok": True, "action": "revealed", "path": norm}

    os.startfile(norm)
    return {"ok": True, "action": "opened", "path": norm}


def _build_layout(links: list[dict]) -> tuple[list[dict], list[list]]:
    nodes_map: dict[str, int] = {}
    nodes: list[dict] = []
    edges: list[list] = []

    def get_idx(name: str, kind: str) -> int:
        low = name.lower()
        if low in nodes_map:
            idx = nodes_map[low]
            if nodes[idx]["kind"] == "concept" and kind and kind != "concept":
                nodes[idx]["kind"] = kind
            return idx
        idx = len(nodes)
        nodes_map[low] = idx
        nodes.append({"id": idx, "label": name, "kind": kind or "concept", "degree": 0})
        return idx

    for lk in links:
        src = str(lk.get("subject") or "").strip()
        dst = str(lk.get("object") or "").strip()
        if not src or not dst or src.lower() == dst.lower():
            continue
        s_idx = get_idx(src, str(lk.get("subject_type") or "concept"))
        d_idx = get_idx(dst, str(lk.get("object_type") or "concept"))
        rel = str(lk.get("relation") or "RELATED_TO")
        nodes[s_idx]["degree"] += 1
        nodes[d_idx]["degree"] += 1
        edges.append([s_idx, d_idx, rel])

    n = len(nodes)
    order = sorted(range(n), key=lambda i: -nodes[i]["degree"])
    for rank, idx in enumerate(order):
        if n == 1 or (rank == 0 and n > 3):
            x = y = z = 0.0
        else:
            k = rank if n <= 3 else rank - 1
            m = n if n <= 3 else n - 1
            phi = math.acos(1.0 - 2.0 * (k + 0.5) / m)
            theta = math.pi * (1.0 + math.sqrt(5.0)) * k
            rad = 68.0 + 78.0 * math.sqrt((k + 1.0) / m)
            x = math.sin(phi) * math.cos(theta) * rad
            y = math.cos(phi) * rad
            z = math.sin(phi) * math.sin(theta) * rad
        nodes[idx]["x"] = round(x, 1)
        nodes[idx]["y"] = round(y, 1)
        nodes[idx]["z"] = round(z, 1)
        nodes[idx]["r"] = round(min(7.0, 3.0 + nodes[idx]["degree"] * 0.55), 2)

    return nodes, edges


def get_graph_payload(topic: str = "", limit: int = 60) -> dict:
    topic = (topic or "").strip()
    limit = max(1, min(120, int(limit or 60)))
    now = time.time()

    if not topic:
        with _lock:
            if _graph_cache["data"] is not None and (now - _graph_cache["ts"]) < 15.0:
                return _graph_cache["data"]

    try:
        import jarvis_graph
        if not jarvis_graph.is_graph_available():
            with _lock:
                _neo_cache["ts"] = now
                _neo_cache["online"] = False
            return {"online": False, "nodes": [], "edges": [], "node_count": 0, "edge_count": 0, "topic": topic}

        links = jarvis_graph.list_graph_links(topic=topic, limit=limit)
        nodes, edges = _build_layout(links)
        payload = {
            "online": True,
            "nodes": nodes,
            "edges": edges,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "topic": topic,
        }
        with _lock:
            _neo_cache["ts"] = now
            _neo_cache["online"] = True
            if not topic:
                _graph_cache["ts"] = now
                _graph_cache["data"] = payload
        return payload
    except Exception as e:
        return {"online": False, "error": str(e), "nodes": [], "edges": [], "node_count": 0, "edge_count": 0, "topic": topic}


def push_gesture(payload: dict) -> int:
    global _gesture_seq, _last_hand_ts
    with _lock:
        _last_hand_ts = time.time()
        action_keys = ("dx", "dy", "zoomDelta", "swipe", "locked")
        if payload.get("heartbeat") and not any(k in payload for k in action_keys):
            return _gesture_seq
        _gesture_seq += 1
        evt = {"seq": _gesture_seq}
        for k in ("dx", "dy", "zoomDelta"):
            if k in payload:
                try:
                    evt[k] = float(payload[k])
                except (TypeError, ValueError):
                    pass
        if "swipe" in payload:
            try:
                evt["swipe"] = int(payload["swipe"])
            except (TypeError, ValueError):
                pass
        if isinstance(payload.get("locked"), bool):
            evt["locked"] = payload["locked"]
        _gesture_events.append(evt)
        return _gesture_seq


def get_gestures(since: int = 0) -> dict:
    now = time.time()
    with _lock:
        events = [e for e in _gesture_events if e["seq"] > since]
        return {
            "hand_online": (now - _last_hand_ts) < 3.0,
            "latest_seq": _gesture_seq,
            "events": events,
        }


def handle_get(handler, path: str) -> None:
    qs = parse_qs(urlparse(handler.path).query)
    if path == "/hud":
        html_bytes = get_hud_html()
        if html_bytes is None:
            handler._send_json(404, {"error": "hud/jarvis_hud.html not found"})
            return
        html_bytes = jarvis_security.inject_token(html_bytes)
        handler.send_response(200)
        handler._send_cors_headers()
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(html_bytes)))
        handler.end_headers()
        handler.wfile.write(html_bytes)
        return

    if path == "/hud/telemetry":
        handler._send_json(200, get_telemetry())
        return

    if path == "/hud/pdfs":
        q = (qs.get("q") or [""])[0]
        try:
            limit = int((qs.get("limit") or ["80"])[0])
        except ValueError:
            limit = 80
        handler._send_json(200, list_pdfs(query=q, limit=limit))
        return

    if path == "/hud/module":
        mod = (qs.get("name") or ["pdfs"])[0]
        q = (qs.get("q") or [""])[0]
        try:
            limit = int((qs.get("limit") or ["60"])[0])
        except ValueError:
            limit = 60
        handler._send_json(200, list_module_items(module=mod, query=q, limit=limit))
        return

    if path == "/hud/graph":
        topic = (qs.get("topic") or [""])[0]
        try:
            limit = int((qs.get("limit") or ["60"])[0])
        except ValueError:
            limit = 60
        handler._send_json(200, get_graph_payload(topic=topic, limit=limit))
        return

    if path == "/hud/gesture":
        try:
            since = int((qs.get("since") or ["0"])[0])
        except ValueError:
            since = 0
        handler._send_json(200, get_gestures(since=since))
        return

    handler._send_json(404, {"error": f"Unknown HUD route: {path}"})


def handle_post(handler, path: str, brain_lock=None) -> None:
    try:
        length = parse_content_length(handler.headers, MAX_HUD_BODY_BYTES)
    except ValueError as e:
        handler._send_json(413 if "exceeds" in str(e).lower() else 400, {"ok": False, "error": str(e)})
        return
    raw_body = handler.rfile.read(length) if length > 0 else b"{}"
    try:
        payload = json.loads(raw_body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected JSON object")
    except Exception as e:
        handler._send_json(400, {"ok": False, "error": f"Invalid JSON: {e}"})
        return

    if path == "/hud/ask_pdf":
        res = ask_about_pdf(
            str(payload.get("path") or ""),
            str(payload.get("prompt") or ""),
            brain_lock=brain_lock,
        )
        handler._send_json(200 if res.get("ok") else 400, res)
        return

    if path == "/hud/open":
        res = open_local_file(
            str(payload.get("path") or ""),
            reveal=bool(payload.get("reveal", False)),
        )
        handler._send_json(200 if res.get("ok") else 400, res)
        return

    if path == "/hud/gesture":
        seq = push_gesture(payload)
        handler._send_json(200, {"ok": True, "seq": seq})
        return

    handler._send_json(404, {"ok": False, "error": f"Unknown HUD route: {path}"})
