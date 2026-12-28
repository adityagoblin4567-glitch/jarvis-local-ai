"""AI Highlight Editor: local audio-spike detector, optional Gemini video picker,
optional faster-whisper auto-captions, and FFmpeg multi-segment montage renderer.

All heavy dependencies (google-genai, faster-whisper, ffmpeg) are optional/lazy
so importing this module never breaks Jarvis startup.
"""
from __future__ import annotations

import math
import shutil
import struct
import subprocess
import time
from pathlib import Path
from typing import Optional

from jarvis_config import JARVIS_DIR, get_env
from jarvis_utils import extract_json_object, get_logger

_log = get_logger("JarvisHighlight")


def probe_duration(video_path: str) -> Optional[float]:
    """Return video duration in seconds via ffprobe, or None if unavailable."""
    if not shutil.which("ffprobe"):
        return None
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            return None
        val = float((proc.stdout or "").strip())
        return round(val, 3) if math.isfinite(val) and val > 0 else None
    except Exception:
        return None


def has_audio_stream(video_path: str) -> bool:
    """Return False only when ffprobe confirms the file has no audio stream."""
    if not shutil.which("ffprobe"):
        return True
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            return True
        return bool((proc.stdout or "").strip())
    except Exception:
        return True


def compute_rms_buckets(pcm_s16le: bytes, sample_rate: int = 8000, bucket_sec: float = 1.0) -> list[float]:
    """Compute RMS loudness energy per bucket from raw signed 16-bit mono PCM bytes."""
    if not pcm_s16le or sample_rate <= 0 or bucket_sec <= 0:
        return []
    n_total = len(pcm_s16le) // 2
    if n_total == 0:
        return []
    bucket_samples = max(1, int(sample_rate * bucket_sec))
    trimmed = pcm_s16le[: n_total * 2]
    samples = struct.unpack(f"<{n_total}h", trimmed)
    buckets: list[float] = []
    for i in range(0, n_total, bucket_samples):
        chunk = samples[i : i + bucket_samples]
        if not chunk:
            continue
        mean_sq = sum(s * s for s in chunk) / len(chunk)
        buckets.append(math.sqrt(mean_sq))
    return buckets


