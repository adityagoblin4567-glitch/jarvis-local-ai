import ctypes
import difflib
import os
import re
import shutil
import sqlite3
import subprocess
import textwrap
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

INDEX_DB = os.path.join(os.path.dirname(__file__), "file_index.db")
INDEX_TTL_SECONDS = 900  # auto-refresh index if older than 15 minutes
MAX_SCAN_DEPTH = 8

SKIP_DIRS = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    "$recycle.bin",
    "system volume information",
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "frida-env",
    "site-packages",
    "cache",
    "temp",
    "tmp",
    "recovery",
    "perflogs",
}

FOLDER_ALIASES = {
    "home": str(Path.home()),
    "user": str(Path.home()),
    "desktop": str(Path.home() / "Desktop"),
    "downloads": str(Path.home() / "Downloads"),
    "download": str(Path.home() / "Downloads"),
    "documents": str(Path.home() / "Documents"),
    "document": str(Path.home() / "Documents"),
    "pictures": str(Path.home() / "Pictures"),
    "videos": str(Path.home() / "Videos"),
    "music": str(Path.home() / "Music"),
    "jarvis": str(Path(__file__).resolve().parent),
    "c drive": "C:\\",
    "d drive": "D:\\",
    "e drive": "E:\\",
}

APP_ALIASES = {
    "notepad": ("notepad.exe", []),
    "calculator": ("calc.exe", []),
    "calc": ("calc.exe", []),
    "paint": ("mspaint.exe", []),
    "cmd": ("cmd.exe", []),
    "command prompt": ("cmd.exe", []),
    "powershell": ("powershell.exe", []),
    "terminal": ("wt.exe", []),
    "windows terminal": ("wt.exe", []),
    "explorer": ("explorer.exe", []),
    "file explorer": ("explorer.exe", []),
    "task manager": ("taskmgr.exe", []),
    "control panel": ("control.exe", []),
    "settings": ("ms-settings:", []),
    "camera": ("microsoft.windows.camera:", []),
    "snipping tool": ("ms-screenclip:", []),
    "screenshot": ("ms-screenclip:", []),
    "vscode": ("code", []),
    "vs code": ("code", []),
    "visual studio code": ("code", []),
    "chrome": ("chrome", []),
    "google chrome": ("chrome", []),
    "edge": ("msedge", []),
    "microsoft edge": ("msedge", []),
    "whatsapp": ("whatsapp:", []),
    "spotify": ("spotify:", []),
    "word": ("winword", []),
    "excel": ("excel", []),
    "powerpoint": ("powerpnt", []),
}


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _get_scan_roots() -> list[str]:
    roots = [str(Path.home())]
    for letter in ("D", "E", "F"):
        drive = f"{letter}:\\"
        if os.path.exists(drive):
            roots.append(drive)
    return roots


def _init_db(conn: sqlite3.Connection):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            name_lower TEXT NOT NULL,
            stem_lower TEXT NOT NULL,
            ext_lower TEXT NOT NULL,
            parent TEXT NOT NULL,
            full_path TEXT NOT NULL UNIQUE,
            size_bytes INTEGER NOT NULL,
            mtime REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_name ON files(name_lower)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext_lower)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


