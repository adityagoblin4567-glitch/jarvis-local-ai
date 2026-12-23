import array
import contextlib
import json
import math
import os
import re
import sqlite3
import textwrap
import threading
import time
from datetime import datetime

import requests

from jarvis_utils import extract_json_object, get_logger

MEMORY_DB = os.path.join(os.path.dirname(__file__), "semantic_memory.db")
EMBED_MODEL_NAME = "BAAI/bge-small-en-v1.5"
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_log = get_logger("JarvisMemory")
_EMBED_LOCK = threading.Lock()
_PASSIVE_LOCK = threading.Lock()
_TOKENIZER = None
_MODEL = None
_FASTEMBED = None
_EMBED_BACKEND = None
_INIT_DONE_PATHS: set[str] = set()
_INIT_LOCK = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(MEMORY_DB, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextlib.contextmanager
def _open_db():
    conn = _connect()
    try:
        with _INIT_LOCK:
            if MEMORY_DB not in _INIT_DONE_PATHS:
                _init_db(conn)
                _INIT_DONE_PATHS.add(MEMORY_DB)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _load_embedder():
    global _TOKENIZER, _MODEL, _FASTEMBED, _EMBED_BACKEND
    if _EMBED_BACKEND is not None:
        return
    with _EMBED_LOCK:
        if _EMBED_BACKEND is not None:
            return
        # Prefer lightweight fastembed (ONNX) so we share one stack with memory_store.py
        try:
            from fastembed import TextEmbedding
            _log.info("Loading %s via fastembed (CPU ONNX)...", EMBED_MODEL_NAME)
            _FASTEMBED = TextEmbedding(model_name=EMBED_MODEL_NAME)
            _EMBED_BACKEND = "fastembed"
            return
        except Exception as e:
            _log.debug("fastembed unavailable (%s); trying transformers.", e)

        try:
            import torch
            from transformers import AutoModel, AutoTokenizer

            _log.info("Loading %s via transformers (CPU)...", EMBED_MODEL_NAME)
            _TOKENIZER = AutoTokenizer.from_pretrained(EMBED_MODEL_NAME)
            _MODEL = AutoModel.from_pretrained(EMBED_MODEL_NAME)
            _MODEL.to("cpu")
            _MODEL.eval()
            _EMBED_BACKEND = "bge"
        except Exception as e:
            _log.info("Embedding model unavailable (%s); using lexical fallback.", e)
            _EMBED_BACKEND = "lexical"


def _embed_text(text: str, is_query: bool = False) -> tuple[list[float] | None, str]:
    _load_embedder()
    inp = (BGE_QUERY_PREFIX + text.strip()) if is_query else text.strip()

    if _EMBED_BACKEND == "fastembed":
        vec = list(_FASTEMBED.embed([inp]))[0]
        norm = math.sqrt(sum(float(x) * float(x) for x in vec))
        out = [float(x) / norm for x in vec] if norm > 0 else [float(x) for x in vec]
        return out, EMBED_MODEL_NAME

    if _EMBED_BACKEND != "bge":
        return None, "lexical"

    import torch
    import torch.nn.functional as F

    encoded = _TOKENIZER(
        inp,
        padding=True,
        truncation=True,
        max_length=512,
        return_tensors="pt",
    )
    with torch.no_grad():
        outputs = _MODEL(**encoded)
        cls_emb = outputs.last_hidden_state[:, 0]
        norm_emb = F.normalize(cls_emb, p=2, dim=-1)[0]
    return norm_emb.cpu().tolist(), EMBED_MODEL_NAME


def _pack_vec(vec: list[float] | None) -> bytes | None:
    if vec is None:
        return None
    return array.array("f", vec).tobytes()


def _unpack_vec(blob: bytes | None) -> list[float] | None:
    if not blob:
        return None
    arr = array.array("f")
    arr.frombytes(blob)
    return arr.tolist()


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _tokenize_words(text: str) -> set[str]:
    stop = {
        "the", "is", "are", "was", "were", "a", "an", "to", "of", "in", "on", "for",
        "and", "or", "my", "i", "me", "that", "this", "what", "when", "where", "about",
        "do", "you", "remember", "recall", "tell", "note", "notes", "memory", "memories",
    }
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= 2 and w not in stop}


