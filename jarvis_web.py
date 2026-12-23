import html
import re
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable

import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}

_URL_RE = re.compile(r"https?://[^\s<>\"'\[\]\(\)]+", re.IGNORECASE)

_LOCAL_GUARD_WORDS = (
    "email", "emails", "gmail", "inbox", "mail", "mails",
    "calendar", "schedule", "event", "events", "meeting", "meetings",
    "whatsapp", "message", "contact", "contacts",
    "file", "files", "folder", "folders", "pdf", "docx", "pptx", "xlsx", "csv", "txt",
    "drive", "disk", "laptop", "pc", "desktop", "downloads", "documents", "local",
    "memory", "memories", "graph", "neo4j", "briefing",
)

_EXPLICIT_WEB_PATTERNS = [
    r"\b(web\s+search|search\s+(the\s+)?(web|internet|online|google)|google\s+(for|about)?)\b",
    r"\b(latest|breaking|today'?s|recent)\s+news\b",
    r"\bnews\s+(about|on|for)\b",
    r"\b(weather|temperature|forecast)\s+(in|for|at)\b",
    r"\b(current|live|today'?s)\s+(price|rate|score|stock|weather)\b",
    r"\bwho\s+won\b",
    r"\bwhat\s+is\s+the\s+latest\b",
    r"\bsearch\s+for\b",
    r"\blook\s+up\b",
]

_NEWS_HINTS = (
    "news", "headline", "headlines", "breaking", "latest", "today",
    "recent", "update", "updates", "released", "release", "announced",
)

_BROWSER_HINTS = (
    "open in browser", "open browser", "open google", "in chrome", "in edge",
)


def is_web_search_request(text: str) -> bool:
    raw = (text or "").strip()
    low = raw.lower()
    if not low:
        return False
    if _URL_RE.search(raw):
        return True
    if any(re.search(pat, low) for pat in _EXPLICIT_WEB_PATTERNS[:7]):
        return True
    if re.match(r"^(search|google|look\s+up)\b", low):
        if any(re.search(rf"\b{w}\b", low) for w in _LOCAL_GUARD_WORDS):
            return False
        return True
    if any(re.search(pat, low) for pat in _EXPLICIT_WEB_PATTERNS[7:]):
        if any(re.search(rf"\b{w}\b", low) for w in _LOCAL_GUARD_WORDS):
            return False
        return True
    return False


def _clean_query(text: str) -> str:
    q = (text or "").strip()
    q = re.sub(r"^(hey\s+jarvis|jarvis)[,:\s]+", "", q, flags=re.IGNORECASE)
    q = re.sub(
        r"^(please\s+|can\s+you\s+|could\s+you\s+)?"
        r"(do\s+a\s+)?(web\s+search|search\s+(the\s+)?(web|internet|online|google)|search|google|look\s+up)"
        r"(\s+(for|about|on))?\s+",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(r"\b(and\s+)?(open\s+in\s+browser|open\s+browser|in\s+chrome|in\s+edge)\b", "", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+", " ", q).strip(" ?!.,\"'")
    return q or text.strip()


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    txt = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", raw)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _search_bing_rss(query: str, max_results: int = 5, news: bool = False) -> list[dict]:
    base = "https://www.bing.com/news/search" if news else "https://www.bing.com/search"
    url = f"{base}?q={urllib.parse.quote_plus(query)}&format=rss"
    try:
        r = requests.get(url, headers=HEADERS, timeout=7)
        if r.status_code != 200 or "<item>" not in r.text:
            return []
        root = ET.fromstring(r.content)
        hits = []
        for item in root.findall(".//item")[:max_results]:
            title = _strip_html(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            desc = _strip_html(item.findtext("description") or "")
            pub = (item.findtext("pubDate") or "").strip()
            if title and link:
                hits.append({
                    "title": title,
                    "url": link,
                    "snippet": desc,
                    "date": pub,
                    "source": "bing_news" if news else "bing",
                })
        return hits
    except Exception:
        return []


def _search_google_news_rss(query: str, max_results: int = 5) -> list[dict]:
    url = (
        "https://news.google.com/rss/search?"
        f"q={urllib.parse.quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
    )
    try:
        r = requests.get(url, headers=HEADERS, timeout=7)
        if r.status_code != 200 or "<item>" not in r.text:
            return []
        root = ET.fromstring(r.content)
        hits = []
        for item in root.findall(".//item")[:max_results]:
            title = _strip_html(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            desc = _strip_html(item.findtext("description") or "")
            pub = (item.findtext("pubDate") or "").strip()
            if title and link:
                hits.append({
                    "title": title,
                    "url": link,
                    "snippet": desc if desc and desc != title else "",
                    "date": pub,
                    "source": "google_news",
                })
        return hits
    except Exception:
        return []


def _search_ddgs_google(query: str, max_results: int = 5) -> list[dict]:
    hits = []
    try:
        from ddgs import DDGS
        rows = DDGS(timeout=8).text(query, max_results=max_results, backend="auto") or []
        for row in rows:
            title = (row.get("title") or "").strip()
            link = (row.get("href") or row.get("url") or "").strip()
            body = (row.get("body") or row.get("snippet") or "").strip()
            if title and link:
                _blob = f"{title} {link} {body}".lower()
                if any(s in _blob for s in ("satta", "matka", "dpboss", "kalyan")) and "satta" not in query.lower():
                    continue
                hits.append({
                    "title": title,
                    "url": link,
                    "snippet": body,
                    "date": "",
                    "source": "web",
                })
    except Exception:
        pass

    if hits:
        return hits[:max_results]

    # Reliable fallback: DuckDuckGo HTML endpoint (no API key, no JS required)
    try:
        r = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers=HEADERS,
            timeout=8,
        )
        if r.status_code == 200:
            blocks = re.findall(
                r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
                r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>',
                r.text,
                re.S,
            )
            for raw_url, raw_title, raw_snip in blocks:
                link = html.unescape(raw_url).strip()
                m_u = re.search(r"uddg=([^&]+)", link)
                if m_u:
                    link = urllib.parse.unquote(m_u.group(1))
                title = _strip_html(raw_title)
                body = _strip_html(raw_snip)
                if title and link.startswith("http"):
                    hits.append({
                        "title": title,
                        "url": link,
                        "snippet": body,
                        "date": "",
                        "source": "ddg_html",
                    })
                if len(hits) >= max_results:
                    break
    except Exception:
        pass
    return hits

def _search_wikipedia(query: str, max_results: int = 2) -> list[dict]:
    try:
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": max_results,
            "format": "json",
            "utf8": 1,
        }
        r = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params=params,
            headers=HEADERS,
            timeout=6,
        )
        if r.status_code != 200:
            return []
        items = r.json().get("query", {}).get("search", [])
        hits = []
        for it in items:
            title = it.get("title", "").strip()
            if not title:
                continue
            slug = urllib.parse.quote(title.replace(" ", "_"))
            hits.append({
                "title": f"{title} ? Wikipedia",
                "url": f"https://en.wikipedia.org/wiki/{slug}",
                "snippet": _strip_html(it.get("snippet", "")),
                "date": "",
                "source": "wikipedia",
            })
        return hits
    except Exception:
        return []


