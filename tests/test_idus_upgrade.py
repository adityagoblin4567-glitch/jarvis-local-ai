"""Regression tests for the Idus upgrade: optional fastembed, silent video FFmpeg safety,
Idus/Jarvis wake prefixes, launcher auto-detection, and wake cleanup."""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import jarvis_commands
import jarvis_highlight_editor as he
import jarvis_recorder
import memory_store

ROOT = Path(__file__).resolve().parent.parent


def test_memory_store_works_without_fastembed(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(memory_store, "DB_PATH", str(tmp_path / "idus_mem.db"))
    monkeypatch.setattr(memory_store, "_embedder", None)
    monkeypatch.setattr(memory_store, "_FASTEMBED_UNAVAILABLE", True)

    memory_store.init_db()
    ent = memory_store.find_or_create_by_phone("+919876543210", fallback_name="Mummy")
    assert ent["name"] == "Mummy"
    assert memory_store.embed_texts(["hello"]) == []

    matches = memory_store.resolve_contact("mummy")
    assert len(matches) == 1
    assert matches[0]["name"] == "Mummy"
    assert matches[0]["phone"] == "+919876543210"


def test_silent_video_commands_omit_missing_audio_stream(tmp_path: Path):
    src = tmp_path / "silent.mp4"
    music = tmp_path / "bgm.mp3"
    out = tmp_path / "out.mp4"
    src.write_bytes(b"v")
    music.write_bytes(b"m")

    cmd_hl = he.build_highlight_montage_cmd(
        input_path=str(src),
        segments=[{"start": 0.0, "end": 5.0, "score": 0.9, "label": "Clip"}],
        has_audio=False,
        output_path=str(out),
    )
    fc_hl = cmd_hl[cmd_hl.index("-filter_complex") + 1]
    assert "[0:a]" not in fc_hl
    assert "concat=n=1:v=1:a=0[vc]" in fc_hl
    assert "[aout]" not in cmd_hl

    cmd_hl_music = he.build_highlight_montage_cmd(
        input_path=str(src),
        segments=[{"start": 0.0, "end": 5.0, "score": 0.9, "label": "Clip"}],
        has_audio=False,
        music_path=str(music),
        output_path=str(out),
    )
    fc_hm = cmd_hl_music[cmd_hl_music.index("-filter_complex") + 1]
    assert "[0:a]" not in fc_hm
    assert "[1:a]volume=" in fc_hm
    assert "[aout]" in fc_hm

    with patch.object(he, "has_audio_stream", return_value=False):
        cmd_ae = jarvis_recorder.build_ffmpeg_auto_edit_cmd(
            input_path=str(src),
            preset="short",
            output_path=str(out),
        )
    assert "-af" not in cmd_ae
    assert "crop=1080:1920" in cmd_ae[cmd_ae.index("-vf") + 1]


def test_idus_only_wake_prefixes_and_scripts():
    assert jarvis_commands._strip_wake_prefix("Hey Idus make highlights") == "make highlights"
    assert jarvis_commands._strip_wake_prefix("wake up idus whatsapp call to mummy") == "whatsapp call to mummy"
    assert jarvis_commands._strip_wake_prefix("idus, edit it") == "edit it"
    # Old Jarvis wake word is no longer stripped
    assert jarvis_commands._strip_wake_prefix("Hey Jarvis edit it").lower().startswith("hey jarvis")

    wake_ps1 = (ROOT / "jarvis_wake.ps1").read_text(encoding="utf-8")
    assert '"wake up idus"' in wake_ps1
    assert '"hey idus"' in wake_ps1
    assert '"wake up jarvis"' not in wake_ps1
    assert '"hey jarvis"' not in wake_ps1


def test_launchers_and_hud_rebrand_to_idus():
    hud = (ROOT / "hud" / "jarvis_hud.html").read_text(encoding="utf-8")
    hud3d = (ROOT / "hud" / "hologram_3d.html").read_text(encoding="utf-8")
    ps1 = (ROOT / "launch_jarvis_hud.ps1").read_text(encoding="utf-8")
    stop_ps1 = (ROOT / "stop_jarvis_web.ps1").read_text(encoding="utf-8")
    bat = (ROOT / "Start-Jarvis.bat").read_text(encoding="utf-8")

    assert "<title>IDUS // HOLOGRAM WORKSPACE</title>" in hud
    assert "I.D.U.S // HOLOGRAM WORKSPACE" in hud
    assert "<span>IDUS API</span>" in hud
    assert "label: 'IDUS'" in hud
    assert "ASK IDUS</button>" in hud
    assert "IDUS // 3D HOLOGRAM CO-PILOT WORKBENCH" in hud3d
    assert "jarvis_wake\\.ps1" in stop_ps1
    assert "frida-env" in bat
    assert "frida-env" in ps1

    m = re.search(r'MainWindowTitle -match "([^"]+)"', ps1)
    assert m is not None
    rx = re.compile(m.group(1), re.I)
    assert rx.search("I.D.U.S // HOLOGRAM WORKSPACE")
    assert rx.search("IDUS // 3D HOLOGRAM CO-PILOT")
    assert not rx.search("J.A.R.V.I.S // HOLOGRAM WORKSPACE")
    assert not rx.search("Review GitHub repository - jarvis-local-ai - Antigravity - Brave")
