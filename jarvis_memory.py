import array
import math
import os
import re
import sqlite3
import textwrap
import time
from datetime import datetime

MEMORY_DB = os.path.join(os.path.dirname(__file__), "semantic_memory.db")
EMBED_MODEL_NAME = "BAAI/bge-small-en-v1.5"
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_TOKENIZER = None
_MODEL = None
_EMBED_BACKEND = None


def _load_embedder():
    global _TOKENIZER, _MODEL, _EMBED_BACKEND
    if _EMBED_BACKEND is not None:
        return
    try:
        import torch
        from transformers import AutoModel, AutoTokenizer

        print(f"[Memory] Loading {EMBED_MODEL_NAME} on CPU...")
        _TOKENIZER = AutoTokenizer.from_pretrained(EMBED_MODEL_NAME)
        _MODEL = AutoModel.from_pretrained(EMBED_MODEL_NAME)
        _MODEL.to("cpu")
        _MODEL.eval()
        _EMBED_BACKEND = "bge"
    except Exception as e:
        print(f"[Memory] Embedding model unavailable ({e}); using lexical fallback.")
        _EMBED_BACKEND = "lexical"


def _embed_text(text: str, is_query: bool = False) -> tuple[list[float] | None, str]:
    _load_embedder()
    if _EMBED_BACKEND != "bge":
        return None, "lexical"

    import torch
    import torch.nn.functional as F

    inp = (BGE_QUERY_PREFIX + text.strip()) if is_query else text.strip()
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

    with sqlite3.connect(MEMORY_DB) as conn:
        _init_db(conn)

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
                conn.commit()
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
        conn.commit()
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

    with sqlite3.connect(MEMORY_DB) as conn:
        _init_db(conn)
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
    with sqlite3.connect(MEMORY_DB) as conn:
        _init_db(conn)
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
    with sqlite3.connect(MEMORY_DB) as conn:
        _init_db(conn)
        row = conn.execute(
            "SELECT id, content, category FROM memories WHERE id = ?",
            (mem_id,),
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        conn.commit()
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
