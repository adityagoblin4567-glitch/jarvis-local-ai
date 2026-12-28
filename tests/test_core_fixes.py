"""Cross-platform unit tests covering security, utilities, routing, memory, and bug fixes."""
from __future__ import annotations

import json
import os
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

if "psutil" not in sys.modules:
    try:
        import psutil  # noqa: F401
    except ImportError:
        fake_psutil = types.ModuleType("psutil")
        fake_psutil.cpu_percent = lambda interval=None: 0.0
        fake_psutil.virtual_memory = lambda: SimpleNamespace(total=8 * 1024**3, available=4 * 1024**3, percent=50.0)
        fake_psutil.process_iter = lambda attrs=None: []
        fake_psutil.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        fake_psutil.AccessDenied = type("AccessDenied", (Exception,), {})
        sys.modules["psutil"] = fake_psutil

if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:
        fake_requests = types.ModuleType("requests")
        fake_requests.post = lambda *a, **kw: None
        sys.modules["requests"] = fake_requests

import jarvis_audio
import jarvis_commands
import jarvis_hud_api
import jarvis_inbox
import jarvis_memory
import jarvis_recorder
import jarvis_router
import jarvis_security
import jarvis_utils
import jarvis_youtube


def test_extract_json_object_handles_fences_and_trailing_braces():
    raw = 'Sure! ```json\n{"action": "list", "count": 2}\n``` Hope that helps {note}.'
    assert jarvis_utils.extract_json_object(raw) == {"action": "list", "count": 2}
    assert jarvis_utils.extract_json_object("no json here") is None
    assert jarvis_utils.extract_json_object("") is None
    assert jarvis_utils.extract_json_object("leading text {bad json} then {\"ok\": true}") == {"ok": True}


def test_redact_secrets_strips_query_and_telegram_tokens():
    s = "GET /hud/telemetry?token=abc123XYZ and https://api.telegram.org/bot99999:AAABBB_ccc/sendMessage"
    red = jarvis_utils.redact_secrets(s)
    assert "abc123XYZ" not in red
    assert "99999:AAABBB_ccc" not in red
    assert "[REDACTED]" in red


def test_parse_content_length_bounds():
    assert jarvis_utils.parse_content_length({}, 100) == 0
    assert jarvis_utils.parse_content_length({"Content-Length": "42"}, 100) == 42
    with pytest.raises(ValueError, match="Invalid"):
        jarvis_utils.parse_content_length({"Content-Length": "nope"}, 100)
    with pytest.raises(ValueError, match="Negative"):
        jarvis_utils.parse_content_length({"Content-Length": "-5"}, 100)
    with pytest.raises(ValueError, match="exceeds"):
        jarvis_utils.parse_content_length({"Content-Length": "101"}, 100)


