"""Unit tests for jarvis_highlight_editor (local peak detection, montage builder, captions & fallbacks)."""
from __future__ import annotations

import struct
from pathlib import Path
from unittest.mock import patch

import pytest

import jarvis_highlight_editor as he


def _make_pcm(amplitudes: list[int], samples_per_sec: int = 8000) -> bytes:
    chunks = []
    for amp in amplitudes:
        chunks.append(struct.pack(f"<{samples_per_sec}h", *([amp] * samples_per_sec)))
    return b"".join(chunks)


def test_compute_rms_buckets_and_pick_peaks():
    # Two clear spikes at seconds 5 and 18
    amps = [200] * 25
    amps[5] = 18000
    amps[18] = 22000
    pcm = _make_pcm(amps, samples_per_sec=800)
    rms = he.compute_rms_buckets(pcm, sample_rate=800, bucket_sec=1.0)
    assert len(rms) == 25
    assert rms[18] > rms[5] > rms[0]

    segs = he.pick_peaks_from_rms(rms, bucket_sec=1.0, pre_pad=2.0, post_pad=2.0, max_clips=2, duration=25.0)
    assert len(segs) == 2
    assert segs[0]["start"] <= 5.5 <= segs[0]["end"]
    assert segs[1]["start"] <= 18.5 <= segs[1]["end"]


def test_merge_segments_sorts_clamps_and_merges():
    raw = [
        {"start": 10.0, "end": 15.0, "score": 0.6, "label": "A"},
        {"start": 14.0, "end": 22.0, "score": 0.9, "label": "B"},
        {"start": -3.0, "end": 4.0, "score": 0.4, "label": "Intro"},
        {"start": 30.0, "end": 25.0, "score": 1.0, "label": "Invalid"},
    ]
    merged = he.merge_segments(raw, merge_gap=1.0, duration=20.0)
    assert len(merged) == 2
    assert merged[0]["start"] == 0.0 and merged[0]["end"] == 4.0
    assert merged[1]["start"] == 10.0 and merged[1]["end"] == 20.0
    assert merged[1]["label"] == "B" and merged[1]["score"] == 0.9


def test_build_highlight_montage_cmd_concat_music_and_srt(tmp_path: Path):
    src = tmp_path / "match.mp4"
    music = tmp_path / "track.mp3"
    srt = tmp_path / "match.srt"
    out = tmp_path / "reel.mp4"
    src.write_bytes(b"v")
    music.write_bytes(b"m")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nNice!\n", encoding="utf-8")

    segs = [
        {"start": 5.0, "end": 12.0, "score": 0.9, "label": "Kill 1"},
        {"start": 30.0, "end": 39.0, "score": 0.95, "label": "Clutch"},
    ]
    cmd = he.build_highlight_montage_cmd(
        input_path=str(src),
        segments=segs,
        preset="short",
        color_boost=True,
        normalize_audio=True,
        music_path=str(music),
        music_volume=0.2,
        srt_path=str(srt),
        output_path=str(out),
    )
    assert cmd[0] == "ffmpeg"
    assert "-stream_loop" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "concat=n=2:v=1:a=1" in fc
    assert "crop=1080:1920" in fc
    assert "eq=contrast=1.08" in fc
    assert "loudnorm=" in fc
    assert "amix=inputs=2" in fc
    assert "subtitles='" in fc
    assert cmd[-1] == str(out)


def test_build_highlight_montage_cmd_rejects_bad_inputs(tmp_path: Path):
    src = tmp_path / "x.mp4"
    src.write_bytes(b"v")
    with pytest.raises(ValueError):
        he.build_highlight_montage_cmd(str(src), [])
    with pytest.raises(ValueError):
        he.build_highlight_montage_cmd(str(src), [{"start": 0, "end": 2}], preset="square")
    with pytest.raises(ValueError):
        he.build_highlight_montage_cmd(str(src), [{"start": 0, "end": 2}], music_volume=2.0)


def test_detect_highlights_auto_falls_back_to_local(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"video")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    with (
        patch.object(he, "detect_highlights_gemini", return_value={"ok": False, "error": "quota exceeded"}),
        patch.object(
            he,
            "detect_highlights_local",
            return_value={"ok": True, "mode_used": "local", "segments": [{"start": 1.0, "end": 7.0, "score": 0.9, "label": "Peak"}]},
        ),
    ):
        res = he.detect_highlights(str(src), mode="auto")

    assert res["ok"] is True
    assert res["mode_used"] == "local"
    assert "quota exceeded" in res["fallback_reason"]


def test_generate_srt_captions_handles_missing_whisper(tmp_path: Path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")
    with patch.dict("sys.modules", {"faster_whisper": None}):
        res = he.generate_srt_captions(str(src))
    assert res["ok"] is False
    assert "faster-whisper" in res["error"].lower()


def test_askbar_video_edit_parser_and_staged_dispatch(tmp_path: Path):
    import jarvis_commands

    assert jarvis_commands.parse_video_edit("how do I edit this video") is None
    assert jarvis_commands.parse_video_edit("edit it") is not None
    assert jarvis_commands.parse_video_edit("edit this") is not None
    assert jarvis_commands.parse_video_edit("edit") is not None
    assert jarvis_commands.parse_video_edit("make a good edit") is not None
    assert jarvis_commands.parse_video_edit("can you edit it for me") is not None
    assert jarvis_commands.parse_video_edit("highlights") is not None
    assert jarvis_commands.parse_video_edit("add captions") is not None
    p_trim = jarvis_commands.parse_video_edit("trim 5 to 20")
    assert p_trim is not None and p_trim["start_sec"] == 5.0 and p_trim["end_sec"] == 20.0
    p1 = jarvis_commands.parse_video_edit("make highlights of this video with captions")
    assert p1 is not None and p1["highlight"] is True and p1["captions"] is True and p1["preset"] == "short"

    p2 = jarvis_commands.parse_video_edit("edit this clip as a youtube short slow mo from 5 to 20")
    assert p2 is not None and p2["highlight"] is False and p2["preset"] == "short"
    assert p2["speed"] == 0.5 and p2["start_sec"] == 5.0 and p2["end_sec"] == 20.0

    vid = tmp_path / "clutch.mp4"
    vid.write_bytes(b"mp4")
    with (
        patch("jarvis_whatsapp_call.get_staged_file", return_value={"path": str(vid), "name": vid.name}),
        patch.object(he, "create_highlight_reel", return_value={"ok": True, "mode_used": "local", "segments": [{}], "output_path": "clips/out.mp4", "warnings": []}) as m_hl,
    ):
        r = jarvis_commands.try_execute("make highlights of this clip")
    assert r["handled"] is True and r["ok"] is True and r["action"] == "video_highlight"
    m_hl.assert_called_once()

    with patch("jarvis_whatsapp_call.get_staged_file", return_value=None):
        r_missing = jarvis_commands.try_execute("edit this video as a short")
    assert r_missing["handled"] is True and r_missing["ok"] is False
    assert "+ FILE" in r_missing["reply"]

