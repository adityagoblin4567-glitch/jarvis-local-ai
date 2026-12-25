import math
import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

try:
    import pymupdf as fitz
except ImportError:
    fitz = None
import requests
from PIL import Image


def _require_fitz():
    if fitz is None:
        raise RuntimeError("PDF rendering requires optional package 'pymupdf'. Install it with: pip install pymupdf")
    return fitz

from jarvis_pc import INDEX_DB, _human_size
from jarvis_vision import _pil_to_data_url, ask_vision_llm

LLAMA_CHAT_URL = "http://127.0.0.1:8080/v1/chat/completions"

# Session state for natural follow-up questions ("explain page 3", "open it", "read pdf 2")
ACTIVE_PDF: dict | None = None
LAST_PDF_CANDIDATES: list[dict] = []
ACTIVE_PDF_TTL_SEC = 1200  # 20 minutes

# In-memory page text cache: {(norm_path, mtime): [page1_text, page2_text, ...]}
_DOC_CACHE: dict[tuple[str, float], list[str]] = {}
_MAX_CACHE_DOCS = 6

_WIN_PDF_PATH_RE = re.compile(r"([a-zA-Z]:\\[^\n\"'<>|]+?\.pdf)(?=\s|$|[\"'])", re.IGNORECASE)

_STOPWORDS = {
    "a", "all", "an", "and", "are", "as", "at", "be", "about", "by", "can", "could", "describe",
    "do", "does", "downloaded", "downloads", "explain", "fetch", "file", "files", "find", "for",
    "from", "get", "give", "have", "how", "i", "in", "inside", "is", "it", "its", "latest", "last",
    "list", "me", "my", "of", "on", "open", "page", "pages", "pdf", "pdfs", "please", "pull",
    "read", "recent", "say", "says", "search", "show", "summarize", "summary", "tell", "that",
    "the", "this", "to", "up", "what", "whats", "which", "who", "with", "would", "you",
}

_PDF_EXCLUDE_RE = re.compile(
    r"\b(whatsapp|gmail|email|e-mail|mail|calendar|meeting|event)\b",
    re.IGNORECASE,
)


def _has_active_pdf() -> bool:
    global ACTIVE_PDF
    if not ACTIVE_PDF:
        return False
    if (time.time() - ACTIVE_PDF.get("ts", 0)) > ACTIVE_PDF_TTL_SEC:
        ACTIVE_PDF = None
        return False
    if not os.path.isfile(ACTIVE_PDF.get("path", "")):
        ACTIVE_PDF = None
        return False
    return True


def is_pdf_request(text: str) -> bool:
    raw = (text or "").strip()
    low = raw.lower()
    if not low or _PDF_EXCLUDE_RE.search(low):
        return False

    # Explicit PDF mention or .pdf path
    if re.search(r"\.pdf\b|\bpdfs?\b", low):
        return True

    # Explicit switch to a candidate from a recent PDF list ("pdf 2", "read #2")
    if LAST_PDF_CANDIDATES and re.match(r"^(?:read|open|explain|summarize|switch\s+to|use)?\s*(?:pdf|file)\s*#?\d{1,2}\b", low):
        return True

    # Follow-up queries when a PDF is currently active in session
    if _has_active_pdf():
        if re.search(
            r"\b(pages?\s+\d+|chapters?\s+\d+|sections?\s+\d+|questions?\s+\d+|q\s*\d+|"
            r"problems?\s+\d+|exercises?\s+\d+|"
            r"inside\s+it|in\s+it|from\s+it|summarize\s+it|explain\s+it|read\s+it|open\s+it|"
            r"this\s+file|that\s+file|this\s+doc|that\s+doc|close\s+pdf)\b",
            low,
        ):
            return True

    return False