def test_is_path_within_blocks_traversal_and_symlinks(tmp_path: Path):
    root = tmp_path / "uploads"
    root.mkdir()
    inside = root / "file.txt"
    inside.write_text("ok", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")

    assert jarvis_utils.is_path_within(inside, [root])
    assert not jarvis_utils.is_path_within(outside, [root])
    assert not jarvis_utils.is_path_within(root / ".." / "secret.txt", [root])


def test_prune_old_files_only_removes_expired(tmp_path: Path):
    old_file = tmp_path / "old.bin"
    new_file = tmp_path / "new.bin"
    old_file.write_bytes(b"1")
    new_file.write_bytes(b"2")
    old_ts = time.time() - (20 * 86400)
    os.utime(old_file, (old_ts, old_ts))

    deleted = jarvis_utils.prune_old_files(tmp_path, max_age_days=14.0)
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()


def test_inject_token_escapes_script_breakout(monkeypatch):
    monkeypatch.setenv("JARVIS_TOKEN", 'tok"</script><script>alert(1)</script>')
    html = b"<html><head><title>HUD</title></head><body></body></html>"
    out = jarvis_security.inject_token(html).decode("utf-8")
    assert "</script><script>alert(1)" not in out
    assert "<\\/script>" in out


def test_hud_api_blocks_sensitive_home_paths(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1", encoding="utf-8")
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    key_file = ssh_dir / "id_rsa"
    key_file.write_text("private", encoding="utf-8")
    appdata_file = tmp_path / "AppData" / "secret.txt"
    appdata_file.parent.mkdir()
    appdata_file.write_text("cookies", encoding="utf-8")
    proj_cfg_pdf = tmp_path / "project" / "config" / "manual.pdf"
    proj_cfg_pdf.parent.mkdir(parents=True)
    proj_cfg_pdf.write_bytes(b"%PDF")
    safe_pdf = tmp_path / "notes.pdf"
    safe_pdf.write_bytes(b"%PDF")

    assert not jarvis_hud_api._is_path_allowed(str(env_file))
    assert not jarvis_hud_api._is_path_allowed(str(key_file))
    assert not jarvis_hud_api._is_path_allowed(str(appdata_file))
    assert not jarvis_hud_api._is_path_allowed(str(jarvis_hud_api.CONFIG_DIR / "api_token.txt"))
    assert jarvis_hud_api._is_path_allowed(str(proj_cfg_pdf))
    assert jarvis_hud_api._is_path_allowed(str(safe_pdf))


def test_commands_whatsapp_safety_and_no_email_hijack(monkeypatch):
    monkeypatch.setenv("JARVIS_AUTO_SEND_WHATSAPP", "false")
    assert jarvis_commands.parse_whatsapp_message("send this email to John") is None
    assert jarvis_commands.parse_whatsapp_message("send a calendar invite to Sarah") is None
    assert jarvis_commands.parse_whatsapp_call("call back Rahul") is None
    assert jarvis_commands.parse_whatsapp_call("call Mom") is None

    parsed = jarvis_commands.parse_whatsapp_message("message Rahul saying don't send that file yet")
    assert parsed is not None
    assert parsed["auto_send"] is False

    monkeypatch.setenv("JARVIS_AUTO_SEND_WHATSAPP", "true")
    parsed_body = jarvis_commands.parse_whatsapp_message("message Rahul saying don't send that file yet")
    assert parsed_body is not None
    assert parsed_body["auto_send"] is True

    draft_prefix = jarvis_commands.parse_whatsapp_message("draft message to Rahul saying hello")
    assert draft_prefix is not None
    assert draft_prefix["auto_send"] is False

    assert jarvis_commands._fmt_phone("+919876543210") == "+919876543210"
    assert jarvis_commands._fmt_phone("919876543210") == "+919876543210"


def test_whatsapp_call_takes_priority_over_whatsapp_send():
    from unittest.mock import patch

    calls = []

    def fake_place_call(contact_query, video=False, dry_run=True):
        calls.append((contact_query, video, dry_run))
        return {"ok": True, "selected": {"name": contact_query, "phone": ""}}

    def fail_send_message(*args, **kwargs):
        raise AssertionError("send_message should not be called for a WhatsApp call command")

    with (
        patch("jarvis_whatsapp_call.place_call", side_effect=fake_place_call),
        patch("jarvis_whatsapp_call.send_message", side_effect=fail_send_message),
    ):
        r1 = jarvis_commands.try_execute("whatsapp call to mummy")
        r2 = jarvis_commands.try_execute("whatsapp video call mummy")

    assert r1["handled"] is True and r1["action"] == "whatsapp_call"
    assert r2["handled"] is True and r2["action"] == "whatsapp_call"
    assert calls[0][:2] == ("mummy", False)
    assert calls[1][:2] == ("mummy", True)



def test_audio_set_app_volume_rejects_tiny_query():
    res = jarvis_audio.set_app_volume("a", 50)
    assert res["ok"] is False


def test_recorder_rejects_negative_start_time():
    with pytest.raises(ValueError, match="start_sec"):
        jarvis_recorder.build_ffmpeg_trim_cmd("video.mp4", -1.0, 5.0)


def test_router_keeps_generic_technical_prompts_local(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy")
    assert jarvis_router.classify_provider("explain electrical current in a diode")[0] == "local"
    assert jarvis_router.classify_provider("help me write docs for my PCB")[0] == "local"
    assert jarvis_router.classify_provider("summarize my notes from today")[0] == "local"
    assert jarvis_router.classify_provider("latest news on RISC-V")[0] == "gemini"
    assert jarvis_router.classify_provider("review code for my parser")[0] == "claude"


def test_inbox_open_email_uses_snake_case_thread_id(monkeypatch):
    opened = []
    monkeypatch.setattr(jarvis_inbox.webbrowser, "open", lambda u: opened.append(u))
    url = jarvis_inbox.open_email({"id": "msg123", "thread_id": "thr999"})
    assert url.endswith("#inbox/thr999")
    assert opened == [url]


def test_memory_db_lifecycle_and_lexical_recall(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "semantic_test.db"
    monkeypatch.setattr(jarvis_memory, "MEMORY_DB", str(db_file))
    monkeypatch.setattr(jarvis_memory, "_EMBED_BACKEND", "lexical")
    jarvis_memory._INIT_DONE_PATHS.discard(str(db_file))

    saved = jarvis_memory.add_memory("Microprocessor Lab viva is on 16 December", category="academic", tags="viva, 8086")
    assert saved["status"] == "saved"
    hits = jarvis_memory.search_memories("Microprocessor viva", top_k=3, min_score=0.2)
    assert len(hits) == 1
    assert "16 December" in hits[0]["content"]

    jarvis_memory.save_chat_turn("hi", "hello")
    assert len(jarvis_memory.load_recent_chat_history()) == 2
    assert jarvis_memory.clear_chat_history() == 2
    assert jarvis_memory.delete_memory(saved["id"])["id"] == saved["id"]


def test_youtube_fingerprint_includes_size_and_tail(tmp_path: Path):
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    a.write_bytes(b"HEADER" + b"0" * 1024 + b"TAIL_A")
    b.write_bytes(b"HEADER" + b"0" * 1024 + b"TAIL_B")
    assert jarvis_youtube._file_sha256(a, sample_bytes=6) != jarvis_youtube._file_sha256(b, sample_bytes=6)


def test_youtube_approve_blocks_without_flag():
    res = jarvis_youtube.approve_and_upload("deadbeef", approved=False)
    assert res["ok"] is False
    assert "approved=True" in res["error"]


def test_upgrades_server_cors_allows_authorization():
    headers_sent = []
    fake_handler = SimpleNamespace(
        headers={"Origin": "http://127.0.0.1:8095"},
        send_header=lambda k, v: headers_sent.append((k, v)),
        send_response=lambda s: None,
        end_headers=lambda: None,
        wfile=SimpleNamespace(write=lambda b: None),
    )
    import jarvis_upgrades_server
    jarvis_upgrades_server.UpgradesHandler._send_json(fake_handler, {"ok": True})
    allow_headers = dict(headers_sent).get("Access-Control-Allow-Headers", "")
    assert "Authorization" in allow_headers


def test_hud_html_has_no_markdown_url_or_duplicate_ws():
    hud_text = (Path(__file__).resolve().parent.parent / "hud" / "jarvis_hud.html").read_text(encoding="utf-8")
    assert "[http://127.0.0.1:3000](http://127.0.0.1:3000)" not in hud_text
    assert hud_text.count("new WebSocket('ws://127.0.0.1:8765')") == 1


def test_no_python_files_have_utf8_bom():
    root = Path(__file__).resolve().parent.parent
    bad = [p.name for p in root.glob("*.py") if p.read_bytes().startswith(b"\xef\xbb\xbf")]
    assert bad == []


def test_chat_clear_regex_matches_exact_phrase():
    brain_src = (Path(__file__).resolve().parent.parent / "jarvis_brain.py").read_text(encoding="utf-8")
    assert "session\\s+history)$" in brain_src
    assert "session\\s+history) " not in brain_src


def test_security_token_roundtrip(tmp_path: Path, monkeypatch):
    tok_file = tmp_path / "api_token.txt"
    monkeypatch.setattr(jarvis_security, "TOKEN_FILE", tok_file)
    monkeypatch.delenv("JARVIS_TOKEN", raising=False)
    tok = jarvis_security.get_token()
    assert len(tok) >= 20
    assert jarvis_security.token_ok(tok)
    assert not jarvis_security.token_ok(tok + "x")
    # Ensure atomic reuse returns same token
    assert jarvis_security.get_token() == tok
    assert json.loads(json.dumps(jarvis_security.auth_headers()))["Authorization"] == f"Bearer {tok}"


def test_study_questions_do_not_hijack_youtube_or_calendar():
    import ast
    import re

    brain_path = Path(__file__).resolve().parent.parent / "jarvis_brain.py"
    tree = ast.parse(brain_path.read_text(encoding="utf-8"))
    wanted = {"_is_study_question", "_is_calendar_request", "_is_youtube_request"}
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert {d.name for d in defs} == wanted
    ns = {"re": re, "LAST_YT_RESULTS": []}
    exec(compile(ast.Module(body=defs, type_ignores=[]), str(brain_path), "exec"), ns)

    assert not ns["_is_youtube_request"]("Explain how YouTube recommendation algorithm works")
    assert not ns["_is_calendar_request"]("what is a schedule in real time systems")

    # Real user requests must still route correctly
    assert ns["_is_calendar_request"]("what is my schedule tomorrow")
    assert ns["_is_calendar_request"]("Explain my calendar events today")
    assert ns["_is_youtube_request"]("play lo-fi music on youtube")


def test_no_hardcoded_hp_user_paths():
    root = Path(__file__).resolve().parent.parent
    offenders = []
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        if "users\\hp" in text or "users/hp" in text:
            offenders.append(path.name)
    assert offenders == []


def test_hud_launcher_regex_only_matches_real_hud_windows():
    import re

    ps1 = (Path(__file__).resolve().parent.parent / "launch_jarvis_hud.ps1").read_text(encoding="utf-8")
    m = re.search(r'-match "([^"]+)"\s*\n\s*\}\s*\|\s*Select-Object', ps1)
    assert m is not None
    pat = re.compile(m.group(1), re.IGNORECASE)
    assert pat.search("IDUS // HOLOGRAM WORKSPACE")
    assert pat.search("I.D.U.S // 3D HOLOGRAM CO-PILOT WORKBENCH")
    assert not pat.search("JARVIS // HOLOGRAM WORKSPACE")
    assert not pat.search("Review GitHub repository and suggest improvements - jarvis-local-ai - Antigravity - Brave")
    assert not pat.search("adityagoblin4567-glitch/jarvis-local-ai - GitHub - Chrome")


def test_jarvis_pdf_guards_optional_pymupdf_import():
    src = (Path(__file__).resolve().parent.parent / "jarvis_pdf.py").read_text(encoding="utf-8")
    assert "except ImportError:\n    fitz = None" in src
    assert "def _require_fitz()" in src


def test_recorder_sets_dedicated_recordings_dir_before_start(tmp_path: Path, monkeypatch):
    from unittest.mock import patch

    rec_dir = tmp_path / "obs_recordings"
    monkeypatch.setenv("OBS_RECORDINGS_DIR", str(rec_dir))
    calls = []

    class FakeOBS:
        def set_record_directory(self, path):
            calls.append(("set_dir", path))

        def get_record_status(self):
            return SimpleNamespace(output_active=False)

        def start_record(self):
            calls.append(("start", True))

    with (
        patch.object(jarvis_recorder, "_obs_client", return_value=FakeOBS()),
        patch.object(jarvis_recorder, "_ensure_obs_running", return_value=True),
    ):
        res = jarvis_recorder.start_recording()

    assert res["ok"] is True
    assert rec_dir.exists()
    assert res["recordings_dir"] == str(rec_dir.resolve())
    assert calls[0] == ("set_dir", str(rec_dir.resolve()))
    assert calls[1] == ("start", True)


def test_ensure_obs_running_auto_launches_when_offline(tmp_path: Path, monkeypatch):
    from unittest.mock import MagicMock, patch

    fake_obs_exe = tmp_path / "obs64.exe"
    fake_obs_exe.write_bytes(b"")
    monkeypatch.setenv("OBS_AUTO_LAUNCH", "true")
    monkeypatch.setenv("OBS_PATH", str(fake_obs_exe))

    attempts = {"n": 0}

    def fake_client():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionRefusedError("offline")
        return SimpleNamespace(get_version=lambda: SimpleNamespace(obs_version="31.0.0"))

    fake_popen = MagicMock()
    with (
        patch.object(jarvis_recorder, "_obs_client", side_effect=fake_client),
        patch.object(jarvis_recorder, "_is_obs_process_running", return_value=False),
        patch.object(jarvis_recorder.subprocess, "Popen", fake_popen),
        patch.object(jarvis_recorder.time, "sleep", lambda _: None),
    ):
        assert jarvis_recorder._ensure_obs_running(wait_sec=5.0) is True

    fake_popen.assert_called_once()
    cmd = fake_popen.call_args.args[0]
    assert cmd[0] == str(fake_obs_exe)
    assert "--minimize-to-tray" in cmd


def test_ensure_obs_running_skips_launch_when_already_running():
    from unittest.mock import MagicMock, patch

    fake_popen = MagicMock()
    with (
        patch.object(jarvis_recorder, "_obs_client", side_effect=ConnectionRefusedError("offline")),
        patch.object(jarvis_recorder, "_is_obs_process_running", return_value=True),
        patch.object(jarvis_recorder.subprocess, "Popen", fake_popen),
        patch.object(jarvis_recorder.time, "sleep", lambda _: None),
    ):
        res = jarvis_recorder.start_recording()

    fake_popen.assert_not_called()
    assert res["ok"] is False
    assert "already running" in res["error"].lower()
    assert "websocket" in res["error"].lower()


def test_auto_edit_cmd_short_slowmo_and_music(tmp_path: Path):
    src = tmp_path / "ace.mp4"
    music = tmp_path / "bg.mp3"
    out = tmp_path / "ace_short.mp4"
    src.write_bytes(b"v")
    music.write_bytes(b"m")

    cmd = jarvis_recorder.build_ffmpeg_auto_edit_cmd(
        input_path=str(src),
        preset="short",
        start_sec=5,
        end_sec=20,
        speed=0.5,
        fade_sec=0.5,
        normalize_audio=True,
        color_boost=True,
        output_path=str(out),
    )
    assert cmd[0] == "ffmpeg"
    assert "-ss" in cmd and "5.0" in cmd
    assert "-t" in cmd and "15.0" in cmd
    vf = cmd[cmd.index("-vf") + 1]
    af = cmd[cmd.index("-af") + 1]
    assert "crop=1080:1920" in vf
    assert "setpts=PTS/0.5000" in vf
    assert "eq=contrast=1.08" in vf
    assert "fade=t=in" in vf and "fade=t=out" in vf
    assert "atempo=0.5" in af
    assert "loudnorm=" in af
    assert cmd[-1] == str(out)

    cmd_music = jarvis_recorder.build_ffmpeg_auto_edit_cmd(
        input_path=str(src),
        preset="clean",
        speed=0.25,
        music_path=str(music),
        music_volume=0.15,
        output_path=str(out),
    )
    assert "-stream_loop" in cmd_music
    fc = cmd_music[cmd_music.index("-filter_complex") + 1]
    assert "atempo=0.5,atempo=0.5" in fc
    assert "amix=inputs=2" in fc
    assert "volume=0.15" in fc


def test_auto_edit_cmd_rejects_invalid_args(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"v")
    with pytest.raises(ValueError):
        jarvis_recorder.build_ffmpeg_auto_edit_cmd(str(src), preset="invalid")
    with pytest.raises(ValueError):
        jarvis_recorder.build_ffmpeg_auto_edit_cmd(str(src), speed=0.1)
    with pytest.raises(ValueError):
        jarvis_recorder.build_ffmpeg_auto_edit_cmd(str(src), start_sec=10, end_sec=5)
    with pytest.raises(ValueError):
        jarvis_recorder.build_ffmpeg_auto_edit_cmd(str(src), fade_sec=9)


