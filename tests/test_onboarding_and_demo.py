"""Cross-platform tests for setup_wizard.py, run_demo.py, Ollama config, and Windows .bat wrappers."""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path
from unittest.mock import patch

import jarvis_router
import run_demo
import setup_wizard

ROOT = Path(__file__).resolve().parent.parent


def test_bat_launchers_exist_and_bypass_execution_policy():
    for name in ("Setup-Jarvis.bat", "Start-Jarvis.bat", "Stop-Jarvis.bat", "Try-Demo.bat"):
        assert (ROOT / name).exists(), f"Missing {name}"
    start_bat = (ROOT / "Start-Jarvis.bat").read_text(encoding="utf-8")
    stop_bat = (ROOT / "Stop-Jarvis.bat").read_text(encoding="utf-8")
    assert "-ExecutionPolicy Bypass" in start_bat
    assert "-ExecutionPolicy Bypass" in stop_bat


def test_setup_wizard_merge_env_preserves_comments_and_existing_secrets():
    base = (
        "# Security\n"
        "GEMINI_API_KEY=existing-secret\n"
        "ANTHROPIC_API_KEY=\n"
        "CONFIRM_WHATSAPP=true\n"
    )
    merged = setup_wizard.merge_env_text(
        base,
        {
            "GEMINI_API_KEY": "should-not-overwrite",
            "ANTHROPIC_API_KEY": "new-claude-key",
            "LLAMA_MODEL": "llama3.2",
        },
        overwrite_existing=False,
    )
    assert "# Security" in merged
    assert "GEMINI_API_KEY=existing-secret" in merged
    assert "ANTHROPIC_API_KEY=new-claude-key" in merged
    assert "LLAMA_MODEL=llama3.2" in merged


def test_setup_wizard_build_brain_env_keeps_safety_defaults():
    cfg = setup_wizard.build_brain_env("ollama", ollama_model="qwen2.5:7b")
    assert cfg["LLAMA_API_BASE"] == "http://127.0.0.1:11434"
    assert cfg["LLAMA_MODEL"] == "qwen2.5:7b"
    assert cfg["CONFIRM_WHATSAPP"] == "true"
    assert cfg["CONFIRM_EMAIL"] == "true"
    assert cfg["CONFIRM_CALENDAR"] == "true"
    assert cfg["JARVIS_AUTO_SEND_WHATSAPP"] == "false"
    assert cfg["JARVIS_AUTO_CALL_WHATSAPP"] == "false"


def test_setup_wizard_ensure_api_token_roundtrip(tmp_path: Path):
    tok_file = tmp_path / "api_token.txt"
    tok1, created1 = setup_wizard.ensure_api_token(tok_file)
    tok2, created2 = setup_wizard.ensure_api_token(tok_file)
    assert created1 is True
    assert created2 is False
    assert tok1 == tok2
    assert len(tok1) >= 20


def test_demo_graph_edges_are_valid_triples():
    nodes, edges = run_demo.build_demo_graph()
    assert len(nodes) >= 6
    assert len(edges) >= 6
    for edge in edges:
        assert len(edge) == 3
        a, b, rel = edge
        assert 0 <= a < len(nodes)
        assert 0 <= b < len(nodes)
        assert isinstance(rel, str) and rel


def test_demo_server_http_endpoints():
    server = run_demo.create_demo_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        hud_html = urllib.request.urlopen(f"{base}/hud", timeout=5).read().decode("utf-8")
        assert "jarvisQuickDock" in hud_html
        assert "window.__JARVIS_DEMO__=true" in hud_html
        assert "DEMO MODE" in hud_html

        h3d_html = urllib.request.urlopen(f"{base}/hud/3d", timeout=5).read().decode("utf-8")
        assert "window.__JARVIS_DEMO__=true" in h3d_html

        health = json.loads(urllib.request.urlopen(f"{base}/health", timeout=5).read())
        assert health["ok"] is True and health["demo_mode"] is True

        tel = json.loads(urllib.request.urlopen(f"{base}/hud/telemetry", timeout=5).read())
        assert tel["api_online"] is True and tel["llama_online"] is True and tel["neo4j_online"] is True

        graph = json.loads(urllib.request.urlopen(f"{base}/hud/graph", timeout=5).read())
        assert graph["online"] is True and len(graph["nodes"]) > 0 and len(graph["edges"]) > 0

        notes = json.loads(urllib.request.urlopen(f"{base}/hud/module?name=notes", timeout=5).read())
        assert notes["ok"] is True and len(notes["items"]) > 0

        req = urllib.request.Request(
            f"{base}/hud/command",
            data=json.dumps({"prompt": "When is my capstone demo?"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        cmd = json.loads(urllib.request.urlopen(req, timeout=5).read())
        assert cmd["ok"] is True and cmd["handled"] is True
        assert "Friday" in cmd["answer"]
    finally:
        server.shutdown()
        server.server_close()


def test_router_respects_ollama_llama_model(monkeypatch):
    monkeypatch.setenv("LLAMA_API_BASE", "http://127.0.0.1:11434")
    monkeypatch.setenv("LLAMA_MODEL", "llama3.2")
    monkeypatch.delenv("OPENWEBUI_MODEL", raising=False)
    calls = []

    def fake_post(url, payload, timeout=120.0):
        calls.append((url, payload))
        if "11434" in url:
            return {"choices": [{"message": {"content": "hi from ollama"}}]}
        raise ConnectionError("8095 offline")

    with patch.object(jarvis_router, "_http_post_json", side_effect=fake_post):
        res = jarvis_router._call_local("hello")
    assert res["ok"] is True
    assert res["reply"] == "hi from ollama"
    assert calls[-1][0] == "http://127.0.0.1:11434/v1/chat/completions"
    assert calls[-1][1]["model"] == "llama3.2"
