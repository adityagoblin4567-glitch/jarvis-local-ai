import atexit
import os
import re
import threading
import time

from jarvis_config import ENV_PATH, load_env
from jarvis_utils import get_logger

_log = get_logger("JarvisGraph")
_DRIVER = None
_DRIVER_LOCK = threading.Lock()
_UNAVAILABLE_UNTIL = 0.0

STOP_WORDS = {
    "the", "is", "are", "was", "were", "a", "an", "to", "of", "in", "on", "for",
    "and", "or", "my", "i", "me", "that", "this", "what", "when", "where", "who",
    "about", "do", "does", "did", "you", "remember", "recall", "tell", "need",
    "bring", "carry", "show", "graph", "links", "link", "memory", "memories",
    "note", "notes", "with", "from", "have", "has", "class",
}


def _load_env() -> dict[str, str]:
    merged = load_env()
    return {
        "NEO4J_URI": merged.get("NEO4J_URI", "bolt://127.0.0.1:7687"),
        "NEO4J_USER": merged.get("NEO4J_USER", "neo4j"),
        "NEO4J_PASSWORD": merged.get("NEO4J_PASSWORD", ""),
    }


def _close_driver() -> None:
    global _DRIVER
    with _DRIVER_LOCK:
        if _DRIVER is not None:
            try:
                _DRIVER.close()
            except Exception:
                pass
            _DRIVER = None


atexit.register(_close_driver)


def _get_driver():
    global _DRIVER, _UNAVAILABLE_UNTIL
    if _DRIVER is not None:
        return _DRIVER
    with _DRIVER_LOCK:
        if _DRIVER is not None:
            return _DRIVER
        if time.time() < _UNAVAILABLE_UNTIL:
            return None
        try:
            from neo4j import GraphDatabase
        except ImportError:
            _log.warning("Python package 'neo4j' is not installed.")
            _UNAVAILABLE_UNTIL = time.time() + 300
            return None

        cfg = _load_env()
        if not cfg["NEO4J_PASSWORD"]:
            _log.info("NEO4J_PASSWORD not found in %s; graph memory disabled.", ENV_PATH)
            _UNAVAILABLE_UNTIL = time.time() + 60
            return None

        try:
            driver = GraphDatabase.driver(
                cfg["NEO4J_URI"],
                auth=(cfg["NEO4J_USER"], cfg["NEO4J_PASSWORD"]),
                connection_timeout=3.0,
            )
            driver.verify_connectivity()
            with driver.session() as session:
                session.run(
                    "CREATE CONSTRAINT entity_name_lower IF NOT EXISTS "
                    "FOR (e:Entity) REQUIRE e.name_lower IS UNIQUE"
                )
            _DRIVER = driver
            return _DRIVER
        except Exception as e:
            _log.info("Neo4j offline (%s); continuing with vector memory only.", e)
            _UNAVAILABLE_UNTIL = time.time() + 45
            return None


def is_graph_available() -> bool:
    return _get_driver() is not None


def _sanitize_rel(rel: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (rel or "").strip().upper()).strip("_")
    if not cleaned or cleaned[0].isdigit():
        return "RELATED_TO"
    return cleaned[:40]


def _sanitize_kind(kind: str) -> str:
    allowed = {"person", "course", "project", "event", "tool", "place", "date", "item", "concept"}
    k = (kind or "concept").strip().lower()
    return k if k in allowed else "concept"


def _extract_keywords(texts: list[str]) -> list[str]:
    seen = []
    for t in texts:
        for w in re.findall(r"[a-z0-9]+", (t or "").lower()):
            if len(w) >= 3 and w not in STOP_WORDS and w not in seen:
                seen.append(w)
    return seen[:20]


def upsert_triples(triples: list[dict], memory_id: int | None = None) -> int:
    driver = _get_driver()
    if driver is None or not triples:
        return 0

    now = time.time()
    mem_id = int(memory_id) if memory_id is not None else -1
    saved = 0

    with driver.session() as session:
        for item in triples:
            if not isinstance(item, dict):
                continue
            src = (item.get("subject") or "").strip()
            dst = (item.get("object") or "").strip()
            if not src or not dst or src.lower() == dst.lower():
                continue

            rel_type = _sanitize_rel(item.get("relation") or "RELATED_TO")
            src_kind = _sanitize_kind(item.get("subject_type") or "concept")
            dst_kind = _sanitize_kind(item.get("object_type") or "concept")

            cypher = f"""
            MERGE (s:Entity {{name_lower: $src_low}})
            ON CREATE SET s.name = $src, s.kind = $src_kind, s.created_at = $now
            ON MATCH SET s.kind = CASE WHEN s.kind = 'concept' AND $src_kind <> 'concept' THEN $src_kind ELSE s.kind END
            MERGE (o:Entity {{name_lower: $dst_low}})
            ON CREATE SET o.name = $dst, o.kind = $dst_kind, o.created_at = $now
            ON MATCH SET o.kind = CASE WHEN o.kind = 'concept' AND $dst_kind <> 'concept' THEN $dst_kind ELSE o.kind END
            MERGE (s)-[r:{rel_type}]->(o)
            ON CREATE SET r.memory_ids = CASE WHEN $mem_id >= 0 THEN [$mem_id] ELSE [] END, r.updated_at = $now
            ON MATCH SET r.memory_ids = CASE
                WHEN $mem_id >= 0 AND NOT $mem_id IN coalesce(r.memory_ids, [])
                THEN coalesce(r.memory_ids, []) + $mem_id
                ELSE coalesce(r.memory_ids, [])
            END, r.updated_at = $now
            """
            session.run(
                cypher,
                src=src,
                src_low=src.lower(),
                src_kind=src_kind,
                dst=dst,
                dst_low=dst.lower(),
                dst_kind=dst_kind,
                mem_id=mem_id,
                now=now,
            )
            saved += 1
    return saved