def merge_segments(segments: list[dict], merge_gap: float = 1.5, duration: Optional[float] = None) -> list[dict]:
    """Sort, clamp, and merge overlapping or adjacent highlight segments."""
    cleaned: list[dict] = []
    for seg in segments:
        try:
            st = max(0.0, float(seg.get("start", 0.0)))
            en = float(seg.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        if duration is not None:
            en = min(en, float(duration))
        if en <= st:
            continue
        cleaned.append({
            "start": round(st, 2),
            "end": round(en, 2),
            "score": round(float(seg.get("score", 0.5)), 3),
            "label": str(seg.get("label") or "Highlight")[:80],
            "reason": str(seg.get("reason") or "")[:160],
        })
    if not cleaned:
        return []
    cleaned.sort(key=lambda x: x["start"])
    merged: list[dict] = [cleaned[0]]
    for seg in cleaned[1:]:
        prev = merged[-1]
        if seg["start"] <= prev["end"] + merge_gap:
            prev["end"] = round(max(prev["end"], seg["end"]), 2)
            if seg["score"] > prev["score"]:
                prev["score"] = seg["score"]
                prev["label"] = seg["label"]
                prev["reason"] = seg["reason"]
        else:
            merged.append(seg)
    return merged


def pick_peaks_from_rms(
    rms: list[float],
    bucket_sec: float = 1.0,
    pre_pad: float = 3.0,
    post_pad: float = 3.0,
    max_clips: int = 5,
    duration: Optional[float] = None,
) -> list[dict]:
    """Select the strongest non-overlapping loudness spikes from RMS buckets."""
    if not rms:
        return []
    mean_val = sum(rms) / len(rms)
    variance = sum((x - mean_val) ** 2 for x in rms) / len(rms)
    std_val = math.sqrt(variance)
    threshold = mean_val + max(std_val * 0.85, 1.0)
    peak_max = max(rms) or 1.0

    # Local peak candidates sorted strongest first
    candidates: list[tuple[float, int]] = []
    for idx, val in enumerate(rms):
        left = rms[idx - 1] if idx > 0 else -1.0
        right = rms[idx + 1] if idx + 1 < len(rms) else -1.0
        if val >= threshold and val >= left and val >= right:
            candidates.append((val, idx))
    if not candidates:
        # Fallback: take top buckets evenly spaced so we still return usable highlights
        ranked = sorted(((val, idx) for idx, val in enumerate(rms)), reverse=True)
        candidates = ranked[: max(1, max_clips * 2)]

    candidates.sort(key=lambda x: x[0], reverse=True)
    chosen: list[dict] = []
    min_center_dist = max(pre_pad + post_pad, 4.0)
    for val, idx in candidates:
        center = (idx + 0.5) * bucket_sec
        if any(abs(center - c["_center"]) < min_center_dist for c in chosen):
            continue
        chosen.append({
            "_center": center,
            "start": max(0.0, center - pre_pad),
            "end": center + post_pad,
            "score": round(min(1.0, val / peak_max), 3),
            "label": "Peak Moment",
            "reason": f"Audio spike ({val / peak_max:.0%} of peak)",
        })
        if len(chosen) >= max(1, int(max_clips)):
            break

    for c in chosen:
        c.pop("_center", None)
    return merge_segments(chosen, merge_gap=1.0, duration=duration)


def detect_highlights_local(
    video_path: str,
    max_clips: int = 5,
    pre_pad: float = 3.0,
    post_pad: float = 3.0,
    bucket_sec: float = 1.0,
) -> dict:
    """Detect highlights offline using FFmpeg audio loudness spikes."""
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "FFmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"}
    src = Path(video_path)
    if not src.exists():
        return {"ok": False, "error": f"Input video not found: {video_path}"}

    duration = probe_duration(str(src))
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error",
                "-i", str(src),
                "-vn", "-ac", "1", "-ar", "8000",
                "-f", "s16le", "pipe:1",
            ],
            capture_output=True,
            timeout=180,
        )
        rms = compute_rms_buckets(proc.stdout or b"", sample_rate=8000, bucket_sec=bucket_sec) if proc.returncode == 0 else []
    except Exception as exc:
        _log.warning("Local audio scan failed: %s", exc)
        rms = []

    segments = pick_peaks_from_rms(
        rms,
        bucket_sec=bucket_sec,
        pre_pad=pre_pad,
        post_pad=post_pad,
        max_clips=max_clips,
        duration=duration,
    )
    if not segments:
        # No audio track: pick a single clean intro clip up to 15s
        end = min(duration, 15.0) if duration else 15.0
        segments = [{"start": 0.0, "end": round(end, 2), "score": 0.5, "label": "Clip", "reason": "No audio detected"}]

    return {
        "ok": True,
        "mode_used": "local",
        "duration": duration,
        "segments": segments,
        "title": f"{src.stem} Highlights",
    }


