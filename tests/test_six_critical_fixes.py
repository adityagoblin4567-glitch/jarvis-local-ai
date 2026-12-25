"""Regression tests for the 6 critical startup, Ollama, cloud routing, confirm UI, packaging & security fixes."""
from __future__ import annotations

import ast
import re
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import decider

ROOT = Path(__file__).resolve().parent.parent


def test_decider_imports_without_torch_and_defaults_trust_remote_code_false():
    src = (ROOT / "decider.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    top_imports = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_imports.append(node.module)
    assert "torch" not in top_imports
    assert "transformers" not in top_imports
    assert 'get_env("FRIDA_TRUST_REMOTE_CODE", "false")' in src
    assert 'get_env("FRIDA_TRUST_REMOTE_CODE", "true")' not in src
    assert decider.MODEL_ID


def test_jarvis_brain_guards_optional_ml_imports():
    src = (ROOT / "jarvis_brain.py").read_text(encoding="utf-8")
    assert "except ImportError:\n    hf_logging = None" in src
    assert "except (ImportError, ModuleNotFoundError, ValueError)" in src


def test_jarvis_brain_no_hardcoded_local_model_or_disable_safety_hints():
    src = (ROOT / "jarvis_brain.py").read_text(encoding="utf-8")
    assert '"model": "local"' not in src
    assert '"model": model_name' in src
    assert "to auto-send.)_" not in src
    assert "to auto-apply." not in src
    assert "_queue_pending_action(" in src
    assert "_handle_pending_action(text)" in src


def test_pending_action_queue_confirm_cancel_and_expiry():
    brain_path = ROOT / "jarvis_brain.py"
    tree = ast.parse(brain_path.read_text(encoding="utf-8"))
    wanted_funcs = {"_queue_pending_action", "_handle_pending_action"}
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted_funcs]
    assert {d.name for d in defs} == wanted_funcs

    ns = {
        "_PENDING_LOCK": threading.Lock(),
        "_PENDING_ACTION": None,
        "_PENDING_TTL_SEC": 300.0,
        "_CONFIRM_WORDS": frozenset({"confirm", "yes", "y"}),
        "_CANCEL_WORDS": frozenset({"cancel", "no", "n"}),
        "_time": time,
    }
    exec(compile(ast.Module(body=defs, type_ignores=[]), str(brain_path), "exec"), ns)

    ran = []
    hint = ns["_queue_pending_action"]("send email", lambda: (ran.append(1), "SENT")[1])
    assert "confirm" in hint.lower() and "cancel" in hint.lower()
    assert ns["_handle_pending_action"]("hello there") is None
    assert ns["_handle_pending_action"]("yes") == "SENT"
    assert ran == [1]
    assert ns["_handle_pending_action"]("yes") is None

    ns["_queue_pending_action"]("delete event", lambda: "DELETED")
    assert "Cancelled" in ns["_handle_pending_action"]("cancel")

    ns["_queue_pending_action"]("old draft", lambda: "SHOULD_NOT_RUN")
    ns["_PENDING_ACTION"]["ts"] = time.time() - 999
    assert "expired" in ns["_handle_pending_action"]("confirm").lower()


def test_ask_llm_sends_configured_ollama_model_and_falls_back_to_cloud():
    brain_path = ROOT / "jarvis_brain.py"
    tree = ast.parse(brain_path.read_text(encoding="utf-8"))
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "ask_llm"]
    assert len(defs) == 1

    env = {"LLM_URL": "http://127.0.0.1:11434/v1", "LLAMA_MODEL": "llama3.2"}
    posted = []

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "hello from ollama"}}]}

    fake_requests = MagicMock()
    fake_requests.exceptions.RequestException = ConnectionError

    def fake_post(url, json=None, timeout=120):
        posted.append((url, json))
        if len(posted) == 1:
            return FakeResp()
        raise ConnectionError("local down")

    fake_requests.post = fake_post
    ns = {
        "LLM_URL": "http://127.0.0.1:8080/v1",
        "CHAT_HISTORY": [],
        "get_env": lambda k, d="": env.get(k, d),
        "requests": fake_requests,
        "_clean_reply": lambda s: s.strip(),
        "_try_cloud_llm": lambda *a, **kw: "cloud reply",
        "build_recalled_context": lambda *a, **kw: "",
        "re": re,
    }
    exec(compile(ast.Module(body=defs, type_ignores=[]), str(brain_path), "exec"), ns)

    out = ns["ask_llm"]("sys", "hi")
    assert out == "hello from ollama"
    assert posted[0][0] == "http://127.0.0.1:11434/v1/chat/completions"
    assert posted[0][1]["model"] == "llama3.2"

    cloud_out = ns["ask_llm"]("sys", "hi again")
    assert cloud_out == "cloud reply"


def test_setup_py_renamed_to_setup_wizard_py():
    assert not (ROOT / "setup.py").exists()
    assert (ROOT / "setup_wizard.py").exists()
    bat = (ROOT / "Setup-Jarvis.bat").read_text(encoding="utf-8")
    assert "setup_wizard.py" in bat
    assert "setup.py" not in bat
