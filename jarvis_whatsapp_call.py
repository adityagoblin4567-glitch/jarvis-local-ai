"""Phase 3 (#13): Contact-backed WhatsApp Desktop Call, Text & Media Launcher.

Supports:
- Ranked contact lookup (aliases -> exact -> prefix -> word -> substring)
- Direct Voice & Video calling (`place_call`)
- Reliable text messaging (`send_message`) via os.startfile + Win32 clipboard + Enter
- Live screenshot capture (`capture_screenshot`) via PIL or built-in Windows Forms
- Smart local file discovery (`find_local_file`) for PDFs, videos, images, screenshots
- Automated media/file sending (`send_media`) via Win32 CF_HDROP clipboard paste + Enter
"""
from __future__ import annotations

import datetime
import json
import os
import platform
import re
import sqlite3
import struct
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jarvis_config import JARVIS_DIR, get_env, load_json_config

IS_WINDOWS = platform.system() == "Windows"

MEDIA_EXTS: Dict[str, Tuple[str, ...]] = {
    "pdf": (".pdf",),
    "video": (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv"),
    "image": (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"),
    "screenshot": (".png", ".jpg", ".jpeg"),
    "document": (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".txt", ".csv", ".zip"),
    "any": (
        ".pdf", ".mp4", ".mkv", ".mov", ".avi", ".webm",
        ".png", ".jpg", ".jpeg", ".webp", ".gif",
        ".docx", ".doc", ".pptx", ".xlsx", ".txt", ".csv", ".zip",
    ),
}


def normalize_phone(raw: str, default_country_code: str = "") -> str:
    """Return digits-only international number (without leading +)."""
    cc = default_country_code or get_env("DEFAULT_COUNTRY_CODE", "91")
    digits = re.sub(r"\D+", "", str(raw or ""))
    if not digits:
        return ""
    if str(raw).strip().startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if len(digits) == 10 and cc:
        return f"{cc}{digits}"
    if len(digits) == 11 and digits.startswith("0") and cc:
        return f"{cc}{digits[1:]}"
    return digits


def _discover_contact_tables(conn: sqlite3.Connection) -> List[Tuple[str, str, str]]:
    out = []
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    for (tbl,) in cur.fetchall():
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
        low_map = {c.lower(): c for c in cols}
        phone_col = next(
            (low_map[k] for k in ("phone", "phone_number", "mobile", "number", "whatsapp", "tel", "contact_number") if k in low_map),
            None,
        )
        name_col = next(
            (low_map[k] for k in ("name", "full_name", "display_name", "contact_name", "first_name") if k in low_map),
            None,
        )
        if not phone_col:
            phone_col = next((c for c in cols if any(w in c.lower() for w in ("phone", "mobile", "num"))), None)
        if not name_col:
            name_col = next((c for c in cols if "name" in c.lower()), None)
        if phone_col and name_col:
            out.append((tbl, name_col, phone_col))
    return out


def _rank_key(name: str, query_low: str, is_alias: bool = False) -> Tuple[int, int, str]:
    n = re.sub(r"\s+", " ", (name or "").strip().lower())
    q = re.sub(r"\s+", " ", (query_low or "").strip().lower())
    if is_alias:
        tier = 0
    elif n == q:
        tier = 1
    elif n.startswith(q + " ") or n.startswith(q + "-") or n.startswith(q + "_"):
        tier = 2
    elif n.startswith(q):
        tier = 3
    elif re.search(rf"\b{re.escape(q)}\b", n):
        tier = 4
    else:
        tier = 5
    return (tier, len(n), n)


def search_contacts(query: str, db_path: Optional[Path] = None, limit: int = 10) -> List[Dict[str, str]]:
    """Search aliases first, then auto-discovered contact tables in jarvis_memory.db, ranked by relevance."""
    q = (query or "").strip()
    if not q:
        return []
    q_low = q.lower()

    if re.fullmatch(r"[\+\d\s\-\(\)]{7,20}", q) and len(re.sub(r"\D+", "", q)) >= 7:
        norm = normalize_phone(q)
        if norm:
            return [{"name": q, "phone": norm, "source": "direct_phone"}]

    scored: List[Tuple[Tuple[int, int, str], Dict[str, str]]] = []
    search_terms = [q_low]

    aliases = load_json_config("contact_aliases.json", {})
    if isinstance(aliases, dict):
        for alias, target in aliases.items():
            a_low = alias.strip().lower()
            if q_low == a_low:
                if isinstance(target, dict) and target.get("phone"):
                    norm = normalize_phone(target["phone"])
                    if norm:
                        item = {"name": str(target.get("name") or alias), "phone": norm, "source": f"alias:{alias}"}
                        scored.append((_rank_key(item["name"], q_low, is_alias=True), item))
                elif isinstance(target, str):
                    if re.search(r"\d{7,}", target):
                        norm = normalize_phone(target)
                        if norm:
                            item = {"name": alias, "phone": norm, "source": f"alias:{alias}"}
                            scored.append((_rank_key(item["name"], q_low, is_alias=True), item))
                    elif target.strip():
                        t_low = target.strip().lower()
                        if t_low not in search_terms:
                            search_terms.insert(0, t_low)

    path = Path(db_path) if db_path else (JARVIS_DIR / "jarvis_memory.db")
    if path.exists():
        conn = sqlite3.connect(str(path))
        try:
            tables = _discover_contact_tables(conn)
            for term_idx, term in enumerate(search_terms):
                is_redirect = (term_idx == 0 and len(search_terms) > 1)
                for tbl, name_col, phone_col in tables:
                    sql = (
                        f'SELECT "{name_col}", "{phone_col}" FROM "{tbl}" '
                        f'WHERE LOWER(CAST("{name_col}" AS TEXT)) LIKE ? LIMIT 100'
                    )
                    rows = conn.execute(sql, (f"%{term}%",)).fetchall()
                    for n, p in rows:
                        norm = normalize_phone(str(p or ""))
                        if norm:
                            name_str = str(n or "").strip()
                            item = {"name": name_str, "phone": norm, "source": f"db:{tbl}"}
                            rk = _rank_key(name_str, term, is_alias=is_redirect and name_str.lower() == term)
                            scored.append((rk, item))
        finally:
            conn.close()

    scored.sort(key=lambda pair: pair[0])

    dedup: List[Dict[str, str]] = []
    seen = set()
    for _rk, r in scored:
        if r["phone"] not in seen:
            seen.add(r["phone"])
            dedup.append(r)
    return dedup[:limit]


# ---------------------------------------------------------------------------
# Local File Discovery & Live Screenshot Capture
# ---------------------------------------------------------------------------

def _search_roots(kind: str = "any") -> List[Path]:
    home = Path.home()
    roots: List[Path] = []
    if kind == "screenshot":
        roots.extend([
            home / "Pictures" / "Screenshots",
            home / "OneDrive" / "Pictures" / "Screenshots",
            JARVIS_DIR / "uploads" / "screenshots",
            home / "Desktop",
            home / "Downloads",
        ])
    elif kind == "video":
        roots.extend([
            JARVIS_DIR / "clips",
            home / "Videos",
            home / "Videos" / "Captures",
            home / "Downloads",
            home / "Desktop",
            JARVIS_DIR / "uploads",
        ])
    elif kind == "pdf":
        roots.extend([
            JARVIS_DIR / "uploads",
            home / "Downloads",
            home / "Desktop",
            home / "Documents",
            home / "OneDrive" / "Documents",
            JARVIS_DIR,
        ])
    else:
        roots.extend([
            JARVIS_DIR / "uploads",
            JARVIS_DIR / "clips",
            home / "Downloads",
            home / "Desktop",
            home / "Documents",
            home / "Pictures" / "Screenshots",
            home / "Pictures",
            home / "Videos",
            home / "OneDrive" / "Desktop",
            home / "OneDrive" / "Documents",
        ])
    uniq: List[Path] = []
    seen = set()
    for r in roots:
        try:
            rp = r.resolve()
        except Exception:
            rp = r
        if rp not in seen and r.exists() and r.is_dir():
            seen.add(rp)
            uniq.append(r)
    return uniq


def _iter_files_limited(root: Path, max_depth: int = 2, max_files: int = 1200):
    """Fast breadth-limited directory walk (skips heavy system/venv dirs)."""
    skip = {"node_modules", ".git", "__pycache__", "venv", ".venv", "frida-env", "AppData"}
    count = 0
    stack: List[Tuple[Path, int]] = [(root, 0)]
    while stack and count < max_files:
        cur, depth = stack.pop(0)
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if count >= max_files:
                        break
                    name = entry.name
                    if name.startswith(".") or name in skip:
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False):
                            count += 1
                            yield Path(entry.path)
                        elif depth < max_depth and entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), depth + 1))
                    except OSError:
                        continue
        except OSError:
            continue


