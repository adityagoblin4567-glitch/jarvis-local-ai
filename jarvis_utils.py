"""Shared utilities for Jarvis Local AI.

Centralizes JSON extraction from LLM output, safe HTTP body bounds, path
confinement, secret redaction, atomic writes, PDF text extraction, process
watching, and logging so modules stay small and consistent.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

ORDINAL_WORDS: dict[str, int] = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
}

DEFAULT_GAME_PROCESSES = ("valorant-win64-shipping.exe",)

_TG_PATCH_LOCK = threading.Lock()
_REDACT_TOKEN_RE = re.compile(r"([?&](?:token|api_key|key)=)[^&\s'\"]+", re.IGNORECASE)
_REDACT_BOT_RE = re.compile(r"(api\.telegram\.org/bot)[^/\s'\"]+", re.IGNORECASE)


def get_logger(name: str) -> logging.Logger:
    """Return a consistently formatted logger without duplicating handlers."""
    logger = logging.getLogger(name)
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
        logger.addHandler(handler)
        level_name = os.environ.get("JARVIS_LOG_LEVEL", "INFO").upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
    return logger


def redact_secrets(text: str) -> str:
    """Redact bearer/query tokens and Telegram bot tokens from logs or error messages."""
    if not text:
        return ""
    out = _REDACT_TOKEN_RE.sub(r"\1[REDACTED]", str(text))
    out = _REDACT_BOT_RE.sub(r"\1[REDACTED]", out)
    return out


def extract_json_object(raw: str) -> Optional[dict[str, Any]]:
    """Extract the first valid JSON object from an LLM response string.

    Handles markdown code fences and trailing prose containing braces cleanly.
    Returns None if no valid JSON object is found.
    """
    if not raw:
        return None
    text = raw.strip()
    decoder = json.JSONDecoder()
    # Try parsing directly first
    if text.startswith("{"):
        try:
            obj, _ = decoder.raw_decode(text)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # Scan for each '{' and decode the first valid dict
    idx = 0
    while True:
        pos = text.find("{", idx)
        if pos < 0:
            return None
        try:
            obj, _ = decoder.raw_decode(text, pos)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        idx = pos + 1


def parse_content_length(headers: Any, max_bytes: int) -> int:
    """Safely parse Content-Length and enforce an upper bound."""
    raw = headers.get("Content-Length")
    if raw is None or str(raw).strip() == "":
        return 0
    try:
        length = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError("Invalid Content-Length header") from exc
    if length < 0:
        raise ValueError("Negative Content-Length header")
    if length > max_bytes:
        raise ValueError(f"Payload exceeds maximum allowed size ({max_bytes} bytes)")
    return length


def is_path_within(path: str | Path, roots: Iterable[str | Path]) -> bool:
    """Return True iff the resolved path lies strictly inside or equals one of roots."""
    try:
        resolved = Path(path).resolve()
    except (OSError, ValueError):
        return False
    for root in roots:
        try:
            base = Path(root).resolve()
            if resolved == base or resolved.is_relative_to(base):
                return True
        except (OSError, ValueError):
            continue
    return False


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write text to disk via a temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def prune_old_files(directory: Path, max_age_days: float = 7.0, keep_names: Iterable[str] = ()) -> int:
    """Delete files older than max_age_days inside directory (non-recursive). Returns count deleted."""
    if not directory.exists() or not directory.is_dir():
        return 0
    cutoff = time.time() - (max_age_days * 86400.0)
    keep = {n.lower() for n in keep_names}
    removed = 0
    for entry in directory.iterdir():
        if not entry.is_file() or entry.name.lower() in keep:
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def get_configured_game_processes() -> tuple[str, ...]:
    """Return lowercased game process names from GAME_PROCESSES env or default."""
    raw = os.environ.get("GAME_PROCESSES", "")
    if not raw.strip():
        try:
            from jarvis_config import get_env
            raw = get_env("GAME_PROCESSES", "")
        except Exception:
            raw = ""
    items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return tuple(items) if items else DEFAULT_GAME_PROCESSES


def is_game_running(process_names: Optional[Iterable[str]] = None) -> bool:
    """Return True if any configured game executable is currently running."""
    targets = {n.lower() for n in (process_names or get_configured_game_processes())}
    if not targets:
        return False
    try:
        import psutil
        for proc in psutil.process_iter(["name"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name in targets:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except ImportError:
        return False
    except Exception:
        get_logger("utils").debug("Process scan failed", exc_info=True)
    return False


def extract_pdf_text(pdf_path: str | Path, max_chars: int = 28000, max_pages: int = 40, page_labels: bool = False) -> str:
    """Extract text from a PDF using pypdf -> PyMuPDF (fitz) -> pdfplumber fallback."""
    path_str = str(pdf_path)
    logger = get_logger("pdf")

    # 1. pypdf
    try:
        from pypdf import PdfReader
        reader = PdfReader(path_str)
        parts: list[str] = []
        total = 0
        for i, page in enumerate(reader.pages[:max_pages]):
            txt = (page.extract_text() or "").strip()
            if not txt:
                continue
            chunk = f"[Page {i + 1}]\n{txt}" if page_labels else txt
            parts.append(chunk)
            total += len(chunk)
            if total >= max_chars:
                break
        if parts:
            return ("\n\n" if page_labels else "\n").join(parts)[:max_chars].strip()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("pypdf failed for %s: %s", path_str, exc)

    # 2. PyMuPDF (fitz)
    try:
        import fitz
        doc = fitz.open(path_str)
        try:
            parts = []
            total = 0
            for i, page in enumerate(doc):
                if i >= max_pages:
                    break
                txt = (page.get_text("text") or "").strip()
                if not txt:
                    continue
                chunk = f"[Page {i + 1}]\n{txt}" if page_labels else txt
                parts.append(chunk)
                total += len(chunk)
                if total >= max_chars:
                    break
            if parts:
                return ("\n\n" if page_labels else "\n").join(parts)[:max_chars].strip()
        finally:
            doc.close()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("PyMuPDF failed for %s: %s", path_str, exc)

    # 3. pdfplumber
    try:
        import pdfplumber
        parts = []
        total = 0
        with pdfplumber.open(path_str) as pdf:
            for i, page in enumerate(pdf.pages[:max_pages]):
                txt = (page.extract_text() or "").strip()
                if not txt:
                    continue
                chunk = f"[Page {i + 1}]\n{txt}" if page_labels else txt
                parts.append(chunk)
                total += len(chunk)
                if total >= max_chars:
                    break
        if parts:
            return ("\n\n" if page_labels else "\n").join(parts)[:max_chars].strip()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("pdfplumber failed for %s: %s", path_str, exc)

    return ""


def patch_telegram_ipv4() -> None:
    """Force IPv4 DNS resolution for telegram.org once per process (fixes WinError 10054)."""
    with _TG_PATCH_LOCK:
        if getattr(socket, "_jarvis_tg_ipv4_patched", False):
            return
        orig_gai = socket.getaddrinfo

        def _tg_ipv4_gai(host, port, family=0, type=0, proto=0, flags=0):
            if isinstance(host, str) and host.lower().endswith("telegram.org"):
                family = socket.AF_INET
            return orig_gai(host, port, family, type, proto, flags)

        socket.getaddrinfo = _tg_ipv4_gai  # type: ignore[assignment]
        socket._jarvis_tg_ipv4_patched = True  # type: ignore[attr-defined]