def detect_highlights_gemini(
    video_path: str,
    max_clips: int = 5,
    prompt_hint: str = "",
) -> dict:
    """Use Gemini Video API (optional, uses GEMINI_API_KEY) to pick best highlight timestamps."""
    api_key = get_env("GEMINI_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "error": "GEMINI_API_KEY is not set in .env."}
    src = Path(video_path)
    if not src.exists():
        return {"ok": False, "error": f"Input video not found: {video_path}"}
    try:
        from google import genai
    except ImportError:
        return {"ok": False, "error": "Missing google-genai package."}

    duration = probe_duration(str(src))
    client = genai.Client(api_key=api_key)
    uploaded = None
    try:
        uploaded = client.files.upload(file=str(src))
        deadline = time.time() + 180.0
        while getattr(getattr(uploaded, "state", None), "name", "") == "PROCESSING" and time.time() < deadline:
            time.sleep(2.0)
            uploaded = client.files.get(name=uploaded.name)
        if getattr(getattr(uploaded, "state", None), "name", "") == "FAILED":
            return {"ok": False, "error": "Gemini failed to process the video file."}

        extra = f"\nExtra context: {prompt_hint.strip()}" if prompt_hint.strip() else ""
        ask = (
            f"Watch this video and pick up to {int(max_clips)} best highlight moments for a high-retention Short/reel."
            f"{extra}\n"
            "Return ONLY valid JSON with this exact shape:\n"
            '{"title": "short catchy title", "segments": [{"start": 12.5, "end": 22.0, "score": 0.95, "label": "Clutch", "reason": "brief reason"}]}'
        )
        model_name = get_env("GEMINI_MODEL", "gemini-2.5-flash")
        resp = client.models.generate_content(model=model_name, contents=[uploaded, ask])
        parsed = extract_json_object(getattr(resp, "text", "") or "")
        if not parsed or not isinstance(parsed.get("segments"), list):
            return {"ok": False, "error": "Gemini did not return valid highlight JSON."}
        segs = merge_segments(parsed["segments"], merge_gap=1.0, duration=duration)[: max(1, int(max_clips))]
        if not segs:
            return {"ok": False, "error": "Gemini returned no usable highlight timestamps."}
        return {
            "ok": True,
            "mode_used": "gemini",
            "duration": duration,
            "segments": segs,
            "title": str(parsed.get("title") or f"{src.stem} Highlights")[:100],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if uploaded is not None:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass


def detect_highlights(
    video_path: str,
    mode: str = "auto",
    max_clips: int = 5,
    pre_pad: float = 3.0,
    post_pad: float = 3.0,
    prompt_hint: str = "",
) -> dict:
    """Detect highlights using 'auto', 'gemini', or 'local' mode."""
    m = (mode or "auto").strip().lower()
    if m not in ("auto", "gemini", "local"):
        raise ValueError("mode must be one of: auto, gemini, local")

    if m == "gemini":
        return detect_highlights_gemini(video_path, max_clips=max_clips, prompt_hint=prompt_hint)

    if m == "auto" and get_env("GEMINI_API_KEY", "").strip():
        src = Path(video_path)
        size_mb = src.stat().st_size / (1024 * 1024) if src.exists() else 0.0
        if size_mb <= 150.0:
            res = detect_highlights_gemini(video_path, max_clips=max_clips, prompt_hint=prompt_hint)
            if res.get("ok"):
                return res
            fallback = detect_highlights_local(video_path, max_clips=max_clips, pre_pad=pre_pad, post_pad=post_pad)
            fallback["fallback_reason"] = res.get("error", "Gemini unavailable")
            return fallback

    return detect_highlights_local(video_path, max_clips=max_clips, pre_pad=pre_pad, post_pad=post_pad)


def _format_srt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - math.floor(sec)) * 1000))
    if ms >= 1000:
        ms = 999
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _escape_ffmpeg_subtitle_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's subtitles=... filter (Windows + POSIX)."""
    s = str(path.resolve()).replace("\\", "/")
    s = s.replace(":", "\\:").replace("'", "\\'")
    return s