def query_graph(query: str, extra_texts: list[str] | None = None, limit: int = 15) -> list[dict]:
    driver = _get_driver()
    if driver is None:
        return []

    keywords = _extract_keywords([query] + (extra_texts or []))
    if not keywords:
        return []

    cypher = """
    MATCH p = (a:Entity)-[*1..2]-(b:Entity)
    WHERE any(k IN $keywords WHERE a.name_lower CONTAINS k)
    UNWIND relationships(p) AS rel
    WITH DISTINCT startNode(rel) AS s, type(rel) AS rel_type, endNode(rel) AS e
    RETURN s.name AS src, s.kind AS src_kind, rel_type AS rel, e.name AS dst, e.kind AS dst_kind
    LIMIT $limit
    """
    with driver.session() as session:
        rows = session.run(cypher, keywords=keywords, limit=limit)
        return [
            {
                "subject": r["src"],
                "subject_type": r["src_kind"],
                "relation": r["rel"],
                "object": r["dst"],
                "object_type": r["dst_kind"],
            }
            for r in rows
        ]


def list_graph_links(topic: str = "", limit: int = 25) -> list[dict]:
    driver = _get_driver()
    if driver is None:
        return []

    if topic.strip():
        return query_graph(topic, limit=limit)

    cypher = """
    MATCH (s:Entity)-[r]->(e:Entity)
    RETURN s.name AS src, s.kind AS src_kind, type(r) AS rel, e.name AS dst, e.kind AS dst_kind
    ORDER BY r.updated_at DESC
    LIMIT $limit
    """
    with driver.session() as session:
        rows = session.run(cypher, limit=limit)
        return [
            {
                "subject": r["src"],
                "subject_type": r["src_kind"],
                "relation": r["rel"],
                "object": r["dst"],
                "object_type": r["dst_kind"],
            }
            for r in rows
        ]


def delete_memory_links(memory_id: int) -> int:
    """Remove memory_id from edges, delete empty edges, and prune only affected orphaned nodes."""
    driver = _get_driver()
    if driver is None:
        return 0

    with driver.session() as session:
        res = session.run(
            """
            MATCH (a:Entity)-[r]->(b:Entity)
            WHERE $mem_id IN coalesce(r.memory_ids, [])
            SET r.memory_ids = [x IN r.memory_ids WHERE x <> $mem_id]
            WITH a, b, r
            WHERE size(r.memory_ids) = 0
            DELETE r
            WITH collect(DISTINCT a) + collect(DISTINCT b) AS touched, count(r) AS deleted_count
            UNWIND touched AS n
            WITH n, deleted_count
            WHERE n IS NOT NULL AND NOT EXISTS { (n)--() }
            DELETE n
            RETURN max(deleted_count) AS deleted_count
            """,
            mem_id=int(memory_id),
        ).single()
        return int(res["deleted_count"]) if res and res["deleted_count"] is not None else 0


def format_graph_links(links: list[dict]) -> str:
    if not links:
        return ""
    lines = ["Knowledge Graph Links:"]
    for lk in links:
        lines.append(
            f"  ({lk['subject']} [{lk['subject_type']}]) --[{lk['relation']}]--> ({lk['object']} [{lk['object_type']}])"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    print("Running Neo4j graph self-test...")
    if not is_graph_available():
        print(f"Neo4j is not reachable. Start Neo4j and check {ENV_PATH}.")
        raise SystemExit(1)

    sample_triples = [
        {"subject": "Prof. Verma", "subject_type": "person", "relation": "TEACHES", "object": "Microprocessor Lab", "object_type": "course"},
        {"subject": "Microprocessor Lab", "subject_type": "course", "relation": "REQUIRES", "object": "8086 Kit", "object_type": "item"},
        {"subject": "Microprocessor Lab", "subject_type": "course", "relation": "VIVA_ON", "object": "16 December 2026", "object_type": "date"},
    ]
    n = upsert_triples(sample_triples, memory_id=999999)
    print(f"Upserted {n} links.")
    found = query_graph("What do I need for Verma?")
    print("\n2-hop traversal for 'What do I need for Verma?':")
    print(format_graph_links(found))
    deleted = delete_memory_links(999999)
    print(f"\nCleaned up {deleted} test links.")