def find_local_file(
    query: str = "",
    kind: str = "any",
    extra_roots: Optional[List[Path]] = None,
    limit: int = 6,
) -> List[Dict[str, Any]]:
    """Find matching local files (exact path, 'latest', or fuzzy name search)."""
    q = (query or "").strip().strip("\"'")
    k = (kind or "any").strip().lower()
    allowed = MEDIA_EXTS.get(k, MEDIA_EXTS["any"])

    # 1. Direct existing path
    if q:
        direct = Path(q).expanduser()
        if direct.exists() and direct.is_file():
            st = direct.stat()
            return [{
                "path": str(direct.resolve()),
                "name": direct.name,
                "size_bytes": st.st_size,
                "mtime": st.st_mtime,
            }]

    q_low = q.lower()
    want_latest = (
        not q_low
        or q_low in ("latest", "last", "recent", "newest", "this", "uploaded", "current", "that")
        or bool(re.fullmatch(r"(?:latest|last|recent|newest|this|my|the|uploaded)\s+(?:pdf|video|clip|image|photo|pic|picture|screenshot|file|doc|document)", q_low))
    )

    # Clean query tokens for fuzzy search
    clean_q = re.sub(
        r"\b(?:latest|last|recent|the|my|file|pdf|video|clip|image|photo|screenshot|document|doc)\b",
        " ",
        q_low,
    ).strip()
    tokens = [tok for tok in re.split(r"[\s_\-\.]+", clean_q) if len(tok) >= 2]

    roots = list(extra_roots) if extra_roots is not None else _search_roots(k)
    candidates: List[Tuple[Tuple[int, float], Dict[str, Any]]] = []
    seen_paths = set()

    for root_idx, rdir in enumerate(roots):
        if not rdir.exists():
            continue
        depth = 1 if rdir == JARVIS_DIR else 2
        for fp in _iter_files_limited(rdir, max_depth=depth):
            ext = fp.suffix.lower()
            if k != "any" and ext not in allowed:
                continue
            if k == "any" and want_latest and ext not in allowed:
                continue
            rp = str(fp.resolve())
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue

            fname_low = fp.name.lower()
            stem_low = fp.stem.lower()

            if want_latest and not tokens:
                # Prefer newest modified file; tiny boost for uploads/clips/screenshots roots
                tier = 0 if root_idx == 0 and q_low in ("this", "uploaded") else 1
                candidates.append(((tier, -st.st_mtime), {
                    "path": rp, "name": fp.name, "size_bytes": st.st_size, "mtime": st.st_mtime,
                }))
            else:
                score = None
                if q_low == fname_low or q_low == stem_low or (clean_q and clean_q in (fname_low, stem_low)):
                    score = 0
                elif clean_q and (fname_low.startswith(clean_q) or stem_low.startswith(clean_q)):
                    score = 1
                elif clean_q and clean_q in fname_low:
                    score = 2
                elif tokens and all(tok in fname_low for tok in tokens):
                    score = 3
                elif tokens and any(tok in fname_low for tok in tokens):
                    score = 4
                if score is not None:
                    candidates.append(((score, -st.st_mtime), {
                        "path": rp, "name": fp.name, "size_bytes": st.st_size, "mtime": st.st_mtime,
                    }))

    candidates.sort(key=lambda pair: pair[0])
    return [c[1] for c in candidates[:limit]]


