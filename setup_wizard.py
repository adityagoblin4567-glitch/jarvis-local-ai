#!/usr/bin/env python3
"""Interactive first-run setup wizard for Jarvis Local AI.

Uses only the Python standard library so anyone can run it right after cloning:
    python setup_wizard.py              # interactive wizard
    python setup_wizard.py --check      # verify prerequisites without changing files
    python setup_wizard.py --mode demo  # preview demo instructions
"""
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
ENV_EXAMPLE = ROOT / ".env.example"
ENV_FILE = ROOT / ".env"
CONFIG_DIR = ROOT / "config"
TOKEN_FILE = CONFIG_DIR / "api_token.txt"

OPTIONAL_EXTRAS = {
    "cloud": ("Gemini & Claude SDKs (recommended if using API keys)", ["google-genai", "anthropic"]),
    "windows": ("Windows audio, brightness & window automation", ["pycaw", "comtypes", "pywinauto", "pywin32"]),
    "obs": ("OBS Studio recording control", ["obsws-python"]),
    "voice": ("Offline wake-word detection ('Jarvis')", ["openwakeword", "onnxruntime", "sounddevice"]),
    "pdf": ("Enhanced PDF table/layout parsing", ["pymupdf", "pdfplumber"]),
}


def parse_env_lines(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k:
            values[k] = v.strip()
    return values


def merge_env_text(base_text: str, updates: Dict[str, str], overwrite_existing: bool = False) -> str:
    """Merge updates into a .env file while preserving comments and untouched secrets."""
    lines = base_text.splitlines()
    seen: set[str] = set()
    out: List[str] = []

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out.append(raw)
            continue
        key, current = raw.split("=", 1)
        k = key.strip()
        cur_val = current.strip()
        if k in updates:
            seen.add(k)
            if overwrite_existing or not cur_val:
                out.append(f"{k}={updates[k]}")
            else:
                out.append(raw)
        else:
            out.append(raw)

    remaining = [k for k in updates if k not in seen]
    if remaining:
        if out and out[-1].strip():
            out.append("")
        out.append("# Added by setup_wizard.py")
        for k in remaining:
            out.append(f"{k}={updates[k]}")

    return "\n".join(out) + "\n"


def ensure_api_token(token_file: Path = TOKEN_FILE) -> tuple[str, bool]:
    """Ensure config/api_token.txt exists; returns (token, created_new)."""
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if token_file.exists():
        existing = token_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing, False
    token = secrets.token_urlsafe(32)
    token_file.write_text(token, encoding="utf-8")
    return token, True


def check_environment() -> dict:
    """Inspect local setup without modifying any files."""
    py_ok = sys.version_info >= (3, 11)
    venv_py = ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    return {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "python_ok": py_ok,
        "platform": sys.platform,
        "venv_exists": venv_py.exists(),
        "venv_python": str(venv_py),
        "env_exists": ENV_FILE.exists(),
        "token_exists": TOKEN_FILE.exists() and bool(TOKEN_FILE.read_text(encoding="utf-8").strip()),
        "ollama_installed": shutil.which("ollama") is not None,
        "uv_installed": shutil.which("uv") is not None or shutil.which("uvx") is not None,
        "ffmpeg_installed": shutil.which("ffmpeg") is not None,
    }


def build_brain_env(mode: str, ollama_model: str = "llama3.2", gemini_key: str = "", claude_key: str = "") -> Dict[str, str]:
    """Return .env updates for the selected AI backend mode."""
    updates: Dict[str, str] = {
        "CONFIRM_WHATSAPP": "true",
        "CONFIRM_EMAIL": "true",
        "CONFIRM_CALENDAR": "true",
        "JARVIS_AUTO_SEND_WHATSAPP": "false",
        "JARVIS_AUTO_CALL_WHATSAPP": "false",
    }
    if mode == "ollama":
        updates["LLAMA_API_BASE"] = "http://127.0.0.1:11434"
        updates["LLAMA_MODEL"] = ollama_model.strip() or "llama3.2"
        updates["LLM_URL"] = "http://127.0.0.1:11434/v1"
    elif mode == "llama":
        updates["LLAMA_API_BASE"] = "http://127.0.0.1:8080"
        updates["LLAMA_MODEL"] = "local"
        updates["LLM_URL"] = "http://127.0.0.1:8080/v1"
    elif mode == "cloud":
        if gemini_key.strip():
            updates["GEMINI_API_KEY"] = gemini_key.strip()
        if claude_key.strip():
            updates["ANTHROPIC_API_KEY"] = claude_key.strip()
    return updates


def _prompt(msg: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{msg}{suffix}: ").strip()
    except EOFError:
        return default
    return val or default


def _yes_no(msg: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = _prompt(f"{msg} ({hint})", "y" if default else "n").lower()
    return raw in ("y", "yes", "1", "true")


def _print_check(status: dict) -> None:
    def mark(ok: bool) -> str:
        return "OK" if ok else "MISSING"

    print("\n=== Jarvis Local AI Environment Check ===")
    print(f"  Python 3.11+     : {status['python_version']} [{mark(status['python_ok'])}]")
    print(f"  .venv            : {mark(status['venv_exists'])}")
    print(f"  .env             : {mark(status['env_exists'])}")
    print(f"  API token file   : {mark(status['token_exists'])}")
    print(f"  Ollama (optional): {mark(status['ollama_installed'])}")
    print(f"  uv/uvx (optional): {mark(status['uv_installed'])}")
    print(f"  ffmpeg (optional): {mark(status['ffmpeg_installed'])}")
    print()


def _create_venv_and_install(packages: List[str]) -> Optional[Path]:
    venv_dir = ROOT / ".venv"
    venv_py = venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    if not venv_py.exists():
        print("\nCreating virtual environment at .venv ...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    print("\nInstalling core dependencies from requirements.txt ...")
    subprocess.run([str(venv_py), "-m", "pip", "install", "--upgrade", "pip"], check=True)
    subprocess.run([str(venv_py), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")], check=True)
    if packages:
        print(f"\nInstalling optional packages: {', '.join(packages)} ...")
        subprocess.run([str(venv_py), "-m", "pip", "install", *packages], check=True)
    return venv_py


def run_interactive() -> int:
    status = check_environment()
    _print_check(status)

    if not status["python_ok"]:
        print("Please install Python 3.11+ before continuing: https://www.python.org/downloads/")
        return 1

    print("How do you want to run Jarvis?")
    print("  1) Demo mode only     (zero setup — preview HUD with sample data)")
    print("  2) Ollama (local)     (easiest local LLM: ollama pull llama3.2)")
    print("  3) Cloud API keys     (no GPU needed — paste Gemini and/or Claude key)")
    print("  4) llama.cpp (local)  (power-user MiniCPM-o 4.5 on :8080)")
    choice = _prompt("Choose 1, 2, 3, or 4", "1")

    mode_map = {"1": "demo", "2": "ollama", "3": "cloud", "4": "llama"}
    mode = mode_map.get(choice, "demo")

    if mode == "demo":
        print("\nGreat! Launching the zero-setup interactive HUD demo...")
        print("Tip: anytime later, double-click Try-Demo.bat or run: python run_demo.py")
        if _yes_no("Launch demo right now?", True):
            return subprocess.call([sys.executable, str(ROOT / "run_demo.py")])
        return 0

    ollama_model = "llama3.2"
    gemini_key = ""
    claude_key = ""
    extras_to_install: List[str] = []

    if mode == "ollama":
        ollama_model = _prompt("Which Ollama model?", "llama3.2")
        if not status["ollama_installed"]:
            print("  Note: Ollama wasn't found on PATH. Install it from https://ollama.com then run:")
            print(f"    ollama pull {ollama_model}")
    elif mode == "cloud":
        gemini_key = _prompt("Gemini API key (leave blank to skip)", "")
        claude_key = _prompt("Anthropic Claude API key (leave blank to skip)", "")
        extras_to_install.extend(OPTIONAL_EXTRAS["cloud"][1])

    print("\nOptional add-ons (you can always install these later):")
    for key, (label, pkgs) in OPTIONAL_EXTRAS.items():
        if key == "cloud" and mode == "cloud":
            continue
        if key == "windows" and os.name != "nt":
            continue
        if _yes_no(f"  Install {key}: {label}?", default=(key == "windows" and os.name == "nt")):
            extras_to_install.extend(pkgs)

    updates = build_brain_env(mode, ollama_model=ollama_model, gemini_key=gemini_key, claude_key=claude_key)
    base_text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else (
        ENV_EXAMPLE.read_text(encoding="utf-8") if ENV_EXAMPLE.exists() else ""
    )
    merged = merge_env_text(base_text, updates, overwrite_existing=(mode in ("ollama", "llama")))
    ENV_FILE.write_text(merged, encoding="utf-8")
    _, created_tok = ensure_api_token()
    print(f"\nSaved configuration to {ENV_FILE.name} (existing secrets preserved).")
    print("Generated new API token in config/api_token.txt" if created_tok else "Kept existing config/api_token.txt")

    if _yes_no("\nCreate/update .venv and install selected Python packages now?", True):
        dedup_extras = list(dict.fromkeys(extras_to_install))
        venv_py = _create_venv_and_install(dedup_extras)
        print(f"\nDone! Running health check with {venv_py} ...")
        subprocess.call([str(venv_py), str(ROOT / "check_health.py")])

    print("\nNext steps:")
    if mode == "ollama":
        print(f"  1. Make sure Ollama is running: ollama pull {ollama_model}")
    elif mode == "llama":
        print("  1. Copy start_llama.example.ps1 -> start_llama.ps1 and point it to your GGUF model")
    print("  2. Double-click Start-Jarvis.bat (or run: powershell -NoProfile -ExecutionPolicy Bypass -File .\\start_jarvis_web.ps1)")
    print("  3. Preview anytime with Try-Demo.bat (or: python run_demo.py)")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Jarvis Local AI interactive setup wizard")
    parser.add_argument("--check", action="store_true", help="Inspect prerequisites without changing files")
    parser.add_argument("--mode", choices=["demo", "ollama", "cloud", "llama"], help="Non-interactive mode")
    parser.add_argument("--ollama-model", default="llama3.2", help="Default Ollama model name")
    args = parser.parse_args(argv)

    if args.check:
        _print_check(check_environment())
        return 0

    if args.mode == "demo":
        print("Demo mode needs no setup. Run: python run_demo.py")
        return 0

    if args.mode:
        updates = build_brain_env(args.mode, ollama_model=args.ollama_model)
        base_text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else (
            ENV_EXAMPLE.read_text(encoding="utf-8") if ENV_EXAMPLE.exists() else ""
        )
        ENV_FILE.write_text(merge_env_text(base_text, updates, overwrite_existing=False), encoding="utf-8")
        ensure_api_token()
        print(f"Configured {ENV_FILE.name} for mode '{args.mode}'.")
        return 0

    return run_interactive()


if __name__ == "__main__":
    raise SystemExit(main())