def _ask_pdf_llm(system_prompt: str, user_prompt: str, max_tokens: int = 1100, temperature: float = 0.2) -> str:
    payload = {
        "model": "MiniCPM-o-4_5",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    t0 = time.perf_counter()
    try:
        r = requests.post(LLAMA_CHAT_URL, json=payload, timeout=180)
        if r.status_code != 200:
            return f"LLM server error (HTTP {r.status_code}): {r.text[:250]}"
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = (msg.get("content") or "").strip()
        reasoning = (msg.get("reasoning_content") or "").strip()
        if "<think>" in content and "</think>" in content:
            cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
            if cleaned:
                content = cleaned
        print(f"[PDF-LLM] {time.perf_counter()-t0:.2f}s | content_len={len(content)} reasoning_len={len(reasoning)}")
        return content or reasoning or "Model returned an empty response."
    except requests.Timeout:
        return "Timed out waiting for MiniCPM-o 4.5 on port 8080."
    except Exception as e:
        return f"Could not reach MiniCPM-o 4.5 on port 8080: {e}"


def answer_uploaded_context(user_text: str, doc_context: str) -> str:
    """Answer questions about PDF/document chunks injected by Open WebUI's '+' uploader."""
    ctx = (doc_context or "").strip()
    max_ctx_chars = 9000
    truncated_note = ""
    if len(ctx) > max_ctx_chars:
        ctx = ctx[:max_ctx_chars] + "\n...[truncated to fit context window]..."
        truncated_note = "\n_(Note: Document context was trimmed to fit the 4096-token window; ask about specific sections or pages for deeper detail.)_"

    sys_msg = (
        "You are Jarvis, an accurate technical assistant. Answer the user's question using ONLY the provided document context. "
        "Quote exact definitions, equations, numbers, or page/source markers when available. "
        "If the context does not contain the answer, say so clearly."
    )
    prompt = f"Document Context:\n{ctx}\n\nUser Question:\n{user_text}"
    reply = _ask_pdf_llm(sys_msg, prompt, max_tokens=1100, temperature=0.2)
    return reply + truncated_note


def _pdf_info(path: str, score: float = 0.85) -> dict | None:
    full = os.path.normpath(path)
    if not os.path.isfile(full):
        return None
    try:
        st = os.stat(full)
        if st.st_size <= 0:
            return None
        return {
            "name": os.path.basename(full),
            "path": full,
            "parent": os.path.dirname(full),
            "size_bytes": st.st_size,
            "size_str": _human_size(st.st_size),
            "mtime": st.st_mtime,
            "mod_str": datetime.fromtimestamp(st.st_mtime).strftime("%d %b %Y %I:%M %p"),
            "score": score,
        }
    except OSError:
        return None


def _score_pdf_name(name: str, raw_target: str, tokens: list[str]) -> float:
    name_low = name.lower()
    stem_low = os.path.splitext(name_low)[0]
    target_low = re.sub(r"\.pdf\b", "", (raw_target or "").strip().lower()).strip()

    # Exact filename / stem match always wins
    if target_low and (stem_low == target_low or name_low == target_low + ".pdf"):
        return 1.00

    # Compact alphanumeric match (ignores spaces/underscores/hyphens)
    t_compact = re.sub(r"[^a-z0-9]+", "", target_low)
    s_compact = re.sub(r"[^a-z0-9]+", "", stem_low)
    if t_compact and s_compact == t_compact:
        return 0.99

    if not tokens:
        return 0.80

    name_words = set(re.findall(r"[a-z0-9]+", stem_low))
    word_hits = 0
    sub_hits = 0
    for t in tokens:
        if t in name_words:
            word_hits += 1
        elif len(t) >= 3 and t in stem_low:
            sub_hits += 1

    if word_hits == 0 and sub_hits == 0:
        return 0.0

    # Short tokens (like "i", "1", "2") only count as whole-word matches
    score = 0.55 + 0.36 * (word_hits / len(tokens)) + 0.14 * (sub_hits / len(tokens))
    if word_hits == len(tokens):
        # Prefer tighter names when all query words match (e.g. "Assignment I" over "Assignment I Draft Old")
        tightness = len(tokens) / max(len(tokens), len(name_words))
        score = min(0.98, 0.90 + 0.08 * tightness)
    return score


def find_pdf_candidates(query: str, latest_only: bool = False, limit: int = 5, folder_filter: str = "") -> list[dict]:
    m_path = _WIN_PDF_PATH_RE.search(query or "")
    if m_path:
        info = _pdf_info(m_path.group(1).strip(), score=1.0)
        if info:
            return [info]

    cleaned = re.sub(r"\.pdf\b", "", (query or "").lower()).strip()
    raw_tokens = [t for t in re.split(r"[^a-z0-9]+", cleaned) if t]
    tokens = [t for t in raw_tokens if t not in _STOPWORDS and len(t) >= 2]
    if tokens:
        extra_short = [t for t in raw_tokens if t in {"i", "ii", "iii", "iv", "v", "1", "2", "3", "4", "5"} and t not in tokens]
        tokens.extend(extra_short[:2])

    home = Path.home()
    ff_low = (folder_filter or "").strip().lower()
    if ff_low == "downloads":
        scan_dirs = [home / "Downloads", home / "OneDrive" / "Downloads"]
    else:
        scan_dirs = [
            home / "Desktop",
            home / "Downloads",
            home / "Documents",
            home / "OneDrive" / "Documents",
            home / "OneDrive" / "Desktop",
        ]

    found: list[dict] = []
    seen = set()

    for d in scan_dirs:
        if not d.exists() or not d.is_dir():
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if not entry.name.lower().endswith(".pdf"):
                        continue
                    score = _score_pdf_name(entry.name, cleaned, tokens)
                    if tokens and score <= 0.0:
                        continue
                    full = os.path.normpath(entry.path)
                    k = full.lower()
                    if k in seen:
                        continue
                    seen.add(k)
                    info = _pdf_info(full, score=score)
                    if info:
                        found.append(info)
        except OSError:
            continue

    sql_tokens = [t for t in tokens if len(t) >= 2]
    if os.path.exists(INDEX_DB) and (sql_tokens or ff_low or not found):
        rows = []
        try:
            with sqlite3.connect(INDEX_DB, timeout=2.0) as conn:
                folder_clause = " AND full_path LIKE ?" if ff_low else ""
                folder_param = [f"%\\{ff_low}\\%"] if ff_low else []
                if sql_tokens:
                    strict_sql = (
                        "SELECT name, parent, full_path, size_bytes, mtime FROM files "
                        "WHERE ext_lower = '.pdf' AND size_bytes > 0"
                        + folder_clause
                        + " AND "
                        + " AND ".join("name_lower LIKE ?" for _ in sql_tokens[:5])
                        + " ORDER BY mtime DESC LIMIT 30"
                    )
                    strict_params = folder_param + [f"%{t}%" for t in sql_tokens[:5]]
                    rows = conn.execute(strict_sql, strict_params).fetchall()
                    if not rows and len(sql_tokens) > 1:
                        or_sql = (
                            "SELECT name, parent, full_path, size_bytes, mtime FROM files "
                            "WHERE ext_lower = '.pdf' AND size_bytes > 0"
                            + folder_clause
                            + " AND ("
                            + " OR ".join("name_lower LIKE ?" for _ in sql_tokens[:5])
                            + ") ORDER BY mtime DESC LIMIT 40"
                        )
                        rows = conn.execute(or_sql, strict_params).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT name, parent, full_path, size_bytes, mtime FROM files "
                        "WHERE ext_lower = '.pdf' AND size_bytes > 0"
                        + folder_clause
                        + " ORDER BY mtime DESC LIMIT 20",
                        folder_param,
                    ).fetchall()
        except sqlite3.Error:
            rows = []

        for name, parent, full_path, size_bytes, mtime in rows:
            if not size_bytes or size_bytes <= 0:
                continue
            k = full_path.lower()
            if ff_low and f"\\{ff_low}\\" not in k:
                continue
            if k in seen or not os.path.isfile(full_path):
                continue
            try:
                if os.path.getsize(full_path) <= 0:
                    continue
            except OSError:
                continue
            score = _score_pdf_name(name, cleaned, tokens)
            if tokens and score <= 0.0:
                continue
            seen.add(k)
            found.append(
                {
                    "name": name,
                    "path": full_path,
                    "parent": parent,
                    "size_bytes": size_bytes,
                    "size_str": _human_size(size_bytes),
                    "mtime": mtime,
                    "mod_str": datetime.fromtimestamp(mtime).strftime("%d %b %Y %I:%M %p"),
                    "score": score,
                }
            )

    if tokens:
        found = [x for x in found if x["score"] > 0.0]

    if latest_only or not tokens:
        found.sort(key=lambda x: x["mtime"], reverse=True)
    else:
        found.sort(key=lambda x: (round(x["score"], 3), x["mtime"]), reverse=True)
    return found[:limit]