def capture_screenshot(save_dir: Optional[Path] = None, delay_sec: float = 0.0) -> Dict[str, Any]:
    """Capture the current desktop screen to a PNG file (uses PIL or built-in Windows Forms)."""
    if delay_sec > 0:
        time.sleep(min(delay_sec, 5.0))

    out_dir = Path(save_dir) if save_dir else (JARVIS_DIR / "uploads" / "screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"screenshot_{ts}.png"

    # Attempt 1: Pillow ImageGrab (fast, native)
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(all_screens=False)
        img.save(str(out_path), "PNG")
        if out_path.exists() and out_path.stat().st_size > 0:
            return {"ok": True, "path": str(out_path.resolve()), "name": out_path.name, "method": "PIL"}
    except Exception:
        pass

    # Attempt 2: Pure Windows PowerShell System.Windows.Forms + System.Drawing (zero pip deps!)
    if IS_WINDOWS:
        escaped = str(out_path).replace("'", "''")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
            "$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height); "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); "
            f"$bmp.Save('{escaped}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose()"
        )
        try:
            r = subprocess.run(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=10,
            )
            if out_path.exists() and out_path.stat().st_size > 0:
                return {"ok": True, "path": str(out_path.resolve()), "name": out_path.name, "method": "winforms"}
            return {"ok": False, "error": f"Screenshot failed: {(r.stderr or r.stdout).strip()[:200]}"}
        except Exception as e:
            return {"ok": False, "error": f"Screenshot error: {e}"}

    return {"ok": False, "error": "Screenshot capture requires Pillow or Windows."}


# ---------------------------------------------------------------------------
# Win32 Clipboard (Text + CF_HDROP Files) & Window Automation Helpers
# ---------------------------------------------------------------------------

def _open_uri(uri: str) -> None:
    """Open whatsapp:// URI via ShellExecute (os.startfile) so '&text=' is NEVER split by cmd.exe."""
    if hasattr(os, "startfile"):
        os.startfile(uri)
    else:
        subprocess.Popen(["explorer.exe", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _build_hdrop_bytes(file_paths: List[str]) -> bytes:
    """Build Win32 DROPFILES (CF_HDROP) binary payload for one or more Unicode file paths."""
    # typedef struct _DROPFILES { DWORD pFiles; POINT pt(x,y); BOOL fNC; BOOL fWide; } -> 20 bytes
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    body = b"".join(os.path.abspath(p).encode("utf-16-le") + b"\x00\x00" for p in file_paths) + b"\x00\x00"
    return header + body


def _win32_set_clipboard_files(file_paths: List[str]) -> bool:
    """Put file path(s) onto Windows clipboard as CF_HDROP (same as Ctrl+C in File Explorer)."""
    abs_paths = [str(Path(p).resolve()) for p in file_paths if Path(p).exists()]
    if not abs_paths:
        return False

    # Attempt 1: Native Win32 ctypes CF_HDROP (instant)
    try:
        import ctypes
        from ctypes import wintypes

        CF_HDROP = 15
        GMEM_MOVEABLE = 0x0002
        GMEM_ZEROINIT = 0x0040
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        payload = _build_hdrop_bytes(abs_paths)
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
                if h_mem:
                    ptr = kernel32.GlobalLock(h_mem)
                    if ptr:
                        try:
                            ctypes.memmove(ptr, payload, len(payload))
                        finally:
                            kernel32.GlobalUnlock(h_mem)
                        if user32.SetClipboardData(CF_HDROP, h_mem):
                            return True
            finally:
                user32.CloseClipboard()
    except Exception:
        pass

    # Attempt 2: PowerShell System.Windows.Forms.Clipboard.SetFileDropList fallback
    try:
        adds = "; ".join(f"$sc.Add('{p.replace(chr(39), chr(39)*2)}') | Out-Null" for p in abs_paths)
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$sc = New-Object System.Collections.Specialized.StringCollection; "
            f"{adds}; "
            "[System.Windows.Forms.Clipboard]::SetFileDropList($sc)"
        )
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            capture_output=True, timeout=6,
        )
        return r.returncode == 0
    except Exception:
        return False


def _win32_set_clipboard_unicode(text: str) -> bool:
    try:
        import ctypes
        from ctypes import wintypes

        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        data = text.encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(h_mem)
            user32.SetClipboardData(CF_UNICODETEXT, h_mem)
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                input=text.encode("utf-8"), timeout=3, check=False,
            )
            return True
        except Exception:
            return False


def _win32_find_whatsapp_hwnd(wait_sec: float = 8.0) -> Tuple[int, Tuple[int, int, int, int]]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    deadline = time.time() + wait_sec
    while time.time() < deadline:
        found: List[Tuple[int, Tuple[int, int, int, int]]] = []

        def _cb(hwnd, _lp):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if "whatsapp" in buf.value.strip().lower():
                r = RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                    if (r.right - r.left) >= 300 and (r.bottom - r.top) >= 250:
                        found.append((int(hwnd), (r.left, r.top, r.right, r.bottom)))
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if found:
            found.sort(key=lambda item: (item[1][2] - item[1][0]) * (item[1][3] - item[1][1]), reverse=True)
            return found[0]
        time.sleep(0.35)
    return 0, (0, 0, 0, 0)


def _win32_focus_window(hwnd: int) -> None:
    import ctypes
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 0x0002, 0)
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)


def _win32_click(x: int, y: int) -> None:
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.06)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.04)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def _win32_key_combo(vk_mod: Optional[int], vk_key: int) -> None:
    import ctypes
    user32 = ctypes.windll.user32
    if vk_mod is not None:
        user32.keybd_event(vk_mod, 0, 0, 0)
        time.sleep(0.03)
    user32.keybd_event(vk_key, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk_key, 0, 0x0002, 0)
    if vk_mod is not None:
        time.sleep(0.03)
        user32.keybd_event(vk_mod, 0, 0x0002, 0)