def rebuild_index(force: bool = False) -> tuple[int, float]:
    t0 = time.perf_counter()
    with sqlite3.connect(INDEX_DB) as conn:
        _init_db(conn)
        cur = conn.execute("SELECT COUNT(*) FROM files")
        existing_count = cur.fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key = 'last_indexed'").fetchone()
        last_ts = float(row[0]) if row else 0.0

        if not force and existing_count > 0 and (time.time() - last_ts) < INDEX_TTL_SECONDS:
            return existing_count, 0.0

        batch: list[tuple] = []
        seen_paths: set[str] = set()

        def _walk(dir_path: str, depth: int):
            if depth > MAX_SCAN_DEPTH:
                return
            try:
                with os.scandir(dir_path) as it:
                    for entry in it:
                        try:
                            ename = entry.name
                            elow = ename.lower()
                            if entry.is_dir(follow_symlinks=False):
                                if elow.startswith(".") and elow not in (".jarvis",):
                                    continue
                                if elow in SKIP_DIRS:
                                    continue
                                _walk(entry.path, depth + 1)
                            elif entry.is_file(follow_symlinks=False):
                                fpath = entry.path
                                if fpath in seen_paths:
                                    continue
                                seen_paths.add(fpath)
                                st = entry.stat(follow_symlinks=False)
                                stem, ext = os.path.splitext(ename)
                                batch.append(
                                    (
                                        ename,
                                        elow,
                                        stem.lower(),
                                        ext.lower(),
                                        os.path.dirname(fpath),
                                        fpath,
                                        st.st_size,
                                        st.st_mtime,
                                    )
                                )
                        except (PermissionError, OSError):
                            continue
            except (PermissionError, OSError):
                return

        for root in _get_scan_roots():
            _walk(root, 0)

        conn.execute("DELETE FROM files")
        conn.executemany(
            """
            INSERT OR IGNORE INTO files
            (name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            batch,
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('last_indexed', ?)",
            (str(time.time()),),
        )
        conn.commit()
        elapsed = time.perf_counter() - t0
        return len(batch), elapsed


def _subsequence_score(needle: str, haystack: str) -> float:
    if not needle or not haystack:
        return 0.0
    ni = 0
    first_hit = -1
    last_hit = -1
    for hi, ch in enumerate(haystack):
        if ch == needle[ni]:
            if first_hit == -1:
                first_hit = hi
            last_hit = hi
            ni += 1
            if ni == len(needle):
                span = max(1, last_hit - first_hit + 1)
                compactness = len(needle) / span
                return 0.45 + 0.35 * compactness
    return 0.0


def fuzzy_search_files(query: str, ext_filter: str = "", limit: int = 10) -> list[dict]:
    rebuild_index(force=False)

    q_raw = (query or "").strip().lower()
    ext = (ext_filter or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"

    # Extract inline extension if user wrote e.g. "report.pdf" or "notes pdf"
    if not ext:
        m_dot = re.search(r"\.([a-z0-9]{1,6})\b", q_raw)
        if m_dot:
            ext = f".{m_dot.group(1)}"
            q_raw = (q_raw[: m_dot.start()] + q_raw[m_dot.end() :]).strip()

    tokens = [t for t in re.split(r"[^a-z0-9]+", q_raw) if t]
    q_compact = "".join(tokens)

    with sqlite3.connect(INDEX_DB) as conn:
        _init_db(conn)
        rows = []
        if tokens:
            like_clauses = " AND ".join("name_lower LIKE ?" for _ in tokens)
            params = [f"%{t}%" for t in tokens]
            if ext:
                sql = f"SELECT name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime FROM files WHERE ext_lower = ? AND ({like_clauses}) LIMIT 400"
                rows = conn.execute(sql, [ext] + params).fetchall()
            else:
                sql = f"SELECT name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime FROM files WHERE {like_clauses} LIMIT 400"
                rows = conn.execute(sql, params).fetchall()

        # Broaden candidate pool if strict token substring returned few hits (handles typos)
        if len(rows) < 15:
            if ext:
                extra = conn.execute(
                    "SELECT name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime FROM files WHERE ext_lower = ? LIMIT 1500",
                    (ext,),
                ).fetchall()
            else:
                anchor = tokens[0][:2] if tokens and len(tokens[0]) >= 2 else ""
                if anchor:
                    extra = conn.execute(
                        "SELECT name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime FROM files WHERE name_lower LIKE ? LIMIT 1500",
                        (f"%{anchor}%",),
                    ).fetchall()
                else:
                    extra = conn.execute(
                        "SELECT name, name_lower, stem_lower, ext_lower, parent, full_path, size_bytes, mtime FROM files ORDER BY mtime DESC LIMIT 500"
                    ).fetchall()
            seen = {r[5] for r in rows}
            for r in extra:
                if r[5] not in seen:
                    rows.append(r)
                    seen.add(r[5])

    home_low = str(Path.home()).lower()
    priority_dirs = (
        os.path.join(home_low, "desktop"),
        os.path.join(home_low, "documents"),
        os.path.join(home_low, "downloads"),
        os.path.join(home_low, "jarvis"),
    )

    scored: list[dict] = []
    now_ts = time.time()

    for name, name_low, stem_low, ext_low, parent, full_path, size_bytes, mtime in rows:
        if ext and ext_low != ext:
            continue

        if not tokens and ext:
            score = 0.70
        elif q_raw == name_low or (q_compact and q_compact == stem_low):
            score = 1.00
        elif q_compact and stem_low.startswith(q_compact):
            score = 0.92
        elif tokens and all(t in name_low for t in tokens):
            coverage = min(1.0, sum(len(t) for t in tokens) / max(1, len(stem_low)))
            score = 0.78 + 0.14 * coverage
        else:
            seq = _subsequence_score(q_compact, stem_low)
            ratio = difflib.SequenceMatcher(None, q_compact, stem_low).ratio() if q_compact else 0.0
            score = max(seq, ratio * 0.85)

        if score < 0.42:
            continue

        parent_low = parent.lower()
        if any(parent_low.startswith(p) for p in priority_dirs):
            score += 0.04
        age_days = max(0.0, (now_ts - mtime) / 86400.0)
        if age_days < 7:
            score += 0.03

        scored.append(
            {
                "name": name,
                "path": full_path,
                "parent": parent,
                "ext": ext_low,
                "size_str": _human_size(size_bytes),
                "mod_str": datetime.fromtimestamp(mtime).strftime("%d %b %Y %I:%M %p"),
                "score": min(1.0, score),
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:limit]


def format_files_table(files: list[dict]) -> str:
    w_num, w_name, w_dir, w_mod, w_size = 2, 28, 30, 18, 9
    sep = f"+-{'-' * w_num}-+-{'-' * w_name}-+-{'-' * w_dir}-+-{'-' * w_mod}-+-{'-' * w_size}-+"
    header = (
        f"| {'#':<{w_num}} | {'File Name':<{w_name}} | {'Folder':<{w_dir}} | "
        f"{'Modified':<{w_mod}} | {'Size':<{w_size}} |"
    )
    out = [sep, header, sep]
    home_str = str(Path.home())

    for idx, f in enumerate(files, 1):
        folder_disp = f["parent"]
        if folder_disp.lower().startswith(home_str.lower()):
            folder_disp = "~" + folder_disp[len(home_str) :]

        name_lines = textwrap.wrap(f["name"], width=w_name) or [f["name"][:w_name]]
        dir_lines = textwrap.wrap(folder_disp, width=w_dir) or [folder_disp[:w_dir]]
        height = max(len(name_lines), len(dir_lines))

        for r in range(height):
            c_num = str(idx) if r == 0 else ""
            c_name = name_lines[r] if r < len(name_lines) else ""
            c_dir = dir_lines[r] if r < len(dir_lines) else ""
            c_mod = f["mod_str"] if r == 0 else ""
            c_size = f["size_str"] if r == 0 else ""
            out.append(
                f"| {c_num:<{w_num}} | {c_name:<{w_name}} | {c_dir:<{w_dir}} | "
                f"{c_mod:<{w_mod}} | {c_size:<{w_size}} |"
            )

    out.append(sep)
    return "\n".join(out)


def open_file_or_folder(path: str) -> str:
    if not os.path.exists(path):
        return f"Path no longer exists: {path}"
    os.startfile(path)
    return f"Opened: {path}"


def reveal_in_explorer(path: str) -> str:
    norm = os.path.normpath(path)
    if not os.path.exists(norm):
        return f"Path no longer exists: {norm}"
    subprocess.Popen(["explorer", f"/select,{norm}"])
    return f"Opened folder highlighting: {os.path.basename(norm)}"


def copy_path_to_clipboard(path: str) -> str:
    subprocess.run(["clip"], input=path, text=True, check=True)
    return f"Copied to clipboard: {path}"


def _find_start_menu_shortcut(query: str) -> str | None:
    q = query.strip().lower()
    if not q:
        return None
    menu_dirs = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
    ]
    best_path = None
    best_score = 0.0
    for base in menu_dirs:
        if not os.path.isdir(base):
            continue
        for root, _, filenames in os.walk(base):
            for fn in filenames:
                if not fn.lower().endswith(".lnk"):
                    continue
                stem = os.path.splitext(fn)[0].lower()
                if "uninstall" in stem:
                    continue
                if q == stem:
                    return os.path.join(root, fn)
                score = difflib.SequenceMatcher(None, q, stem).ratio()
                if q in stem:
                    score = max(score, 0.85)
                if score > best_score:
                    best_score = score
                    best_path = os.path.join(root, fn)
    return best_path if best_score >= 0.62 else None


_START_APPS_CACHE: list[dict] | None = None


def _get_all_start_apps(force: bool = False) -> list[dict]:
    global _START_APPS_CACHE
    if _START_APPS_CACHE is not None and not force:
        return _START_APPS_CACHE
    try:
        ps_cmd = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return []
        import json as _json
        parsed = _json.loads(raw)
        if isinstance(parsed, dict):
            parsed = [parsed]
        _START_APPS_CACHE = [
            {"name": (item.get("Name") or "").strip(), "appid": (item.get("AppID") or "").strip()}
            for item in parsed
            if item.get("Name") and item.get("AppID")
        ]
        return _START_APPS_CACHE
    except Exception:
        return []


def _find_start_app_id(query: str) -> tuple[str, str] | None:
    q = query.strip().lower()
    if not q:
        return None
    best_pair = None
    best_score = 0.0
    for item in _get_all_start_apps():
        name = item["name"]
        nlow = name.lower()
        if "uninstall" in nlow or "help" == nlow:
            continue
        if q == nlow:
            return name, item["appid"]
        if nlow.startswith(q):
            score = 0.94
        elif q in nlow:
            score = 0.88
        else:
            score = difflib.SequenceMatcher(None, q, nlow).ratio()
        if score > best_score:
            best_score = score
            best_pair = (name, item["appid"])
    return best_pair if best_score >= 0.65 else None


def launch_app_or_folder(target: str) -> str:
    raw = (target or "").strip().strip('"').strip("'")
    low = raw.lower()
    if not low:
        return "Tell me which app or folder to open."

    if os.path.exists(raw):
        os.startfile(raw)
        return f"Opened {raw}."

    if low in FOLDER_ALIASES:
        folder = FOLDER_ALIASES[low]
        if os.path.exists(folder):
            os.startfile(folder)
            return f"Opened folder: {folder}"
        return f"Folder not found on this PC: {folder}"

    if low in APP_ALIASES:
        cmd, args = APP_ALIASES[low]
        try:
            if cmd.endswith(":"):
                os.startfile(cmd)
            else:
                exe = shutil.which(cmd) or cmd
                subprocess.Popen([exe] + args, shell=False)
            return f"Launched {raw}."
        except Exception as e:
            return f"Could not launch {raw}: {e}"

    # Match any installed Win32 or Microsoft Store app via shell:AppsFolder
    app_hit = _find_start_app_id(low)
    if app_hit:
        app_name, app_id = app_hit
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], shell=False)
        return f"Launched {app_name}."

    shortcut = _find_start_menu_shortcut(low)
    if shortcut:
        os.startfile(shortcut)
        return f"Launched {os.path.splitext(os.path.basename(shortcut))[0]}."

    exe_found = shutil.which(low)
    if exe_found:
        subprocess.Popen([exe_found], shell=False)
        return f"Launched {os.path.basename(exe_found)}."

    # Fallback: check portable .exe / .lnk files in Downloads, Desktop, and drives
    matches = fuzzy_search_files(raw, limit=10)
    exe_matches = [m for m in matches if m["ext"] in (".exe", ".lnk", ".bat", ".cmd") and m["score"] >= 0.72]
    if exe_matches:
        os.startfile(exe_matches[0]["path"])
        return f"Launched {exe_matches[0]['name']} ({exe_matches[0]['parent']})."

    if matches and matches[0]["score"] >= 0.85:
        os.startfile(matches[0]["path"])
        return f"Opened top match: {matches[0]['path']}"

    return f"Couldn't find an app or folder matching '{raw}'."


def close_app(target: str) -> str:
    low = (target or "").strip().lower()
    proc_map = {
        "notepad": "notepad.exe",
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "edge": "msedge.exe",
        "calculator": "CalculatorApp.exe",
        "calc": "CalculatorApp.exe",
        "paint": "mspaint.exe",
        "vscode": "Code.exe",
        "vs code": "Code.exe",
        "spotify": "Spotify.exe",
        "whatsapp": "WhatsApp.Root.exe",
        "word": "WINWORD.EXE",
        "excel": "EXCEL.EXE",
        "powerpoint": "POWERPNT.EXE",
    }
    proc = proc_map.get(low) or (low if low.endswith(".exe") else f"{low}.exe")
    res = subprocess.run(["taskkill", "/IM", proc, "/F"], capture_output=True, text=True)
    if res.returncode == 0:
        return f"Closed {proc}."
    return f"No running process found for '{target}' ({proc})."


def _tap_vk(vk_code: int, times: int = 1):
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(max(1, times)):
        user32.keybd_event(vk_code, 0, 0, 0)
        time.sleep(0.015)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def get_system_status() -> str:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("sullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("SystemStatusFlag", ctypes.c_byte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    mem = MEMORYSTATUSEX()
    mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
    total_gb = mem.ullTotalPhys / (1024 ** 3)
    used_gb = (mem.ullTotalPhys - mem.ullAvailPhys) / (1024 ** 3)

    disk_lines = []
    for letter in ("C", "D", "E"):
        drive = f"{letter}:\\"
        if os.path.exists(drive):
            total, used, free = shutil.disk_usage(drive)
            disk_lines.append(f"{letter}: {free / (1024 ** 3):.1f} GB free / {total / (1024 ** 3):.0f} GB")

    pwr = SYSTEM_POWER_STATUS()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(pwr))
    if pwr.BatteryLifePercent <= 100:
        plug = "Plugged in" if pwr.ACLineStatus == 1 else "On battery"
        bat_str = f"{pwr.BatteryLifePercent}% ({plug})"
    else:
        bat_str = "Desktop / AC"

    return (
        f"System Status:\n"
        f"  RAM:     {used_gb:.1f} GB / {total_gb:.1f} GB ({mem.dwMemoryLoad}% used)\n"
        f"  Storage: {' | '.join(disk_lines)}\n"
        f"  Power:   {bat_str}"
    )


def run_system_action(action: str, value: int | None = None) -> str:
    act = (action or "").strip().lower()
    VK_VOLUME_MUTE = 0xAD
    VK_VOLUME_DOWN = 0xAE
    VK_VOLUME_UP = 0xAF
    VK_MEDIA_NEXT_TRACK = 0xB0
    VK_MEDIA_PREV_TRACK = 0xB1
    VK_MEDIA_STOP = 0xB2
    VK_MEDIA_PLAY_PAUSE = 0xB3

    if act == "volume_mute":
        _tap_vk(VK_VOLUME_MUTE, 1)
        return "Toggled mute."
    if act == "volume_up":
        steps = max(1, min(25, (value // 2) if value else 5))
        _tap_vk(VK_VOLUME_UP, steps)
        return f"Increased volume (~{steps * 2}%)."
    if act == "volume_down":
        steps = max(1, min(25, (value // 2) if value else 5))
        _tap_vk(VK_VOLUME_DOWN, steps)
        return f"Decreased volume (~{steps * 2}%)."
    if act == "volume_set" and value is not None:
        pct = max(0, min(100, int(value)))
        _tap_vk(VK_VOLUME_DOWN, 50)
        if pct > 0:
            _tap_vk(VK_VOLUME_UP, round(pct / 2))
        return f"Set system volume to ~{pct}%."
    if act == "media_play_pause":
        _tap_vk(VK_MEDIA_PLAY_PAUSE, 1)
        return "Toggled media play/pause."
    if act == "media_next":
        _tap_vk(VK_MEDIA_NEXT_TRACK, 1)
        return "Skipped to next track."
    if act == "media_prev":
        _tap_vk(VK_MEDIA_PREV_TRACK, 1)
        return "Went to previous track."
    if act == "media_stop":
        _tap_vk(VK_MEDIA_STOP, 1)
        return "Stopped media playback."
    if act == "lock_screen":
        ctypes.windll.user32.LockWorkStation()
        return "Locked Windows screen."
    if act == "screen_off":
        ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        return "Turned off display."
    if act == "screenshot":
        os.startfile("ms-screenclip:")
        return "Opened Windows Snipping overlay."
    if act == "system_status":
        return get_system_status()

    return f"Unknown system action: {act}"