def _extract_pages(path: str) -> list[str]:
    norm = os.path.normpath(path)
    mtime = os.path.getmtime(norm)
    key = (norm.lower(), mtime)
    if key in _DOC_CACHE:
        return _DOC_CACHE[key]

    pages: list[str] = []
    with _require_fitz().open(norm) as doc:
        for page in doc:
            txt = page.get_text("text") or ""
            txt = re.sub(r"[ \t]+", " ", txt)
            txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
            pages.append(txt)

    if len(_DOC_CACHE) >= _MAX_CACHE_DOCS:
        _DOC_CACHE.pop(next(iter(_DOC_CACHE)))
    _DOC_CACHE[key] = pages
    return pages


def _render_pages_for_vision(path: str, page_nums_1based: list[int], dpi: int = 110) -> list[str]:
    urls: list[str] = []
    with _require_fitz().open(path) as doc:
        total = len(doc)
        for pno in page_nums_1based[:2]:
            if 1 <= pno <= total:
                pix = doc[pno - 1].get_pixmap(dpi=dpi)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                urls.append(_pil_to_data_url(img, max_dim=1280, quality=85))
    return urls


def _chunk_pages(pages: list[str], chunk_chars: int = 1100, overlap: int = 150) -> list[dict]:
    chunks: list[dict] = []
    for idx, text in enumerate(pages, 1):
        if not text:
            continue
        if len(text) <= chunk_chars:
            chunks.append({"page": idx, "text": text})
            continue
        start = 0
        while start < len(text):
            end = min(len(text), start + chunk_chars)
            chunks.append({"page": idx, "text": text[start:end].strip()})
            if end >= len(text):
                break
            start = max(start + 1, end - overlap)
    return chunks