def _try_uia_focus_composer() -> bool:
    try:
        from pywinauto import Desktop
        wins = Desktop(backend="uia").windows(title_re=".*WhatsApp.*")
        for w in wins:
            if not w.is_visible():
                continue
            try:
                w.set_focus()
            except Exception:
                pass
            edits = w.descendants(control_type="Edit")
            best = None
            for ed in edits:
                name = (ed.window_text() or "").strip().lower()
                if any(k in name for k in ("type a message", "message", "compose")):
                    best = ed
                    break
            if best is None and edits:
                try:
                    best = max(edits, key=lambda e: e.rectangle().bottom)
                except Exception:
                    best = edits[-1]
            if best is not None:
                best.click_input()
                return True
    except Exception:
        pass
    return False


def _try_uia_click_send(wait_sec: float = 2.0) -> bool:
    try:
        from pywinauto import Desktop
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            wins = Desktop(backend="uia").windows(title_re=".*WhatsApp.*")
            for w in wins:
                if not w.is_visible():
                    continue
                for btn in w.descendants(control_type="Button"):
                    bname = (btn.window_text() or "").strip().lower()
                    if bname in ("send", "send message"):
                        btn.click_input()
                        return True
            time.sleep(0.3)
    except Exception:
        pass
    return False


def _win32_enum_child_windows(hwnd: int) -> List[Tuple[int, str]]:
    """Return list of (child_hwnd, class_name) for all descendant child windows of hwnd."""
    if not IS_WINDOWS or not hwnd:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        children: List[Tuple[int, str]] = []

        def _cb(ch, _lp):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(ch, buf, 256)
            children.append((int(ch), buf.value))
            return True

        user32.EnumChildWindows(int(hwnd), WNDENUMPROC(_cb), 0)
        return children
    except Exception:
        return []


def _win32_wake_webview_uia(hwnd: int) -> List[Tuple[int, str]]:
    """Wake Chromium/WebView2 & WinUI 3 accessibility trees via WM_GETOBJECT."""
    children = _win32_enum_child_windows(hwnd)
    if not IS_WINDOWS or not hwnd:
        return children
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        WM_GETOBJECT = 0x003D
        SMTO_ABORTIFHUNG = 0x0002
        res_ptr = ctypes.c_size_t(0)

        targets = [int(hwnd)] + [
            ch for ch, cls in children
            if any(k in cls.lower() for k in ("chrome", "render", "corewindow", "webview", "bridge", "xaml", "input"))
        ]
        for th in targets[:12]:
            for obj_id in (-25, -4):
                try:
                    user32.SendMessageTimeoutW(
                        wintypes.HWND(th), WM_GETOBJECT, 0, ctypes.c_ssize_t(obj_id),
                        SMTO_ABORTIFHUNG, 400, ctypes.byref(res_ptr),
                    )
                except Exception:
                    pass
    except Exception:
        pass
    return children


