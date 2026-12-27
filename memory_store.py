import contextlib
import difflib
import math
import os
import re
import sqlite3
import threading
import time
try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]
from contacts_store import load_contacts

DB_PATH = os.path.join(os.path.dirname(__file__), "jarvis_memory.db")
EMBED_MODEL = "BAAI/bge-small-en-v1.5"

_embedder = None
_EMBED_LOCK = threading.Lock()
_FASTEMBED_UNAVAILABLE = False


def has_embedder() -> bool:
    """Return True if fastembed is importable in the current Python environment."""
    if _FASTEMBED_UNAVAILABLE:
        return False
    try:
        import fastembed  # noqa: F401
        return True
    except ImportError:
        return False


def get_embedder():
    global _embedder, _FASTEMBED_UNAVAILABLE
    if _embedder is not None:
        return _embedder
    if _FASTEMBED_UNAVAILABLE:
        return None
    with _EMBED_LOCK:
        if _embedder is None:
            try:
                from fastembed import TextEmbedding
            except ImportError:
                _FASTEMBED_UNAVAILABLE = True
                return None
            print("[Memory] Loading CPU embedding model (bge-small-en-v1.5)...")
            try:
                _embedder = TextEmbedding(model_name=EMBED_MODEL)
            except Exception as exc:  # offline first run, corrupt cache, etc.
                print(f"[Memory] Embedding model unavailable, using name matching only: {exc}")
                _FASTEMBED_UNAVAILABLE = True
                return None
    return _embedder


def embed_texts(texts: list[str]) -> list:
    if not texts or np is None:
        return []
    emb = get_embedder()
    if emb is None:
        return []
    vecs = list(emb.embed(texts))
    out = []
    for v in vecs:
        arr = np.asarray(v, dtype=np.float32)
        norm = np.linalg.norm(arr)
        out.append(arr / norm if norm > 0 else arr)
    return out