def _retrieve_relevant_chunks(pages: list[str], question: str, max_chunks: int = 6, max_total_chars: int = 7200) -> list[dict]:
    chunks = _chunk_pages(pages)
    if not chunks:
        return []

    q_tokens = [t for t in re.split(r"[^a-z0-9]+", (question or "").lower()) if len(t) >= 2 and t not in _STOPWORDS]
    if not q_tokens:
        # Overview request: take opening pages + evenly spaced samples if large
        if len(chunks) <= max_chunks:
            return chunks
        picked = chunks[:3]
        step = max(1, (len(chunks) - 3) // (max_chunks - 3))
        for i in range(3, len(chunks), step):
            picked.append(chunks[i])
            if len(picked) >= max_chunks:
                break
        return picked

    # BM25-style TF-IDF scoring over chunks
    n_docs = len(chunks)
    df: Counter = Counter()
    doc_tfs: list[Counter] = []
    for ch in chunks:
        toks = re.findall(r"[a-z0-9]+", ch["text"].lower())
        tf = Counter(toks)
        doc_tfs.append(tf)
        for qt in set(q_tokens):
            if qt in tf:
                df[qt] += 1

    scored = []
    q_phrase = " ".join(q_tokens[:4])
    for ch, tf in zip(chunks, doc_tfs):
        score = 0.0
        low_txt = ch["text"].lower()
        for qt in q_tokens:
            if qt in tf:
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                score += (1.0 + math.log(tf[qt])) * idf
            elif len(qt) >= 4 and qt in low_txt:
                score += 0.6
        if len(q_tokens) >= 2 and q_phrase in low_txt:
            score += 3.0
        if score > 0:
            scored.append((score, ch))

    if not scored:
        return chunks[:min(max_chunks, len(chunks))]

    scored.sort(key=lambda x: x[0], reverse=True)
    selected: list[dict] = []
    total_chars = 0
    for _, ch in scored:
        if len(selected) >= max_chunks or (total_chars + len(ch["text"])) > max_total_chars:
            if selected:
                break
        selected.append(ch)
        total_chars += len(ch["text"])

    selected.sort(key=lambda x: x["page"])
    return selected


def _open_pdf_file(path: str, page_num: int | None = None) -> str:
    norm = os.path.normpath(path)
    if page_num and page_num > 1:
        # Edge/Chrome open PDFs directly at #page=N
        file_url = "file:///" + quote(norm.replace("\\", "/"), safe=":/") + f"#page={page_num}"
        browser = (
            shutil.which("msedge")
            or shutil.which("chrome")
            or next(
                (
                    p
                    for p in (
                        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    )
                    if os.path.exists(p)
                ),
                None,
            )
        )
        if browser:
            subprocess.Popen([browser, file_url], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return f"Opened **`{os.path.basename(norm)}`** at **page {page_num}**."
    os.startfile(norm)
    return f"Opened **`{os.path.basename(norm)}`**."


def _parse_page_range(text: str, total_pages: int) -> list[int]:
    low = (text or "").lower()
    m_range = re.search(r"\bpages?\s+(\d{1,4})\s*(?:-|to|through)\s*(\d{1,4})\b", low)
    if m_range:
        a, b = int(m_range.group(1)), int(m_range.group(2))
        if a > b:
            a, b = b, a
        a = max(1, min(a, total_pages))
        b = max(1, min(b, total_pages))
        return list(range(a, min(b, a + 4) + 1))

    m_single = re.search(r"\bpage\s+#?(\d{1,4})\b", low)
    if m_single:
        p = int(m_single.group(1))
        if 1 <= p <= total_pages:
            return [p]
    return []


def _extract_pdf_target_hint(text: str) -> str:
    """Pull out the likely filename portion from phrases like 'read Assignment I.pdf and explain Q2'."""
    m_path = _WIN_PDF_PATH_RE.search(text or "")
    if m_path:
        return m_path.group(1)

    m_dot = re.search(r"([a-zA-Z0-9_\-\s\.]{2,80}\.pdf)\b", text or "", re.IGNORECASE)
    if m_dot:
        cand = m_dot.group(1).strip()
        # Trim leading command verbs before the filename
        cand = re.sub(
            r"^(?:please\s+)?(?:open|read|explain|summarize|summary\s+of|check|inspect|search|whats?\s+in(?:side)?|what\s+is\s+in(?:side)?|tell\s+me\s+about)\s+(?:the\s+|my\s+)?",
            "",
            cand,
            flags=re.IGNORECASE,
        ).strip()
        return cand

    # Phrase before "pdf" (e.g., "open my DSP pdf", "read Sanjit Mitra pdf")
    m_before = re.search(
        r"(?:open|read|explain|summarize|in|from|about|inside|of)\s+(?:the\s+|my\s+)?([a-zA-Z0-9_\-\s]{2,50}?)\s+pdf\b",
        text or "",
        re.IGNORECASE,
    )
    if m_before:
        return m_before.group(1).strip()

    return text or ""


def handle_pdf_request(text: str, last_files: list[dict] | None = None) -> str:
    global ACTIVE_PDF, LAST_PDF_CANDIDATES

    raw = (text or "").strip()
    low = raw.lower()

    if re.search(r"\bclose\s+pdf\b|\bclear\s+pdf\b", low):
        ACTIVE_PDF = None
        return "Cleared active PDF context."

    wants_open = bool(re.search(r"\bopen\b", low))
    wants_explain = bool(
        re.search(
            r"\b(read|explain|summarize|summary|what(?:'s|s|\s+is)\s+in|inside|tell\s+me|describe|"
            r"solve|answer|topic|topics|question|questions|page|pages|chapter|section|about)\b",
            low,
        )
    )
    has_deep_read_verb = bool(
        re.search(
            r"\b(read|explain|summarize|summary|what(?:'s|s|\s+is)\s+in|inside|tell\s+me\s+about|"
            r"describe|solve|answer|topics?|questions?|pages?|chapters?|sections?)\b",
            low,
        )
    )
    wants_latest = bool(re.search(r"\b(latest|newest|last|recent|most\s+recent)\s+pdf\b", low))
    has_pick_index = bool(re.search(r"\b(?:pdf|file)\s*#?\d{1,2}\b", low))

    wants_list_or_search = (
        not has_deep_read_verb
        and not wants_open
        and not has_pick_index
        and not wants_latest
        and bool(re.search(r"\b(list|show|find|search|pull\s+up|get|fetch|which|what|all|downloaded)\b", low))
    )

    if wants_list_or_search:
        wants_downloads_only = bool(re.search(r"\b(downloaded|in\s+downloads?|from\s+downloads?)\b", low))
        topic_hint = _extract_pdf_target_hint(raw)
        ff = "downloads" if wants_downloads_only else ""
        cands = find_pdf_candidates(topic_hint, latest_only=(not bool(topic_hint)), limit=10, folder_filter=ff)
        LAST_PDF_CANDIDATES = cands
        if not cands:
            scope = " in your Downloads folder" if wants_downloads_only else ""
            label = f" matching `{topic_hint}`" if topic_hint else ""
            return f"No PDF files found{scope}{label}."
        if wants_downloads_only and not topic_hint:
            heading = "**Downloaded PDFs (Downloads Folder)**"
        elif topic_hint:
            heading = f"**Matching PDFs for `{topic_hint}`**"
        else:
            heading = "**Recent PDFs on Your PC**"
        lines = [heading]
        for i, c in enumerate(cands, 1):
            lines.append(f"{i}. `{c['name']}` - {c['size_str']} | `{c['parent']}` _({c['mod_str']})_")
        lines.append("\nSay **`read pdf 1`** or **`open pdf 1`** to work with one.")
        return "\n".join(lines)

    target: dict | None = None
    alt_candidates: list[dict] = []

    m_pick = re.search(r"\b(?:pdf|file)\s*#?(\d{1,2})\b", low)
    if m_pick and LAST_PDF_CANDIDATES:
        idx = int(m_pick.group(1)) - 1
        if 0 <= idx < len(LAST_PDF_CANDIDATES):
            target = LAST_PDF_CANDIDATES[idx]

    if not target and m_pick and last_files:
        idx = int(m_pick.group(1)) - 1
        if 0 <= idx < len(last_files) and last_files[idx].get("path", "").lower().endswith(".pdf"):
            target = _pdf_info(last_files[idx]["path"], score=1.0)

    explicit_hint = _extract_pdf_target_hint(raw)
    explicit_pronoun = bool(re.search(r"\b(this\s+pdf|that\s+pdf|the\s+pdf|inside\s+it|in\s+it|open\s+it|read\s+it|explain\s+it|summarize\s+it)\b", low))

    if not target and _has_active_pdf() and (explicit_pronoun or (not wants_latest and not re.search(r"\.pdf\b", low) and not re.search(r"\bpdf\b", low))):
        target = ACTIVE_PDF

    if not target:
        cands = find_pdf_candidates(explicit_hint if not wants_latest else "", latest_only=wants_latest, limit=5)
        if cands:
            LAST_PDF_CANDIDATES = cands
            target = cands[0]
            alt_candidates = cands[1:3]
        elif _has_active_pdf():
            target = ACTIVE_PDF
        else:
            return (
                "I couldn't find a matching PDF on your PC. "
                "Try **`list my pdfs`** to see recent PDFs, or paste the exact filename."
            )

    ACTIVE_PDF = dict(target)
    ACTIVE_PDF["ts"] = time.time()

    path = target["path"]
    name = target["name"]

    # Check total pages quickly
    try:
        with _require_fitz().open(path) as doc:
            total_pages = len(doc)
    except Exception as e:
        return f"Found `{name}`, but could not open it as a valid PDF: {e}"

    req_pages = _parse_page_range(raw, total_pages)

    # Action A: Open only (e.g. "open Assignment I.pdf" or "open page 5 of Assignment I.pdf")
    if wants_open and not wants_explain:
        msg = _open_pdf_file(path, page_num=req_pages[0] if req_pages else None)
        alt_note = ""
        if alt_candidates:
            alts = ", ".join(f"{i}. `{c['name']}`" for i, c in enumerate(alt_candidates, 2))
            alt_note = f"\n_Other matches: {alts} (say `open pdf 2` to switch)_"
        return f"{msg} ({total_pages} pages, {target['size_str']}). You can now ask me to explain or summarize it.{alt_note}"

    # Action B: Open + Explain together if user asked for both ("open and explain Assignment I.pdf")
    opened_prefix = ""
    if wants_open and wants_explain:
        opened_prefix = _open_pdf_file(path, page_num=req_pages[0] if req_pages else None) + "\n\n"

    # Extract text pages (cached)
    pages = _extract_pages(path)
    non_empty_chars = sum(len(p) for p in pages)
    wants_visual = bool(re.search(r"\b(diagram|figure|plot|graph|image|handwritten|scan|scanned|circuit|waveform)\b", low))

    # Case 1: Specific page(s) requested
    if req_pages:
        page_texts = [f"--- Page {p} ---\n{pages[p - 1]}" for p in req_pages if pages[p - 1].strip()]
        combined = "\n\n".join(page_texts)

        # Vision fallback if requested page is scanned/image-only or user asked about a diagram
        if len(combined.strip()) < 60 or wants_visual:
            img_urls = _render_pages_for_vision(path, req_pages)
            if img_urls:
                ans = ask_vision_llm(
                    f"These are rendered page(s) {req_pages} from the PDF '{name}'. {raw}",
                    img_urls,
                )
                return f"{opened_prefix}_Vision-read `{name}` (Page {', '.join(map(str, req_pages))} of {total_pages})_\n\n{ans}"

        if len(combined) > 8500:
            combined = combined[:8500] + "\n...[truncated]..."

        sys_msg = (
            f"You are Jarvis explaining pages {req_pages} of the PDF '{name}' ({total_pages} pages total). "
            "Be clear, structured, and accurate. Preserve exact formulas, code, questions, and page numbers."
        )
        ans = _ask_pdf_llm(sys_msg, f"Extracted PDF Text:\n{combined}\n\nUser Request:\n{raw}")
        return f"{opened_prefix}_Read `{name}` (Page {', '.join(map(str, req_pages))} of {total_pages})_\n\n{ans}"

    # Case 2: Whole PDF is scanned / image-based (no selectable text)
    if non_empty_chars < 80:
        sample_pages = [1, 2] if total_pages >= 2 else [1]
        img_urls = _render_pages_for_vision(path, sample_pages)
        if not img_urls:
            return f"{opened_prefix}`{name}` ({total_pages} pages) appears to be empty or unreadable."
        ans = ask_vision_llm(
            f"This PDF ('{name}', {total_pages} pages) is scanned/image-based. Here are page(s) {sample_pages}. {raw}",
            img_urls,
        )
        more_note = f"\n\n_(Scanned PDF: analyzed pages 1-{len(sample_pages)} of {total_pages}. Ask `explain page 3` to inspect more pages.)_" if total_pages > len(sample_pages) else ""
        return f"{opened_prefix}_Vision-read `{name}` ({total_pages} pages, scanned)_\n\n{ans}{more_note}"

    # Case 3: Text PDF ? Full read (short PDF) or Local RAG chunk retrieval (long PDF)
    if non_empty_chars <= 7800:
        context_blocks = [f"--- Page {i} ---\n{txt}" for i, txt in enumerate(pages, 1) if txt.strip()]
        context = "\n\n".join(context_blocks)
        used_pages = [i for i, txt in enumerate(pages, 1) if txt.strip()]
    else:
        # Remove filename words from query so retrieval focuses on the topic/question
        name_words = set(re.findall(r"[a-z0-9]+", name.lower()))
        q_clean = " ".join(w for w in re.findall(r"[a-z0-9]+", low) if w not in name_words and w not in _STOPWORDS)
        chunks = _retrieve_relevant_chunks(pages, q_clean, max_chunks=6, max_total_chars=7200)
        context = "\n\n".join(f"--- Page {c['page']} ---\n{c['text']}" for c in chunks)
        used_pages = sorted({c["page"] for c in chunks})

    sys_msg = (
        f"You are Jarvis explaining the local PDF '{name}' ({total_pages} pages total). "
        "Base your explanation strictly on the provided excerpts. Cite page numbers like (Page X). "
        "Keep explanations clear, well-structured, and directly useful for studying or quick review."
    )
    ans = _ask_pdf_llm(sys_msg, f"PDF Excerpts:\n{context}\n\nUser Request:\n{raw}")

    page_label = (
        f"all {total_pages} pages"
        if len(used_pages) == total_pages
        else f"pages {', '.join(map(str, used_pages))} of {total_pages}"
    )
    alt_note = ""
    if alt_candidates:
        alts = ", ".join(f"{i}. `{c['name']}`" for i, c in enumerate(alt_candidates, 2))
        alt_note = f"\n\n_Other PDF matches: {alts} (say **`read pdf 2`** to switch)_"
    return f"{opened_prefix}_Read `{name}` ({page_label})_\n\n{ans}{alt_note}"
