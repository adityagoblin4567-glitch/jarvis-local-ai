import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime

import pystray
from PIL import Image, ImageDraw

JARVIS_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(JARVIS_DIR, "logs")
WATCHDOG_LOG = os.path.join(LOG_DIR, "watchdog.log")
START_WEB_PS1 = os.path.join(JARVIS_DIR, "start_jarvis_web.ps1")
HOLOGRAM_HTML = os.path.join(JARVIS_DIR, "hologram.html")

PORTS = {
    "llama": 8080,
    "api": 8095,
    "webui": 3000,
    "neo4j": 7687,
}


def log_watchdog(msg: str) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(WATCHDOG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{ts} | {msg}\n")
    except OSError:
        pass


def is_port_open(port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def get_status() -> dict[str, bool]:
    return {name: is_port_open(port) for name, port in PORTS.items()}


def make_icon_image(color_hex: str) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Dark circular badge
    draw.ellipse((4, 4, 60, 60), fill=(15, 23, 42, 255), outline=color_hex, width=5)
    # Inner arc ring + core dot
    draw.arc((14, 14, 50, 50), start=35, end=325, fill=color_hex, width=4)
    draw.ellipse((26, 26, 38, 38), fill=color_hex)
    return img


ICON_GREEN = make_icon_image("#10B981")
ICON_AMBER = make_icon_image("#F59E0B")
ICON_RED = make_icon_image("#EF4444")


def _pick_icon_and_title(st: dict[str, bool]) -> tuple[Image.Image, str]:
    core_up = st["llama"] and st["api"] and st["webui"]
    any_up = any(st.values())
    if core_up:
        neo = " + Neo4j" if st["neo4j"] else ""
        return ICON_GREEN, f"Jarvis Online (8080/8095/3000{neo})"
    if any_up:
        up_list = [f"{k}:{PORTS[k]}" for k, v in st.items() if v]
        return ICON_AMBER, f"Jarvis Warming Up ({', '.join(up_list)})"
    return ICON_RED, "Jarvis Offline (Right-click to start)"


def restart_open_webui() -> None:
    log_watchdog("Restarting Open WebUI on port 3000...")
    webui_dir = os.path.join(os.path.expanduser("~"), ".open-webui")
    webui_exe = os.path.join(os.path.expanduser("~"), ".local", "bin", "open-webui.exe")
    os.makedirs(webui_dir, exist_ok=True)
    ps_cmd = (
        "$env:DATA_DIR = '" + webui_dir + "'; "
        "$env:ENABLE_OLLAMA_API = 'false'; "
        "$env:ENABLE_VERSION_UPDATE_CHECK = 'false'; "
        "$env:RAG_EMBEDDING_MODEL_AUTO_UPDATE = 'false'; "
        "Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }; "
        "Start-Sleep -Milliseconds 600; "
        f"Start-Process '{webui_exe}' -WindowStyle Hidden -WorkingDirectory '{webui_dir}' "
        "-ArgumentList @('serve', '--host', '127.0.0.1', '--port', '3000') "
        f"-RedirectStandardOutput '{os.path.join(LOG_DIR, 'open_webui.out.log')}' "
        f"-RedirectStandardError '{os.path.join(LOG_DIR, 'open_webui.err.log')}'"
    )
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def restart_jarvis_api() -> None:
    log_watchdog("Restarting jarvis_api.py on port 8095...")
    ps_cmd = (
        "Get-NetTCPConnection -LocalPort 8095 -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }; "
        "Start-Sleep -Milliseconds 600; "
        f"Start-Process '{sys.executable}' -WindowStyle Hidden -WorkingDirectory '{JARVIS_DIR}' "
        f"-ArgumentList @('-u', '{os.path.join(JARVIS_DIR, 'jarvis_api.py')}') "
        f"-RedirectStandardOutput '{os.path.join(LOG_DIR, 'jarvis_api.out.log')}' "
        f"-RedirectStandardError '{os.path.join(LOG_DIR, 'jarvis_api.err.log')}'"
    )
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def start_all_services(auto_boot: bool = True) -> None:
    args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", START_WEB_PS1]
    if auto_boot:
        args.append("-AutoBoot")
    subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def stop_all_services() -> None:
    log_watchdog("Stopping all Jarvis background services from tray menu.")
    ps_cmd = (
        "foreach ($p in @(8095, 8080, 3000, 7687, 8765)) { "
        "Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def open_webui(icon=None, item=None) -> None:
    if not is_port_open(3000) or not is_port_open(8095):
        start_all_services(auto_boot=False)
    webbrowser.open("http://127.0.0.1:3000")


def open_hologram(icon=None, item=None) -> None:
    if os.path.exists(HOLOGRAM_HTML):
        webbrowser.open("file:///" + HOLOGRAM_HTML.replace("\\", "/"))
    elif icon is not None:
        try:
            icon.notify("Hologram HUD (#9) is next on our build list.", "Jarvis")
        except Exception:
            pass


def open_logs(icon=None, item=None) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    os.startfile(LOG_DIR)


def _status_label(label: str, port: int, up: bool, warmup_hint: str = "OFFLINE") -> str:
    state = "ONLINE" if up else warmup_hint
    return f"{label} (:{port}) ? {state}"


def build_menu() -> pystray.Menu:
    def _items():
        st = get_status()
        yield pystray.MenuItem(_status_label("MiniCPM-o 4.5", 8080, st["llama"], "LOADING/OFF"), None, enabled=False)
        yield pystray.MenuItem(_status_label("Jarvis API", 8095, st["api"]), None, enabled=False)
        yield pystray.MenuItem(_status_label("Open WebUI", 3000, st["webui"]), None, enabled=False)
        yield pystray.MenuItem(_status_label("Neo4j Graph", 7687, st["neo4j"], "STANDBY"), None, enabled=False)
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Open Jarvis Chat (WebUI)", open_webui, default=True)
        yield pystray.MenuItem("Launch Hologram HUD", open_hologram)
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Restart Open WebUI (:3000)", lambda icon, item: restart_open_webui())
        yield pystray.MenuItem("Restart Jarvis API (:8095)", lambda icon, item: restart_jarvis_api())
        yield pystray.MenuItem("Start / Recover All Services", lambda icon, item: start_all_services(auto_boot=True))
        yield pystray.MenuItem("Open Logs Folder", open_logs)
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Exit Tray (Keep Jarvis Running)", lambda icon, item: icon.stop())
        yield pystray.MenuItem(
            "Stop All Services & Exit",
            lambda icon, item: (stop_all_services(), icon.stop()),
        )

    return pystray.Menu(_items)


def _monitor_loop(icon: pystray.Icon, stop_evt: threading.Event) -> None:
    boot_ts = time.time()
    last_api_restart = 0.0
    last_webui_restart = 0.0
    while not stop_evt.is_set():
        st = get_status()
        img, title = _pick_icon_and_title(st)
        icon.icon = img
        icon.title = title

        # Watchdog: after 45s boot grace period, auto-recover jarvis_api.py (:8095) if it drops
        now = time.time()
        if (now - boot_ts) > 45 and not st["api"] and (now - last_api_restart) > 30:
            last_api_restart = now
            log_watchdog("Detected port 8095 down; triggering automatic recovery.")
            restart_jarvis_api()
        if (now - boot_ts) > 65 and not st["webui"] and (now - last_webui_restart) > 45:
            last_webui_restart = now
            log_watchdog("Detected port 3000 down; triggering automatic recovery.")
            restart_open_webui()

        stop_evt.wait(10.0)


def main() -> None:
    # Enforce single tray icon instance via Windows named mutex
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, True, "Global\\JarvisSystemTraySingletonMutex")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return

    stop_evt = threading.Event()
    st = get_status()
    init_icon, init_title = _pick_icon_and_title(st)
    icon = pystray.Icon("jarvis_tray", init_icon, init_title, menu=build_menu())

    t = threading.Thread(target=_monitor_loop, args=(icon, stop_evt), daemon=True)
    t.start()
    try:
        icon.run()
    finally:
        stop_evt.set()
        if mutex:
            kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