def _lexical_score(q_tokens: set[str], text: str) -> float:
    if not q_tokens:
        return 0.0
    t_tokens = _tokenize_words(text)
    if not t_tokens:
        return 0.0
    overlap = len(q_tokens & t_tokens)
    if overlap == 0:
        return 0.0
    return overlap / math.sqrt(len(q_tokens) * len(t_tokens))


def _init_db(conn: sqlite3.Connection):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'note',
            tags TEXT NOT NULL DEFAULT '',
            embedding BLOB,
            model_name TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_category ON memories(category)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )


def add_memory(content: str, category: str = "note", tags: str = "") -> dict:
    clean = (content or "").strip()
    cat = (category or "note").strip().lower() or "note"
    tag_str = (tags or "").strip().lower()
    if not clean:
        return {"status": "error", "message": "Empty memory content."}

    embed_input = f"{clean} [{cat}] {tag_str}".strip()
    vec, model_name = _embed_text(embed_input, is_query=False)
    blob = _pack_vec(vec)
    now = time.time()

    with _open_db() as conn:
        if vec is not None:
            rows = conn.execute(
                "SELECT id, content, embedding FROM memories WHERE model_name = ?",
                (model_name,),
            ).fetchall()
            best_id = None
            best_sim = 0.0
            for rid, _, rblob in rows:
                rvec = _unpack_vec(rblob)
                if rvec and len(rvec) == len(vec):
                    sim = _dot(vec, rvec)
                    if sim > best_sim:
                        best_sim = sim
                        best_id = rid
            if best_id is not None and best_sim >= 0.92:
                conn.execute(
                    """
                    UPDATE memories
                    SET content = ?, category = ?, tags = ?, embedding = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean, cat, tag_str, blob, now, best_id),
                )
                return {
                    "status": "updated",
                    "id": best_id,
                    "content": clean,
                    "category": cat,
                    "tags": tag_str,
                }

        cur = conn.execute(
            """
            INSERT INTO memories (content, category, tags, embedding, model_name, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (clean, cat, tag_str, blob, model_name, now, now),
        )
        return {
            "status": "saved",
            "id": cur.lastrowid,
            "content": clean,
            "category": cat,
            "tags": tag_str,
        }


def search_memories(
    query: str,
    top_k: int = 5,
    min_score: float = 0.48,
    category: str = "",
) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []

    q_vec, model_name = _embed_text(q, is_query=True)
    q_tokens = _tokenize_words(q)
    cat_filter = (category or "").strip().lower()

    with _open_db() as conn:
        if cat_filter:
            rows = conn.execute(
                "SELECT id, content, category, tags, embedding, model_name, updated_at FROM memories WHERE category = ?",
                (cat_filter,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, content, category, tags, embedding, model_name, updated_at FROM memories"
            ).fetchall()

    scored: list[dict] = []
    for rid, content, cat, tags, rblob, rmodel, updated_at in rows:
        lex = _lexical_score(q_tokens, f"{content} {tags} {cat}")
        if q_vec is not None and rmodel == model_name and rblob:
            rvec = _unpack_vec(rblob)
            sem = _dot(q_vec, rvec) if (rvec and len(rvec) == len(q_vec)) else 0.0
            score = sem + (0.08 * lex)
        else:
            score = lex

        if score >= min_score:
            scored.append(
                {
                    "id": rid,
                    "content": content,
                    "category": cat,
                    "tags": tags,
                    "score": min(1.0, score),
                    "date_str": datetime.fromtimestamp(updated_at).strftime("%d %b %Y"),
                }
            )

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def list_memories(limit: int = 25, category: str = "") -> list[dict]:
    cat_filter = (category or "").strip().lower()
    with _open_db() as conn:
        if cat_filter:
            rows = conn.execute(
                "SELECT id, content, category, tags, updated_at FROM memories WHERE category = ? ORDER BY updated_at DESC LIMIT ?",
                (cat_filter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, content, category, tags, updated_at FROM memories ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

    return [
        {
            "id": rid,
            "content": content,
            "category": cat,
            "tags": tags,
            "score": 1.0,
            "date_str": datetime.fromtimestamp(updated_at).strftime("%d %b %Y"),
        }
        for rid, content, cat, tags, updated_at in rows
    ]


def delete_memory(mem_id: int) -> dict | None:
    with _open_db() as conn:
        row = conn.execute(
            "SELECT id, content, category FROM memories WHERE id = ?",
            (mem_id,),
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        return {"id": row[0], "content": row[1], "category": row[2]}


def format_memories_table(rows: list[dict], show_score: bool = False) -> str:
    w_num, w_cat, w_text, w_date = 2, 10, 48, 11
    if show_score:
        w_sc = 5
        sep = f"+-{'-' * w_num}-+-{'-' * w_cat}-+-{'-' * w_text}-+-{'-' * w_date}-+-{'-' * w_sc}-+"
        header = (
            f"| {'#':<{w_num}} | {'Category':<{w_cat}} | {'Memory':<{w_text}} | "
            f"{'Saved':<{w_date}} | {'Match':<{w_sc}} |"
        )
    else:
        sep = f"+-{'-' * w_num}-+-{'-' * w_cat}-+-{'-' * w_text}-+-{'-' * w_date}-+"
        header = (
            f"| {'#':<{w_num}} | {'Category':<{w_cat}} | {'Memory':<{w_text}} | "
            f"{'Saved':<{w_date}} |"
        )

    out = [sep, header, sep]
    for idx, m in enumerate(rows, 1):
        lines = textwrap.wrap(m["content"], width=w_text) or [m["content"][:w_text]]
        for r, line in enumerate(lines):
            c_num = str(idx) if r == 0 else ""
            c_cat = m["category"][:w_cat] if r == 0 else ""
            c_date = m["date_str"] if r == 0 else ""
            if show_score:
                c_sc = f"{int(round(m['score'] * 100)):>3}%" if r == 0 else ""
                out.append(
                    f"| {c_num:<{w_num}} | {c_cat:<{w_cat}} | {line:<{w_text}} | "
                    f"{c_date:<{w_date}} | {c_sc:<{w_sc}} |"
                )
            else:
                out.append(
                    f"| {c_num:<{w_num}} | {c_cat:<{w_cat}} | {line:<{w_text}} | "
                    f"{c_date:<{w_date}} |"
                )
    out.append(sep)
    return "\n".join(out)


def save_chat_turn(user_text: str, assistant_text: str, keep_last: int = 40) -> None:
    u = (user_text or "").strip()
    a = (assistant_text or "").strip()
    if not u and not a:
        return
    if len(a) > 1500:
        a = a[:1500] + "\n...[truncated]..."
    now = time.time()
    try:
        with _open_db() as conn:
            if u:
                conn.execute(
                    "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
                    ("user", u, now),
                )
            if a:
                conn.execute(
                    "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
                    ("assistant", a, now + 0.001),
                )
            conn.execute(
                "DELETE FROM chat_history WHERE id NOT IN (SELECT id FROM chat_history ORDER BY id DESC LIMIT ?)",
                (max(10, int(keep_last)),),
            )
    except sqlite3.Error as e:
        _log.warning("Failed to persist chat turn: %s", e)


def load_recent_chat_history(limit: int = 10) -> list[dict]:
    try:
        with _open_db() as conn:
            rows = conn.execute(
                "SELECT role, content FROM chat_history ORDER BY id DESC LIMIT ?",
                (max(2, int(limit)),),
            ).fetchall()
        rows.reverse()
        return [{"role": r, "content": c} for r, c in rows]
    except sqlite3.Error as e:
        _log.warning("Failed to load chat history: %s", e)
        return []


def clear_chat_history() -> int:
    try:
        with _open_db() as conn:
            cur = conn.execute("DELETE FROM chat_history")
            return cur.rowcount or 0
    except sqlite3.Error as e:
        _log.warning("Failed to clear chat history: %s", e)
        return 0


def build_recalled_context(query: str, top_k: int = 4) -> str:
    """Retrieve relevant long-term SQLite memories and Neo4j graph facts for a prompt."""
    q = (query or "").strip()
    if len(q) < 4:
        return ""

    blocks: list[str] = []
    try:
        hits = search_memories(q, top_k=top_k, min_score=0.46)
        if hits:
            mem_lines = [f"- [{h['category']}] {h['content']} (saved {h['date_str']})" for h in hits]
            blocks.append("Relevant Long-Term Memories:\n" + "\n".join(mem_lines))
    except Exception as e:
        _log.debug("Recall search skipped: %s", e)

    try:
        from jarvis_graph import query_graph

        links = query_graph(q, limit=6)
        if links:
            g_lines = [f"- {lk['subject']} --[{lk['relation']}]--> {lk['object']}" for lk in links]
            blocks.append("Relevant Knowledge Graph Facts:\n" + "\n".join(g_lines))
    except Exception as e:
        _log.debug("Graph recall skipped: %s", e)

    return "\n\n".join(blocks)


_AUTO_FACT_CUE_RE = re.compile(
    r"\b(my\s+(?:name|exam|test|viva|lab|project|course|subject|branch|college|university|roll|birthday|goal|deadline|schedule|preference)|"
    r"i\s+(?:am|study|studying|work|working|prefer|like|dislike|live|need\s+to|have\s+(?:an?\s+)?(?:exam|test|viva|meeting|deadline))|"
    r"i'm\s+(?:a|an|in|studying|working|preparing))\b",
    re.IGNORECASE,
)

_AUTO_FACT_SKIP_RE = re.compile(
    r"^(?:open|close|send|whatsapp|gmail|check|read|list|show|search|look|explain|summarize|remember|forget|delete|cancel|yes|no|stage)\b",
    re.IGNORECASE,
)


def maybe_extract_passive_memory(user_text: str, assistant_text: str, llm_base_url: str) -> None:
    """Non-blocking background extraction of durable personal facts (at most one active worker)."""
    u = (user_text or "").strip()
    if len(u) < 16 or len(u) > 500:
        return
    if _AUTO_FACT_SKIP_RE.search(u) or not _AUTO_FACT_CUE_RE.search(u):
        return
    if not _PASSIVE_LOCK.acquire(blocking=False):
        return

    def _worker():
        try:
            prompt = (
                "Extract up to 2 durable personal facts, preferences, or upcoming academic/work dates stated by the user.\n"
                "Ignore temporary chit-chat, greetings, or generic questions. If there are NO durable personal facts, return {\"facts\": []}.\n"
                'Return ONLY valid JSON: {"facts": [{"content": "...", "category": "academic|personal|project|preference", "tags": "tag1, tag2"}]}\n'
                f"User message: {u}"
            )
            body = {
                "model": "local",
                "messages": [
                    {"role": "system", "content": "You extract concise personal facts into strict JSON."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 180,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            r = requests.post(f"{llm_base_url.rstrip('/')}/chat/completions", json=body, timeout=45)
            if r.status_code != 200:
                return
            choices = r.json().get("choices") or []
            if not choices:
                return
            raw = ((choices[0].get("message") or {}).get("content") or "").strip()
            data = extract_json_object(raw)
            if not data:
                return
            facts = data.get("facts") or []
            for item in facts[:2]:
                if not isinstance(item, dict):
                    continue
                fact_txt = (item.get("content") or "").strip()
                if len(fact_txt) < 8:
                    continue
                cat = (item.get("category") or "personal").strip().lower()
                tags = (item.get("tags") or "auto").strip().lower()
                res = add_memory(fact_txt, category=cat, tags=tags)
                _log.info("Auto-saved (%s): %s", res.get("status"), fact_txt)
        except Exception as exc:
            _log.debug("Passive memory extraction skipped: %s", exc)
        finally:
            _PASSIVE_LOCK.release()

    threading.Thread(target=_worker, daemon=True, name="JarvisPassiveMemory").start()


if __name__ == "__main__":
    print("Running semantic memory self-test...")
    saved = add_memory(
        "Signals and Systems final exam is on 18 December 2026 in Hall B",
        category="academic",
        tags="exam, signals, university",
    )
    print("Saved:", saved)
    hits = search_memories("when is my electronics signal test?", top_k=3)
    print("\nSemantic query: 'when is my electronics signal test?'")
    print(format_memories_table(hits, show_score=True))
    if saved.get("id"):
        delete_memory(saved["id"])
        print("Cleaned up test entry.")