def _uia3_scan_whatsapp(
    hwnd: int,
    child_hwnds: Optional[List[int]] = None,
    probe_header: bool = True,
    popup_anchor: Optional[Tuple[int, int]] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Scan WhatsApp using native Windows 11 UIA3 (IUIAutomation COM via pywinauto/comtypes),
    which crosses WinUI 3 DesktopChildSiteBridge & WebView2 (Chrome_WidgetWin_0) boundaries."""
    if not IS_WINDOWS or not hwnd:
        return [], "not_windows"

    iuia = None
    try:
        from pywinauto.uia_defines import IUIA
        iuia = IUIA().iuia
    except Exception:
        try:
            import comtypes.client
            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            iuia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=uia_mod.IUIAutomation,
            )
        except Exception as e:
            return [], f"uia3_unavailable:{e}"

    try:
        from ctypes import wintypes

        root_main = iuia.ElementFromHandle(int(hwnd))
        if not root_main:
            return [], "uia3_no_root"
        wr = root_main.CurrentBoundingRectangle
        wl, wt, wri, wb = int(wr.left), int(wr.top), int(wr.right), int(wr.bottom)

        seen = set()
        out: List[Dict[str, Any]] = []

        def _add_el(el, src: str):
            if not el:
                return
            try:
                r = el.CurrentBoundingRectangle
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w <= 4 or h <= 4 or w > 480 or h > 180:
                    return
                cx = int((r.left + r.right) // 2)
                cy = int((r.top + r.bottom) // 2)
                nm = str(el.CurrentName or "").strip()
                ai = str(el.CurrentAutomationId or "").strip()
                hlp = str(el.CurrentHelpText or "").strip()
                key = (nm, ai, cx, cy)
                if key in seen:
                    return
                seen.add(key)
                out.append({
                    "name": nm,
                    "aid": ai,
                    "help": hlp,
                    "ct": str(el.CurrentControlType),
                    "src": src,
                    "x": cx, "y": cy,
                    "l": int(r.left), "t": int(r.top), "r": int(r.right), "b": int(r.bottom),
                    "wl": wl, "wt": wt, "wr": wri, "wb": wb,
                })
            except Exception:
                pass

        ct_prop = 30003
        conds = [iuia.CreatePropertyCondition(ct_prop, cid) for cid in (50000, 50011, 50031, 50005)]
        cond = conds[0]
        for c in conds[1:]:
            cond = iuia.CreateOrCondition(cond, c)

        scan_handles = [int(hwnd)]
        for ch in (child_hwnds or []):
            if int(ch) not in scan_handles:
                scan_handles.append(int(ch))

        for h in scan_handles[:8]:
            try:
                ae = iuia.ElementFromHandle(int(h))
                if not ae:
                    continue
                arr = ae.FindAll(4, cond)
                if arr:
                    for i in range(min(arr.Length, 400)):
                        _add_el(arr.GetElement(i), "uia3_tree")
            except Exception:
                continue

        walker = iuia.ControlViewWalker

        def _probe_pt(px: int, py: int, tag: str):
            try:
                pt = wintypes.POINT(int(px), int(py))
                el = iuia.ElementFromPoint(pt)
                for _d in range(5):
                    if not el:
                        break
                    _add_el(el, tag)
                    el = walker.GetParentElement(el)
            except Exception:
                pass

        if popup_anchor:
            ax, ay = int(popup_anchor[0]), int(popup_anchor[1])
            for dy in range(22, 240, 26):
                _probe_pt(ax, ay + dy, "uia3_popup")
                _probe_pt(ax - 55, ay + dy, "uia3_popup")
                _probe_pt(ax + 35, ay + dy, "uia3_popup")
        elif probe_header:
            for dy in (60, 76, 94, 114):
                for dx in range(24, 340, 24):
                    _probe_pt(wri - dx, wt + dy, "uia3_point")

        return out, "uia3"
    except Exception as e:
        return [], f"uia3_err:{e}"


def _ps_uia_header_buttons(
    hwnd: int,
    child_hwnds: Optional[List[int]] = None,
    probe_header: bool = True,
    popup_anchor: Optional[Tuple[int, int]] = None,
) -> List[Dict[str, Any]]:
    """Legacy .NET UIA2 fallback scanner."""
    if not IS_WINDOWS or not hwnd:
        return []
    scan_handles = [int(hwnd)] + [int(ch) for ch in (child_hwnds or []) if int(ch) != int(hwnd)]
    handles_csv = ",".join(str(h) for h in scan_handles[:8])
    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes\n"
        "$rootMain = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]" + str(int(hwnd)) + ")\n"
        "if (-not $rootMain) { Write-Output '[]'; exit 0 }\n"
        "$wr = $rootMain.Current.BoundingRectangle\n"
        "$wl = [int]$wr.Left; $wt = [int]$wr.Top; $wri = [int]$wr.Right; $wb = [int]$wr.Bottom\n"
        "$out = @()\n"
        "$cond = New-Object System.Windows.Automation.OrCondition(\n"
        "    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),\n"
        "    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuItem))\n"
        ")\n"
        "foreach ($h in @(" + handles_csv + ")) {\n"
        "    try {\n"
        "        $ae = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$h)\n"
        "        if (-not $ae) { continue }\n"
        "        $els = $ae.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)\n"
        "        for ($i = 0; $i -lt $els.Count; $i++) {\n"
        "            $c = $els.Item($i).Current; $r = $c.BoundingRectangle\n"
        "            if ([double]::IsInfinity($r.Width) -or $r.Width -le 4 -or $r.Width -gt 480) { continue }\n"
        "            $out += [PSCustomObject]@{ name=[string]$c.Name; aid=[string]$c.AutomationId; help=[string]$c.HelpText; src='uia2'; x=[int]($r.Left+$r.Width/2); y=[int]($r.Top+$r.Height/2); l=[int]$r.Left; t=[int]$r.Top; r=[int]$r.Right; b=[int]$r.Bottom; wl=$wl; wt=$wt; wr=$wri; wb=$wb }\n"
        "        }\n"
        "    } catch {}\n"
        "}\n"
        "if ($out.Count -eq 0) { Write-Output '[]' } else { $out | ConvertTo-Json -Compress -Depth 3 }\n"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True, text=True, timeout=8,
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return []
        data = json.loads(raw)
        return [data] if isinstance(data, dict) else (data if isinstance(data, list) else [])
    except Exception:
        return []


def _load_calibrated_call_coords() -> Dict[str, Any]:
    """Load optional 1-time calibrated top-right offsets from config/whatsapp_call_coords.json."""
    cfg = load_json_config("whatsapp_call_coords.json", {})
    return cfg if isinstance(cfg, dict) else {}


def _try_calibrated_click(hwnd: int, rect: Tuple[int, int, int, int], video: bool) -> Optional[dict]:
    """If the user ran 1-time call-button calibration, click the saved top-right offset directly."""
    cfg = _load_calibrated_call_coords()
    if not cfg:
        return None
    _wl, wt, wr, _wb = rect
    key = "video" if video else "voice"
    entry = cfg.get(key)
    if not isinstance(entry, dict):
        return None

    if "dx_from_right" in entry and "dy_from_top" in entry:
        _win32_focus_window(hwnd)
        time.sleep(0.10)
        if isinstance(cfg.get("dropdown"), dict) and entry.get("needs_dropdown"):
            dd = cfg["dropdown"]
            _win32_click(wr - int(dd["dx_from_right"]), wt + int(dd["dy_from_top"]))
            time.sleep(0.55)
        tx = wr - int(entry["dx_from_right"])
        ty = wt + int(entry["dy_from_top"])
        _win32_click(tx, ty)
        return {
            "ok": True,
            "clicked_button": f"calibrated_{key}",
            "method": "calibrated_coords",
            "coords": [tx, ty],
        }
    return None


def _score_call_button(btn: Dict[str, Any], video: bool, allow_popup: bool = False) -> int:
    name = (btn.get("name") or "").strip().lower()
    aid = (btn.get("aid") or "").strip().lower()
    hlp = (btn.get("help") or "").strip().lower()
    blob = f"{name} {aid} {hlp}".strip()
    if not blob:
        return 0

    if name in ("calls", "call history", "status", "chats", "settings", "close", "minimize", "maximize", "restore", "search"):
        return 0
    if any(bad in blob for bad in ("attach", "camera", "record", "voice message", "ptt", "mic", "mute", "sidebar", "nav", "tab", "close", "minimize", "maximize", "restore", "history", "missed", "filter")):
        return 0

    wl, wt, wr = btn.get("wl", 0), btn.get("wt", 0), btn.get("wr", 1200)
    ww = max(1, wr - wl)
    x, y = btn.get("x", 0), btn.get("y", 0)

    in_header = (y <= wt + 210) and (x >= wl + int(ww * 0.35))
    if y < wt + 38 and x > wr - 160:
        return 0
    if not in_header and not allow_popup:
        return 0
    if allow_popup and not (y <= wt + 420 and x >= wl + int(ww * 0.35)):
        return 0

    if video:
        if name in ("video call", "start video call", "make a video call") or "videocall" in aid or "video_call" in aid:
            return 100
        if "video call" in blob or ("video" in blob and "call" in blob):
            return 90
        if name in ("video", "start video") and (in_header or allow_popup):
            return 80
        return 0
    else:
        if name in ("voice call", "audio call", "start voice call", "start audio call", "make a voice call") or "audiocall" in aid or "voicecall" in aid or "voice_call" in aid or "audio_call" in aid:
            return 100
        if "voice call" in blob or "audio call" in blob or (("voice" in blob or "audio" in blob) and "call" in blob):
            return 90
        if name in ("voice", "audio") and (in_header or allow_popup):
            return 80
        return 0


def _score_generic_call_dropdown(btn: Dict[str, Any]) -> int:
    name = (btn.get("name") or "").strip().lower()
    aid = (btn.get("aid") or "").strip().lower()
    wl, wt, wr = btn.get("wl", 0), btn.get("wt", 0), btn.get("wr", 1200)
    ww = max(1, wr - wl)
    x, y = btn.get("x", 0), btn.get("y", 0)
    if y < wt + 38 and x > wr - 160:
        return 0
    if not (y <= wt + 210 and x >= wl + int(ww * 0.45)):
        return 0
    if name in ("call", "start call", "make a call", "call options", "call menu", "voice or video call") or aid in ("callbutton", "call_button", "call"):
        return 70
    if "call" in name and not any(b in name for b in ("calls", "history", "missed", "video", "voice", "audio")):
        return 60
    return 0


def _click_whatsapp_call_button(video: bool = False, wait_sec: float = 9.0, hwnd: int = 0) -> dict:
    """Click WhatsApp Voice/Video Call using:
    1) Saved calibrated top-right window offsets (instant, if configured)
    2) Native Windows 11 UIA3 (IUIAutomation COM) -- crosses WinUI 3 + WebView2 cleanly
    3) Legacy UIA2 fallback."""
    rect = (0, 0, 0, 0)
    if not hwnd:
        hwnd, rect = _win32_find_whatsapp_hwnd(wait_sec=5.0)
    else:
        _h, rect = _win32_find_whatsapp_hwnd(wait_sec=2.0)
    if not hwnd:
        return {"ok": False, "error": "Could not locate visible WhatsApp Desktop window."}

    cal_hit = _try_calibrated_click(hwnd, rect, video=video)
    if cal_hit:
        return cal_hit

    _win32_focus_window(hwnd)
    children = _win32_wake_webview_uia(hwnd)
    child_handles = [
        ch for ch, cls in children
        if any(k in cls.lower() for k in ("chrome", "render", "corewindow", "webview", "bridge", "xaml"))
    ]
    child_classes = sorted({cls for _ch, cls in children})[:10]
    time.sleep(0.45)

    deadline = time.time() + wait_sec
    last_header_labels: List[str] = []
    uia3_status = ""

    while time.time() < deadline:
        _win32_focus_window(hwnd)
        btns, uia3_status = _uia3_scan_whatsapp(hwnd, child_hwnds=child_handles, probe_header=True)
        method = "uia3"

        non_chrome = [b for b in btns if (b.get("name") or "").lower() not in ("minimize", "restore", "maximize", "close", "")]
        if not non_chrome:
            btns2 = _ps_uia_header_buttons(hwnd, child_hwnds=child_handles)
            if btns2:
                btns = btns + btns2
                method = "uia3+uia2"

        if btns:
            hdr = [
                f"{b.get('name') or '(no-name)'}[{b.get('aid') or ''}|{b.get('src') or ''}]@({b.get('x')},{b.get('y')})"
                for b in btns
                if b.get("y", 9999) <= b.get("wt", 0) + 210 and b.get("x", 0) >= b.get("wl", 0) + int(max(1, b.get("wr", 1200) - b.get("wl", 0)) * 0.40)
            ]
            if hdr:
                last_header_labels = hdr[:20]

            scored = [(_score_call_button(b, video=video, allow_popup=False), b) for b in btns]
            scored = [p for p in scored if p[0] > 0]
            if scored:
                scored.sort(key=lambda p: p[0], reverse=True)
                best = scored[0][1]
                _win32_focus_window(hwnd)
                time.sleep(0.08)
                _win32_click(best["x"], best["y"])
                return {
                    "ok": True,
                    "clicked_button": best.get("name") or best.get("aid") or ("Video call" if video else "Voice call"),
                    "method": f"{method}:{best.get('src', '')}",
                    "coords": [best["x"], best["y"]],
                }

            drops = [(_score_generic_call_dropdown(b), b) for b in btns]
            drops = [p for p in drops if p[0] > 0]
            if drops:
                drops.sort(key=lambda p: p[0], reverse=True)
                dd = drops[0][1]
                _win32_focus_window(hwnd)
                time.sleep(0.08)
                _win32_click(dd["x"], dd["y"])
                time.sleep(0.55)
                btns_pop, _st2 = _uia3_scan_whatsapp(
                    hwnd, child_hwnds=child_handles, probe_header=False, popup_anchor=(dd["x"], dd["b"]),
                )
                sub = [(_score_call_button(b, video=video, allow_popup=True), b) for b in btns_pop]
                sub = [p for p in sub if p[0] > 0]
                if sub:
                    sub.sort(key=lambda p: p[0], reverse=True)
                    best2 = sub[0][1]
                    _win32_click(best2["x"], best2["y"])
                    return {
                        "ok": True,
                        "clicked_button": f"{dd.get('name')} -> {best2.get('name') or best2.get('aid')}",
                        "method": f"{method}_dropdown",
                        "coords": [best2["x"], best2["y"]],
                    }
                if not video:
                    return {
                        "ok": True,
                        "clicked_button": dd.get("name") or "Call",
                        "method": f"{method}_single_call",
                        "coords": [dd["x"], dd["y"]],
                    }

        _win32_wake_webview_uia(hwnd)
        time.sleep(0.7)

    return {
        "ok": False,
        "error": "Chat opened in WhatsApp Desktop, but Call button was not found automatically.",
        "uia3_status": uia3_status,
        "child_classes_seen": child_classes,
        "header_buttons_seen": last_header_labels,
    }


def _open_chat_and_focus_composer(phone: str, uri: str) -> Tuple[bool, int, Tuple[int, int, int, int], bool]:
    """Open recipient chat in WhatsApp Desktop, focus window, and click composer."""
    _open_uri(uri)
    t0 = time.time()
    time.sleep(2.0)

    hwnd, rect = _win32_find_whatsapp_hwnd(wait_sec=8.0)
    if not hwnd:
        return False, 0, (0, 0, 0, 0), False

    if (time.time() - t0) > 3.0:
        time.sleep(1.3)

    _win32_focus_window(hwnd)
    time.sleep(0.35)

    focused_via_uia = _try_uia_focus_composer()
    if not focused_via_uia:
        left, top_y, right, bottom = rect
        w = right - left
        h = bottom - top_y
        click_x = left + int(w * 0.62)
        click_y = bottom - int(max(38, min(64, h * 0.055)))
        _win32_click(click_x, click_y)
    time.sleep(0.2)
    return True, hwnd, rect, focused_via_uia


# ---------------------------------------------------------------------------
# Public Actions: Call, Text Message, and Media/PDF/Video/Screenshot Sender
# ---------------------------------------------------------------------------

def place_call(contact_query: str, video: bool = False, dry_run: bool = True, db_path: Optional[Path] = None) -> dict:
    matches = search_contacts(contact_query, db_path=db_path)
    if not matches:
        return {"ok": False, "error": f"No contact matching '{contact_query}' found in aliases or jarvis_memory.db.", "matches": []}

    top = matches[0]
    uri = f"whatsapp://send?phone={top['phone']}"
    if dry_run:
        return {
            "ok": True, "dry_run": True,
            "action": "video_call" if video else "voice_call",
            "selected": top, "all_matches": matches, "deep_link": uri,
            "note": "Preview only. Click CALL on the contact you want.",
        }

    if not IS_WINDOWS:
        return {"ok": False, "error": "WhatsApp Desktop call automation requires Windows.", "selected": top}

    try:
        _open_uri(uri)
    except Exception as e:
        return {"ok": False, "error": f"Could not open WhatsApp deep link: {e}", "selected": top}

    t0 = time.time()
    time.sleep(2.1)
    hwnd, _rect = _win32_find_whatsapp_hwnd(wait_sec=8.0)
    if hwnd and (time.time() - t0) > 3.2:
        time.sleep(1.2)
    click_res = _click_whatsapp_call_button(video=video, wait_sec=10.0, hwnd=hwnd)
    return {"ok": click_res.get("ok", False), "selected": top, "deep_link": uri, **click_res}


def send_message(contact_query: str, message: str, auto_send: bool = True, dry_run: bool = False, db_path: Optional[Path] = None) -> dict:
    """Open WhatsApp Desktop via os.startfile, write message via Ctrl+A -> Ctrl+V, and press Enter."""
    msg = (message or "").strip()
    if not msg:
        return {"ok": False, "error": "Message text cannot be empty."}

    matches = search_contacts(contact_query, db_path=db_path)
    if not matches:
        return {"ok": False, "error": f"No contact matching '{contact_query}' found in aliases or jarvis_memory.db.", "matches": []}

    top = matches[0]
    uri = f"whatsapp://send?phone={top['phone']}&text={urllib.parse.quote(msg)}"
    if dry_run:
        return {"ok": True, "dry_run": True, "selected": top, "message": msg, "deep_link": uri}

    if not IS_WINDOWS:
        return {"ok": False, "error": "WhatsApp Desktop messaging requires Windows.", "selected": top}

    try:
        ok_win, _hwnd, _rect, uia = _open_chat_and_focus_composer(top["phone"], uri)
    except Exception as e:
        return {"ok": False, "error": f"Could not open WhatsApp deep link: {e}", "selected": top}

    if not ok_win:
        return {"ok": True, "sent": False, "mode": "uri_only", "selected": top, "message": msg, "note": "Opened WhatsApp, but could not locate window."}

    VK_CONTROL, VK_A, VK_V, VK_RETURN = 0x11, 0x41, 0x56, 0x0D
    if _win32_set_clipboard_unicode(msg):
        _win32_key_combo(VK_CONTROL, VK_A)
        time.sleep(0.08)
        _win32_key_combo(VK_CONTROL, VK_V)
        time.sleep(0.22)

    if not auto_send:
        return {"ok": True, "sent": False, "mode": "prefilled_draft", "selected": top, "message": msg, "note": "Message written in chat. Press Enter to send."}

    _win32_key_combo(None, VK_RETURN)
    time.sleep(0.15)
    return {"ok": True, "sent": True, "mode": "uia_paste_enter" if uia else "win32_paste_enter", "selected": top, "message": msg}



# ---------------------------------------------------------------------------
# Staged ("+ PICK FILE") Selection Persistence
# ---------------------------------------------------------------------------

def _staged_dir() -> Path:
    d = JARVIS_DIR / "uploads" / "staged"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _staged_meta_path() -> Path:
    return _staged_dir() / "latest.json"


def stage_file_bytes(filename: str, raw_bytes: bytes) -> Dict[str, Any]:
    """Save bytes uploaded from HUD '+ PICK FILE' and mark as the active staged file."""
    if not raw_bytes:
        return {"ok": False, "error": "Selected file is empty."}
    orig_name = Path(str(filename or "selected_file.bin")).name
    safe_name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", orig_name).strip() or "selected_file.bin"
    out_path = _staged_dir() / f"{int(time.time())}_{safe_name}"
    out_path.write_bytes(raw_bytes)
    return stage_file_path(str(out_path), display_name=orig_name)


def stage_file_path(file_path: str, display_name: str = "") -> Dict[str, Any]:
    """Mark an existing local file path as the active staged file."""
    p = Path(file_path).expanduser()
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"File not found: {file_path}"}
    rp = p.resolve()
    size_bytes = rp.stat().st_size
    meta = {
        "path": str(rp),
        "name": display_name or rp.name,
        "disk_name": rp.name,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "ts": time.time(),
    }
    import json as _json_st
    _staged_meta_path().write_text(_json_st.dumps(meta, indent=2), encoding="utf-8")
    return {"ok": True, "staged": meta}


def get_staged_file() -> Optional[Dict[str, Any]]:
    """Return currently staged file metadata if it still exists on disk."""
    mp = _staged_meta_path()
    if not mp.exists():
        return None
    try:
        import json as _json_st
        meta = _json_st.loads(mp.read_text(encoding="utf-8"))
        p = Path(meta.get("path") or "")
        if p.exists() and p.is_file():
            return meta
    except Exception:
        pass
    return None


def clear_staged_file() -> Dict[str, Any]:
    mp = _staged_meta_path()
    try:
        if mp.exists():
            mp.unlink()
    except Exception:
        pass
    return {"ok": True, "staged": None}


def send_media(
    contact_query: str,
    file_path: str = "",
    file_query: str = "",
    media_kind: str = "any",
    caption: str = "",
    take_screenshot: bool = False,
    use_staged: bool = False,
    auto_send: bool = True,
    dry_run: bool = False,
    db_path: Optional[Path] = None,
) -> dict:
    """Send a video, PDF, image, document, or live screenshot to a WhatsApp contact via CF_HDROP paste."""
    matches = search_contacts(contact_query, db_path=db_path)
    if not matches:
        return {"ok": False, "error": f"No contact matching '{contact_query}' found in aliases or jarvis_memory.db.", "matches": []}
    top = matches[0]

    # 1. Resolve target file (capture screenshot BEFORE opening WhatsApp so we capture what's on screen!)
    resolved_path: Optional[Path] = None
    if take_screenshot:
        cap = capture_screenshot()
        if not cap.get("ok"):
            return {"ok": False, "error": cap.get("error", "Screenshot capture failed"), "selected": top}
        resolved_path = Path(cap["path"])
        media_kind = "screenshot"
    elif use_staged:
        st = get_staged_file()
        if not st:
            return {
                "ok": False,
                "error": "No file is selected yet. Click '+ PICK FILE' first, then say or type 'send this to " + contact_query + " on whatsapp'.",
                "selected": top,
            }
        resolved_path = Path(st["path"]).resolve()
    elif file_path:
        p = Path(file_path).expanduser()
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": f"File not found: {file_path}", "selected": top}
        resolved_path = p.resolve()
    else:
        found = find_local_file(query=file_query, kind=media_kind)
        if not found:
            label = media_kind if media_kind != "any" else "file"
            return {
                "ok": False,
                "error": f"Could not find any matching {label} for '{file_query or 'latest'}' in Uploads, Clips, Downloads, Desktop, Documents, Videos, or Pictures.",
                "selected": top,
            }
        resolved_path = Path(found[0]["path"])

    size_bytes = resolved_path.stat().st_size
    size_mb = round(size_bytes / (1024 * 1024), 2)
    cap_text = (caption or "").strip()
    uri = f"whatsapp://send?phone={top['phone']}"

    if dry_run:
        return {
            "ok": True, "dry_run": True,
            "selected": top,
            "file_path": str(resolved_path),
            "file_name": resolved_path.name,
            "size_mb": size_mb,
            "media_kind": media_kind,
            "caption": cap_text,
        }

    if not IS_WINDOWS:
        return {"ok": False, "error": "WhatsApp Desktop media sending requires Windows.", "selected": top}

    # 2. Put file onto Windows clipboard as CF_HDROP before focusing chat
    if not _win32_set_clipboard_files([str(resolved_path)]):
        return {"ok": False, "error": f"Could not copy '{resolved_path.name}' to Windows clipboard.", "selected": top}

    # 3. Open chat & focus composer
    try:
        ok_win, _hwnd, _rect, uia = _open_chat_and_focus_composer(top["phone"], uri)
    except Exception as e:
        return {"ok": False, "error": f"Could not open WhatsApp chat: {e}", "selected": top}

    if not ok_win:
        return {
            "ok": False, "sent": False, "selected": top,
            "file_name": resolved_path.name,
            "error": "Opened WhatsApp deep link, but could not locate WhatsApp window to paste file.",
        }

    # 4. Paste file (Ctrl+V) -> WhatsApp opens the Attachment Preview Overlay
    VK_CONTROL, VK_V, VK_RETURN = 0x11, 0x56, 0x0D
    _win32_key_combo(VK_CONTROL, VK_V)

    # Wait for WhatsApp to decode/render the attachment preview (longer for videos / big files)
    is_vid = resolved_path.suffix.lower() in MEDIA_EXTS["video"]
    wait_preview = 2.6 if (is_vid or size_mb > 8.0) else 1.45
    time.sleep(wait_preview)

    # 5. Optional caption (WhatsApp focuses the "Add a caption" input automatically on preview open)
    if cap_text and _win32_set_clipboard_unicode(cap_text):
        _win32_key_combo(VK_CONTROL, VK_V)
        time.sleep(0.25)

    if not auto_send:
        return {
            "ok": True, "sent": False, "mode": "attachment_preview",
            "selected": top,
            "file_path": str(resolved_path),
            "file_name": resolved_path.name,
            "size_mb": size_mb,
            "media_kind": media_kind,
            "caption": cap_text,
            "note": f"Attached {resolved_path.name} ({size_mb} MB) in WhatsApp preview. Press Enter to send.",
        }

    # 6. Send attachment (UIA Send button first if available, else Enter key)
    sent_via_btn = _try_uia_click_send(wait_sec=1.5)
    if not sent_via_btn:
        _win32_key_combo(None, VK_RETURN)
        time.sleep(0.2)

    return {
        "ok": True,
        "sent": True,
        "mode": "uia_hdrop_send" if sent_via_btn else ("uia_hdrop_enter" if uia else "win32_hdrop_enter"),
        "selected": top,
        "file_path": str(resolved_path),
        "file_name": resolved_path.name,
        "size_mb": size_mb,
        "media_kind": media_kind,
        "caption": cap_text,
    }