def generate_srt_captions(video_path: str, srt_path: Optional[str] = None, model_size: str = "base") -> dict:
    """Optional offline auto-caption generator using faster-whisper."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return {
            "ok": False,
            "error": "faster-whisper not installed. Optional install: pip install faster-whisper",
        }
    src = Path(video_path)
    if not src.exists():
        return {"ok": False, "error": f"Video not found: {video_path}"}
    out = Path(srt_path) if srt_path else src.with_suffix(".srt")
    try:
        model = WhisperModel(model_size, device="auto", compute_type="int8")
        segs, _info = model.transcribe(str(src), vad_filter=True)
        lines: list[str] = []
        idx = 1
        for seg in segs:
            txt = (seg.text or "").strip()
            if not txt:
                continue
            lines.append(f"{idx}\n{_format_srt_ts(seg.start)} --> {_format_srt_ts(seg.end)}\n{txt}\n")
            idx += 1
        if not lines:
            return {"ok": False, "error": "No speech detected for captions."}
        out.write_text("\n".join(lines), encoding="utf-8")
        return {"ok": True, "srt_path": str(out), "cue_count": idx - 1}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def build_highlight_montage_cmd(
    input_path: str,
    segments: list[dict],
    preset: str = "short",
    color_boost: bool = True,
    normalize_audio: bool = True,
    music_path: Optional[str] = None,
    music_volume: float = 0.18,
    srt_path: Optional[str] = None,
    output_path: Optional[str] = None,
    has_audio: Optional[bool] = None,
) -> list[str]:
    """Build a single FFmpeg filter_complex command to concat highlight segments into a polished MP4."""
    if not segments:
        raise ValueError("segments must contain at least one highlight")
    preset_key = (preset or "short").strip().lower()
    if preset_key not in ("short", "youtube", "clean"):
        raise ValueError("preset must be one of: short, youtube, clean")
    mvol = float(music_volume)
    if mvol < 0.0 or mvol > 1.0:
        raise ValueError("music_volume must be between 0 and 1")

    clean_segs = merge_segments(segments, merge_gap=0.0)
    if not clean_segs:
        raise ValueError("no valid highlight segments provided")

    src = Path(input_path)
    src_has_audio = has_audio_stream(str(src)) if has_audio is None else bool(has_audio)
    if output_path:
        dst = Path(output_path)
    else:
        clips_dir = JARVIS_DIR / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        dst = clips_dir / f"{src.stem}_highlights_{preset_key}.mp4"

    total_dur = sum(max(0.0, seg["end"] - seg["start"]) for seg in clean_segs)
    cmd = ["ffmpeg", "-y", "-i", str(src)]
    has_music = bool(music_path and str(music_path).strip())
    if has_music:
        cmd += ["-stream_loop", "-1", "-t", f"{max(0.1, total_dur):.3f}", "-i", str(Path(str(music_path).strip()))]

    fc_parts: list[str] = []
    concat_inputs: list[str] = []
    for i, seg in enumerate(clean_segs):
        st = seg["start"]
        en = seg["end"]
        fc_parts.append(f"[0:v]trim=start={st:.2f}:end={en:.2f},setpts=PTS-STARTPTS[v{i}]")
        if src_has_audio:
            fc_parts.append(f"[0:a]atrim=start={st:.2f}:end={en:.2f},asetpts=PTS-STARTPTS[a{i}]")
            concat_inputs.append(f"[v{i}][a{i}]")
        else:
            concat_inputs.append(f"[v{i}]")

    n = len(clean_segs)
    if src_has_audio:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1[vc][ac]")
    else:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0[vc]")

    v_post: list[str] = []
    if preset_key == "short":
        v_post.append("scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920")
    elif preset_key == "youtube":
        v_post.append("scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2")
    if color_boost:
        v_post.append("eq=contrast=1.08:saturation=1.18:brightness=0.02")
    if total_dur >= 1.2:
        v_post.append("fade=t=in:st=0:d=0.30")
        v_post.append(f"fade=t=out:st={max(0.0, total_dur - 0.35):.2f}:d=0.35")
    if srt_path and str(srt_path).strip():
        esc = _escape_ffmpeg_subtitle_path(Path(str(srt_path).strip()))
        v_post.append(
            f"subtitles='{esc}':force_style='FontSize=18,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Alignment=2,MarginV=60'"
        )
    v_chain = ",".join(v_post) if v_post else "null"
    fc_parts.append(f"[vc]{v_chain}[vout]")

    maps = ["-map", "[vout]"]
    if src_has_audio:
        a_post: list[str] = []
        if normalize_audio:
            a_post.append("loudnorm=I=-14:TP=-1.5:LRA=11")
        if total_dur >= 1.2:
            a_post.append("afade=t=in:st=0:d=0.25")
            a_post.append(f"afade=t=out:st={max(0.0, total_dur - 0.35):.2f}:d=0.35")
        a_chain = ",".join(a_post) if a_post else "anull"
        if has_music:
            fc_parts.append(f"[ac]{a_chain},aresample=44100,aformat=channel_layouts=stereo[amain]")
            fc_parts.append(f"[1:a]volume={mvol:.2f},aresample=44100,aformat=channel_layouts=stereo[abg]")
            fc_parts.append("[amain][abg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]")
        else:
            fc_parts.append(f"[ac]{a_chain}[aout]")
        maps += ["-map", "[aout]"]
    elif has_music:
        fc_parts.append(f"[1:a]volume={mvol:.2f},aresample=44100,aformat=channel_layouts=stereo,atrim=0:{max(0.1, total_dur):.3f}[aout]")
        maps += ["-map", "[aout]"]

    cmd += ["-filter_complex", ";".join(fc_parts), *maps]
    cmd += [
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
    ]
    if src_has_audio or has_music:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd


def create_highlight_reel(
    input_path: str,
    mode: str = "auto",
    preset: str = "short",
    max_clips: int = 5,
    pre_pad: float = 3.0,
    post_pad: float = 3.0,
    color_boost: bool = True,
    normalize_audio: bool = True,
    burn_captions: bool = False,
    music_path: Optional[str] = None,
    music_volume: float = 0.18,
    prompt_hint: str = "",
    segments: Optional[list[dict]] = None,
    output_path: Optional[str] = None,
) -> dict:
    """End-to-end highlight reel pipeline: detect -> render montage -> optional auto-captions."""
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "FFmpeg not found on PATH. Install via: winget install Gyan.FFmpeg"}
    src = Path(input_path)
    if not src.exists():
        return {"ok": False, "error": f"Input video not found: {input_path}"}
    if music_path and not Path(music_path).exists():
        return {"ok": False, "error": f"Music file not found: {music_path}"}

    warnings: list[str] = []
    mode_used = "manual"
    title = f"{src.stem} Highlights"
    if segments:
        chosen = merge_segments(segments, merge_gap=0.0, duration=probe_duration(str(src)))
    else:
        det = detect_highlights(
            str(src),
            mode=mode,
            max_clips=max_clips,
            pre_pad=pre_pad,
            post_pad=post_pad,
            prompt_hint=prompt_hint,
        )
        if not det.get("ok"):
            return det
        chosen = det["segments"]
        mode_used = det.get("mode_used", mode)
        title = det.get("title", title)
        if det.get("fallback_reason"):
            warnings.append(f"Gemini skipped ({det['fallback_reason']}); used local audio detection.")

    if not chosen:
        return {"ok": False, "error": "No highlight segments found."}

    try:
        cmd = build_highlight_montage_cmd(
            input_path=str(src),
            segments=chosen,
            preset=preset,
            color_boost=color_boost,
            normalize_audio=normalize_audio,
            music_path=music_path,
            music_volume=music_volume,
            output_path=output_path,
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[-800:]}
        out_file = cmd[-1]
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    captions_path: Optional[str] = None
    if burn_captions:
        cap = generate_srt_captions(out_file)
        if cap.get("ok"):
            srt_file = cap["srt_path"]
            captions_path = srt_file
            captioned_out = str(Path(out_file).with_name(f"{Path(out_file).stem}_captioned.mp4"))
            try:
                esc = _escape_ffmpeg_subtitle_path(Path(srt_file))
                burn_cmd = [
                    "ffmpeg", "-y", "-i", out_file,
                    "-vf", f"subtitles='{esc}':force_style='FontSize=18,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Alignment=2,MarginV=60'",
                    "-c:a", "copy", "-movflags", "+faststart",
                    captioned_out,
                ]
                bproc = subprocess.run(burn_cmd, capture_output=True, text=True, timeout=300)
                if bproc.returncode == 0:
                    out_file = captioned_out
                else:
                    warnings.append("Generated .srt captions, but burning them into video failed.")
            except Exception as exc:
                warnings.append(f"Caption burn failed: {exc}")
        else:
            warnings.append(cap.get("error", "Auto-captions unavailable."))

    return {
        "ok": True,
        "output_path": out_file,
        "preset": preset,
        "mode_used": mode_used,
        "title": title,
        "segments": chosen,
        "captions_path": captions_path,
        "warnings": warnings,
    }