def _fetch_wikipedia_page(url: str, max_chars: int = 5500, timeout: float = 6.0) -> str:
    m = re.match(r"https?://([a-z-]+)\.wikipedia\.org/wiki/([^#?]+)", url, re.IGNORECASE)
    if not m:
        return ""
    lang, raw_title = m.group(1), m.group(2)
    title = urllib.parse.unquote(raw_title).replace("_", " ")
    try:
        r = requests.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "prop": "extracts",
                "explaintext": 1,
                "redirects": 1,
                "titles": title,
                "format": "json",
                "utf8": 1,
            },
            headers={"User-Agent": "JarvisLocalAI/2.0 (local desktop assistant)"},
            timeout=timeout,
        )
        if r.status_code != 200:
            return ""
        pages = r.json().get("query", {}).get("pages", {})
        for page in pages.values():
            extract = (page.get("extract") or "").strip()
            if extract:
                return extract[:max_chars]
    except Exception:
        return ""
    return ""


def fetch_page_text(url: str, max_chars: int = 2400, timeout: float = 4.5) -> str:
    if not url or "news.google.com/rss/articles" in url:
        return ""
    url = url.strip().rstrip(".,);]>")
    if "wikipedia.org/wiki/" in url.lower():
        wiki_txt = _fetch_wikipedia_page(url, max_chars=max_chars, timeout=max(timeout, 6.0))
        if wiki_txt:
            return wiki_txt
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        ctype = (r.headers.get("content-type") or "").lower()
        if r.status_code != 200 or ("text/html" not in ctype and "text/plain" not in ctype):
            return ""
        text = _strip_html(r.text)
        return text[:max_chars]
    except Exception:
        return ""


def web_search(query: str, max_results: int = 6, news_mode: bool = False) -> list[dict]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        if news_mode:
            f1 = pool.submit(_search_google_news_rss, query, max_results)
            f2 = pool.submit(_search_bing_rss, query, max_results, True)
            f3 = pool.submit(_search_ddgs_google, query, 4)
        else:
            f1 = pool.submit(_search_ddgs_google, query, max_results)
            f2 = pool.submit(_search_bing_rss, query, max_results, False)
            f3 = pool.submit(_search_wikipedia, query, 2)

        batches = []
        for fut in (f1, f2, f3):
            try:
                batches.append(fut.result(timeout=10))
            except Exception:
                batches.append([])

    merged, seen = [], set()
    for batch in batches:
        for h in batch:
            norm_url = h["url"].rstrip("/").lower()
            if norm_url not in seen:
                seen.add(norm_url)
                merged.append(h)
    return merged[:max_results]


