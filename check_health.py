"""One-command diagnostic check across all Jarvis Phase 1-4 modules, deps & ports."""
from __future__ import annotations

import importlib.util
import json
import socket
import urllib.request
from pathlib import Path

from jarvis_config import CONFIG_DIR, HUD_DIR, JARVIS_DIR, get_env


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _pkg_ok(mod_name: str) -> str:
    return "OK" if importlib.util.find_spec(mod_name) else "MISSING"


def main():
    print("=== JARVIS ALL-PHASES HEALTH CHECK ===")
    print(f"JARVIS_DIR: {JARVIS_DIR}")

    print("\n--- 1. Services & Ports ---")
    for label, port in (
        ("Open WebUI (primary local)", 3000),
        ("llama server (fallback)", 8080),
        ("jarvis_api.py (core)", 8095),
        ("jarvis_upgrades_server.py (P1-P4)", 8096),
        ("jarvis_bridge.py (WS)", 8765),
        ("OBS WebSocket (optional)", 4455),
    ):
        print(f"  {label:<38} :{port} -> {'ONLINE' if _port_open(port) else 'OFFLINE'}")

    print("\n--- 2. Python Packages ---")
    for phase, pkgs in (
        ("P1", ["websockets", "psutil", "pycaw", "comtypes", "pypdf", "openwakeword", "onnxruntime", "sounddevice"]),
        ("P2", ["google.genai", "anthropic", "googleapiclient", "google_auth_oauthlib"]),
        ("P3", ["pywinauto", "win32gui", "obsws_python"]),
    ):
        row = ", ".join(f"{p}={_pkg_ok(p)}" for p in pkgs)
        print(f"  [{phase}] {row}")

    print("\n--- 3. .env Keys (presence only) ---")
    for key in (
        "OPENWEBUI_API_KEY",
        "OPENWEBUI_MODEL",
        "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_ID",
        "OBS_PASSWORD", "YOUTUBE_CLIENT_SECRETS", "WHATSAPP_CLOUD_TOKEN",
    ):
        print(f"  {key:<28}: {'SET' if get_env(key) else '(not set)'}")

    print("\n--- 4. Files & Configs ---")
    for rel in (
        "hud/jarvis_hud.html",
        "hud/hologram_3d.html",
        "config/volume_presets.json",
        "config/macros.json",
        "jarvis_memory.db",
    ):
        p = JARVIS_DIR / rel
        print(f"  {rel:<32}: {'OK' if p.exists() else 'MISSING'}")

    if _port_open(8096):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8096/health", timeout=2) as r:
                print("\n--- 5. :8096 /health ---")
                print(" ", json.loads(r.read().decode("utf-8")))
        except Exception as e:
            print("  /health check failed:", e)


if __name__ == "__main__":
    main()