@contextlib.contextmanager
def _conn():
    con = sqlite3.connect(DB_PATH, timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", (s or "").lower())).strip()


def init_db():
    with _conn() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                nickname TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                email TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                use_count INTEGER DEFAULT 0,
                last_used REAL DEFAULT 0,
                profile_text TEXT DEFAULT '',
                embedding BLOB
            );
            CREATE TABLE IF NOT EXISTS relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id INTEGER NOT NULL,
                relation TEXT NOT NULL,
                detail TEXT DEFAULT '',
                UNIQUE(entity_id, relation, detail)
            );
            CREATE TABLE IF NOT EXISTS aliases (
                alias TEXT PRIMARY KEY,
                entity_id INTEGER NOT NULL,
                source TEXT DEFAULT 'learned'
            );
            """
        )


def _build_profile(name: str, nickname: str, notes: str, rels: list[str], aliases: list[str]) -> str:
    parts = [f"Name: {name}"]
    if nickname:
        parts.append(f"Nickname: {nickname}")
    if aliases:
        parts.append("Also known as: " + ", ".join(aliases))
    if rels:
        parts.append("Relationships: " + ", ".join(rels))
    if notes:
        parts.append(f"Notes: {notes}")
    return ". ".join(parts)


def _refresh_entity_embedding(con: sqlite3.Connection, entity_id: int):
    row = con.execute("SELECT name, nickname, notes FROM entities WHERE id=?", (entity_id,)).fetchone()
    if not row:
        return
    rels = [
        f"{r['relation']} {r['detail']}".strip()
        for r in con.execute("SELECT relation, detail FROM relations WHERE entity_id=?", (entity_id,))
    ]
    aliases = [
        r["alias"]
        for r in con.execute("SELECT alias FROM aliases WHERE entity_id=?", (entity_id,))
    ]
    profile = _build_profile(row["name"], row["nickname"], row["notes"], rels, aliases)
    vecs = embed_texts([profile])
    if vecs:
        con.execute(
            "UPDATE entities SET profile_text=?, embedding=? WHERE id=?",
            (profile, vecs[0].tobytes(), entity_id),
        )
    else:
        con.execute(
            "UPDATE entities SET profile_text=? WHERE id=?",
            (profile, entity_id),
        )


def sync_contacts() -> int:
    init_db()
    csv_contacts = load_contacts(force=True)
    with _conn() as con:
        existing = {
            (r["name"].lower(), r["phone"]): (r["id"], r["nickname"], r["email"])
            for r in con.execute("SELECT id, name, phone, nickname, email FROM entities")
        }
        to_embed_ids = []
        for c in csv_contacts:
            key = (c["name"].lower(), c["phone"])
            if key not in existing:
                cur = con.execute(
                    "INSERT INTO entities (name, nickname, phone, email) VALUES (?, ?, ?, ?)",
                    (c["name"], c["nickname"], c["phone"], c["email"]),
                )
                eid = cur.lastrowid
                if c["nickname"]:
                    con.execute(
                        "INSERT OR IGNORE INTO aliases (alias, entity_id, source) VALUES (?, ?, 'csv')",
                        (c["nickname"].lower(), eid),
                    )
                to_embed_ids.append(eid)
            else:
                eid, old_nick, old_email = existing[key]
                if (c["nickname"] and c["nickname"] != old_nick) or (c["email"] and c["email"] != old_email):
                    con.execute(
                        "UPDATE entities SET nickname=?, email=? WHERE id=?",
                        (c["nickname"] or old_nick, c["email"] or old_email, eid),
                    )
                    if c["nickname"]:
                        con.execute(
                            "INSERT OR IGNORE INTO aliases (alias, entity_id, source) VALUES (?, ?, 'csv')",
                            (c["nickname"].lower(), eid),
                        )
                    to_embed_ids.append(eid)

        missing = [r["id"] for r in con.execute("SELECT id FROM entities WHERE embedding IS NULL")]
        need_ids = list(dict.fromkeys(to_embed_ids + missing))

        if need_ids:
            profiles = []
            for eid in need_ids:
                row = con.execute("SELECT name, nickname, notes FROM entities WHERE id=?", (eid,)).fetchone()
                rels = [
                    f"{r['relation']} {r['detail']}".strip()
                    for r in con.execute("SELECT relation, detail FROM relations WHERE entity_id=?", (eid,))
                ]
                aliases = [
                    r["alias"]
                    for r in con.execute("SELECT alias FROM aliases WHERE entity_id=?", (eid,))
                ]
                profiles.append(_build_profile(row["name"], row["nickname"], row["notes"], rels, aliases))

            vecs = embed_texts(profiles)
            if vecs and len(vecs) == len(need_ids):
                for eid, prof, vec in zip(need_ids, profiles, vecs):
                    con.execute(
                        "UPDATE entities SET profile_text=?, embedding=? WHERE id=?",
                        (prof, vec.tobytes(), eid),
                    )
            else:
                for eid, prof in zip(need_ids, profiles):
                    con.execute(
                        "UPDATE entities SET profile_text=? WHERE id=?",
                        (prof, eid),
                    )

        total = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    return total


def learn_alias(alias: str, entity_id: int):
    alias_clean = (alias or "").strip().lower()
    if not alias_clean:
        return
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO aliases (alias, entity_id, source) VALUES (?, ?, 'learned')",
            (alias_clean, entity_id),
        )
        _refresh_entity_embedding(con, entity_id)


def add_relation(entity_id: int, relation: str, detail: str = ""):
    rel_clean = (relation or "").strip().lower()
    if not rel_clean:
        return
    with _conn() as con:
        con.execute(
            "INSERT OR IGNORE INTO relations (entity_id, relation, detail) VALUES (?, ?, ?)",
            (entity_id, rel_clean, (detail or "").strip()),
        )
        _refresh_entity_embedding(con, entity_id)


def add_note(entity_id: int, note: str):
    note_clean = (note or "").strip()
    if not note_clean:
        return
    with _conn() as con:
        row = con.execute("SELECT notes FROM entities WHERE id=?", (entity_id,)).fetchone()
        existing = (row["notes"] or "").strip() if row else ""
        updated = f"{existing}; {note_clean}".strip("; ") if existing else note_clean
        con.execute("UPDATE entities SET notes=? WHERE id=?", (updated, entity_id))
        _refresh_entity_embedding(con, entity_id)


def record_usage(entity_id: int):
    with _conn() as con:
        con.execute(
            "UPDATE entities SET use_count = use_count + 1, last_used = ? WHERE id = ?",
            (time.time(), entity_id),
        )


def find_or_create_by_phone(phone: str, fallback_name: str = "") -> dict:
    init_db()
    with _conn() as con:
        row = con.execute("SELECT * FROM entities WHERE phone = ?", (phone,)).fetchone()
        if row:
            return dict(row)
        name = (fallback_name or "").strip() or phone
        cur = con.execute("INSERT INTO entities (name, phone) VALUES (?, ?)", (name, phone))
        eid = cur.lastrowid
        _refresh_entity_embedding(con, eid)
        return dict(con.execute("SELECT * FROM entities WHERE id = ?", (eid,)).fetchone())


def resolve_contact(query: str, context: str = "", require_phone: bool = True, limit: int = 5) -> list[dict]:
    init_db()
    q_clean = (query or "").strip().lower()
    q_norm = _norm_text(query)
    if not q_norm:
        return []
    q_tokens = q_norm.split()

    with _conn() as con:
        row = con.execute(
            """
            SELECT e.* FROM aliases a
            JOIN entities e ON e.id = a.entity_id
            WHERE a.alias = ? OR a.alias = ?
            """,
            (q_clean, q_norm),
        ).fetchone()
        if row and (not require_phone or row["phone"]):
            d = dict(row)
            d["score"] = 1.0
            d["match_type"] = "alias"
            return [d]

        sql = "SELECT * FROM entities WHERE 1=1"
        if require_phone:
            sql += " AND phone != ''"
        rows = con.execute(sql).fetchall()
        if not rows:
            return []

        q_vecs = embed_texts([query])
        q_vec = q_vecs[0] if q_vecs else None

        scored = []
        for r in rows:
            sem = 0.0
            if np is not None and q_vec is not None and r["embedding"] is not None:
                e_vec = np.frombuffer(r["embedding"], dtype=np.float32)
                sem = float(np.dot(q_vec, e_vec)) if e_vec.shape == q_vec.shape else 0.0

            name_norm = _norm_text(r["name"])
            name_tokens = name_norm.split()

            lex = 0.0
            if name_norm == q_norm:
                lex = 0.80
            elif q_norm in name_norm or (name_norm and name_norm in q_norm):
                lex = 0.55
            else:
                token_hits = sum(
                    1 for qt in q_tokens
                    if any(qt == nt or (len(qt) >= 4 and (qt in nt or nt in qt)) for nt in name_tokens)
                )
                if token_hits > 0:
                    lex = 0.45 * (token_hits / max(len(q_tokens), 1))
                else:
                    ratio = difflib.SequenceMatcher(None, q_norm, name_norm).ratio()
                    if ratio >= 0.72:
                        lex = 0.30 * ratio

            usage_boost = min(0.10, 0.025 * math.log1p(r["use_count"]))
            total_score = sem + lex + usage_boost

            if lex == 0.0 and sem < 0.62:
                continue

            d = dict(r)
            d["score"] = round(total_score, 4)
            d["match_type"] = "lexical" if lex >= 0.45 else "hybrid"
            scored.append(d)

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:limit]


if __name__ == "__main__":
    n = sync_contacts()
    print(f"Synced {n} contacts into {DB_PATH}")
    q = input("Test semantic lookup: ").strip()
    for m in resolve_contact(q):
        print(f"  score={m['score']:.3f} [{m['match_type']}] | {m['name']} ({m['phone']}) | {m['profile_text']}")