def _format_sources(hits: list[dict]) -> str:
    lines = ["**Sources**"]
    for i, h in enumerate(hits, 1):
        title = h["title"].replace("[", "(").replace("]", ")")
        date_tag = f" _({h['date'][:16]})_" if h.get("date") else ""
        lines.append(f"{i}. [{title}]({h['url']}){date_tag}")
    return "\n".join(lines)


def search_and_answer(user_text: str, ask_llm_fn: Callable | None = None) -> str:
    now_str = datetime.now().strftime("%A, %d %B %Y")
    low = (user_text or "").lower()

    # Direct URL reading mode
    url_match = _URL_RE.search(user_text or "")
    if url_match:
        target_url = url_match.group(0).rstrip(".,);")
        page_text = fetch_page_text(target_url, max_chars=5500, timeout=8.0)
        if not page_text:
            return f"I couldn't fetch readable text from {target_url} (the site may block automated requests)."
        if ask_llm_fn is None:
            return f"**Page Excerpt ({target_url})**\n\n{page_text[:1200]}"
        sys_prompt = (
            f"You are Jarvis. Today is {now_str}. Answer the user's request strictly using "
            "the fetched webpage text below. Be concise, accurate, and use clean bullet points."
        )
        ans = ask_llm_fn(
            sys_prompt,
            f"User request: {user_text}\n\nWebpage ({target_url}):\n{page_text}",
            temperature=0.25,
            max_tokens=500,
            use_history=False,
        )
        return f"{ans.strip()}\n\n**Source**\n1. [{target_url}]({target_url})"

    query = _clean_query(user_text)
    news_mode = any(re.search(rf"\b{w}\b", low) for w in _NEWS_HINTS)
    open_browser = any(h in low for h in _BROWSER_HINTS)

    print(f"[Web] Query='{query}' (news={news_mode})")
    if open_browser:
        webbrowser.open(f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}")

    hits = web_search(query, max_results=6, news_mode=news_mode)
    if not hits:
        if not open_browser:
            webbrowser.open(f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}")
        return f"No live search results came back for **{query}** ? I opened Google in your browser instead."

    # Enrich top 2 results with page excerpts in parallel if snippets are sparse
    enrich_targets = [h for h in hits[:3] if len(h.get("snippet", "")) < 260][:2]
    if enrich_targets:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {pool.submit(fetch_page_text, h["url"], 1600, 4.0): h for h in enrich_targets}
            for fut, h in futs.items():
                try:
                    excerpt = fut.result(timeout=4.5)
                    if excerpt:
                        h["excerpt"] = excerpt
                except Exception:
                    pass

    if ask_llm_fn is None:
        bullets = [f"- **{h['title']}**: {h.get('snippet', '')}" for h in hits[:5]]
        return "\n".join(bullets) + "\n\n" + _format_sources(hits[:5])

    context_blocks = []
    for i, h in enumerate(hits[:5], 1):
        block = f"[{i}] Title: {h['title']}\nURL: {h['url']}"
        if h.get("date"):
            block += f"\nPublished: {h['date']}"
        if h.get("snippet"):
            block += f"\nSnippet: {h['snippet']}"
        if h.get("excerpt"):
            block += f"\nExcerpt: {h['excerpt']}"
        context_blocks.append(block)

    sys_prompt = (
        f"You are Jarvis, a sharp, factual local AI assistant. Today is {now_str}. "
        "Answer the user's question directly and concisely using ONLY the live web search results provided. "
        "Use crisp bullet points or a short paragraph, cite source numbers like [1] or [2] inline, "
        "and explicitly note if the results don't fully answer part of the question. Never invent facts."
    )
    user_payload = f"User question: {user_text}\nSearch query: {query}\n\nLive Web Results:\n\n" + "\n\n---\n\n".join(context_blocks)
    answer = ask_llm_fn(sys_prompt, user_payload, temperature=0.25, max_tokens=550, use_history=False)

    prefix = f"*(Opened Google for `{query}` in your browser)*\n\n" if open_browser else ""
    return f"{prefix}{answer.strip()}\n\n{_format_sources(hits[:5])}"


if __name__ == "__main__":
    print("=== Web Search Test ===")
    for i, h in enumerate(web_search("llama.cpp vulkan release", max_results=4), 1):
        print(f"  {i}. [{h['source']}] {h['title']} -> {h['url']}")
    print("\n=== News Search Test ===")
    for i, h in enumerate(web_search("AI technology news", max_results=3, news_mode=True), 1):
        print(f"  {i}. [{h['source']}] {h['title']} ({h['date'][:16]})")
