import base64
import ctypes
import io
import os
import re
import time
from pathlib import Path

import requests
from PIL import Image, ImageGrab

LLAMA_BASE = "http://127.0.0.1:8080"
LLAMA_CHAT_URL = f"{LLAMA_BASE}/v1/chat/completions"
LAST_CAPTURE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "last_vision_capture.jpg")

_DPI_INIT = False

_SCREEN_READ_PATTERNS = (
    r"\b(look|check|read|see|analyze|analyse|inspect|explain|describe|scan|solve|fix|debug|help\s+with)\b.{0,35}\b(my\s+)?(screen|monitor|display|window)\b",
    r"\bwhat(?:'s|s|\s+is)\s+(?:on\s+)?(?:my\s+)?(screen|monitor|display)\b",
    r"\b(read|explain|analyze|analyse|inspect|describe|summarize|check|solve|debug)\s+(?:the\s+|my\s+)?(?:latest|last|recent)\s+screen\s*shot\b",
    r"\b(read|explain|analyze|analyse|inspect|describe|check)\s+(?:this\s+|the\s+)?(?:error|code|diagram|graph|plot|equation|table)\s+(?:on\s+)?(?:my\s+)?screen\b",
)

_SCREEN_EXCLUDE_RE = re.compile(
    r"\b(take\s+a\s+screenshot|capture\s+screenshot|lock\s+screen|turn\s+off.*screen|shut\s+off.*screen|whatsapp)\b",
    re.IGNORECASE,
)


def _enable_dpi_awareness() -> None:
    global _DPI_INIT
    if _DPI_INIT:
        return
    _DPI_INIT = True
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def is_vision_screen_request(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low or _SCREEN_EXCLUDE_RE.search(low):
        return False
    return any(re.search(p, low) for p in _SCREEN_READ_PATTERNS)


def _pil_to_data_url(img: Image.Image, max_dim: int = 1280, quality: int = 85) -> str:
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")

    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def normalize_image_data_url(url: str, max_dim: int = 1280, quality: int = 85) -> str:
    """Downscale large data:image/... uploads so they encode fast and fit within -c 4096."""
    if not url or not url.startswith("data:image/"):
        return url
    try:
        _, b64_part = url.split(",", 1)
        raw = base64.b64decode(b64_part)
        img = Image.open(io.BytesIO(raw))
        return _pil_to_data_url(img, max_dim=max_dim, quality=quality)
    except Exception:
        return url


def capture_screen_data_url(delay_sec: float = 0.0, max_dim: int = 1280) -> tuple[str, tuple[int, int]]:
    _enable_dpi_awareness()
    if delay_sec > 0:
        time.sleep(min(delay_sec, 15.0))
    img = ImageGrab.grab(all_screens=False)
    orig_size = img.size
    try:
        os.makedirs(os.path.dirname(LAST_CAPTURE_PATH), exist_ok=True)
        img.convert("RGB").save(LAST_CAPTURE_PATH, format="JPEG", quality=85)
    except Exception:
        pass
    return _pil_to_data_url(img, max_dim=max_dim, quality=85), orig_size


def find_latest_screenshot() -> str | None:
    home = Path.home()
    dirs = [
        home / "Pictures" / "Screenshots",
        home / "OneDrive" / "Pictures" / "Screenshots",
        home / "Pictures",
        home / "Desktop",
        home / "Downloads",
    ]
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    best_path = None
    best_mtime = -1.0
    for d in dirs:
        if not d.exists() or not d.is_dir():
            continue
        in_ss = "screenshot" in str(d).lower()
        try:
            with os.scandir(d) as it:
                for entry in it:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    ext = os.path.splitext(entry.name)[1].lower()
                    if ext not in exts:
                        continue
                    if not in_ss and "screenshot" not in entry.name.lower() and "capture" not in entry.name.lower():
                        continue
                    mt = entry.stat(follow_symlinks=False).st_mtime
                    if mt > best_mtime:
                        best_mtime = mt
                        best_path = entry.path
        except OSError:
            continue
    return best_path


def encode_image_file(path: str, max_dim: int = 1280) -> str:
    img = Image.open(path)
    return _pil_to_data_url(img, max_dim=max_dim, quality=85)


def check_llama_vision_ready() -> tuple[bool, str]:
    try:
        r = requests.get(f"{LLAMA_BASE}/props", timeout=4)
        if r.status_code != 200:
            return False, f"llama /props returned HTTP {r.status_code}"
        props = r.json()
        modalities = props.get("modalities") or {}
        if modalities.get("vision") is True:
            return True, "ok"
        return False, (
            "MiniCPM-o 4.5 on port 8080 is currently running in text-only mode (`modalities.vision=False`). "
            "Restart Jarvis via `Stop-Jarvis.exe` -> `Jarvis.exe` so `start_llama.ps1` loads `--mmproj MiniCPM-o-4_5-vision-F16.gguf`."
        )
    except Exception as e:
        return False, f"Cannot reach llama server on port 8080: {e}"


def ask_vision_llm(
    user_text: str,
    image_urls: list[str],
    system_prompt: str = "",
    temperature: float = 0.2,
    max_tokens: int = 1200,
) -> str:
    ready, reason = check_llama_vision_ready()
    if not ready:
        return reason

    prompt_text = (user_text or "").strip() or "Describe what is in this image and read any important text or details."
    sys_msg = system_prompt or (
        "You are Jarvis, a sharp multimodal desktop assistant. "
        "Inspect the provided image(s) carefully. Transcribe exact error messages, code, numbers, or labels when relevant, "
        "and give clear, directly actionable answers."
    )

    # Put image block(s) before text (MiniCPM-o native ordering)
    content_parts: list[dict] = []
    for url in image_urls[:3]:
        norm_url = normalize_image_data_url(url, max_dim=1280, quality=85)
        content_parts.append({"type": "image_url", "image_url": {"url": norm_url}})
    content_parts.append({"type": "text", "text": prompt_text})

    payload = {
        "model": "MiniCPM-o-4_5",
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": content_parts},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    t0 = time.perf_counter()
    try:
        r = requests.post(LLAMA_CHAT_URL, json=payload, timeout=180)
        if r.status_code != 200:
            return f"Vision server error (HTTP {r.status_code}): {r.text[:300]}"
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish = choice.get("finish_reason")
        usage = data.get("usage") or {}

        content = (msg.get("content") or "").strip()
        reasoning = (msg.get("reasoning_content") or "").strip()

        # Strip raw <think>...</think> blocks if model emitted inline tags
        if "<think>" in content and "</think>" in content:
            cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
            if cleaned:
                content = cleaned

        print(
            f"[Vision] {time.perf_counter()-t0:.2f}s | finish={finish} | "
            f"prompt_tok={usage.get('prompt_tokens')} comp_tok={usage.get('completion_tokens')} | "
            f"content_len={len(content)} reasoning_len={len(reasoning)}"
        )

        if content:
            return content
        if reasoning:
            return f"_Model returned reasoning without final summary:_\n\n{reasoning}"
        return f"I inspected the image, but the model returned an empty response (finish_reason={finish}, usage={usage})."
    except requests.Timeout:
        return "Vision inference timed out on port 8080 (try a smaller image or simpler question)."
    except Exception as e:
        return f"Vision request failed: {e}"



def handle_vision_request(text: str, images: list[str] | None = None) -> str:
    # Case 1: Image(s) uploaded directly in Open WebUI
    if images:
        return ask_vision_llm(text, images)

    low = (text or "").lower()

    # Case 2: Inspect latest saved screenshot file
    if re.search(r"\b(latest|last|recent)\s+screen\s*shot\b", low):
        ss_path = find_latest_screenshot()
        if not ss_path:
            return "No saved screenshot found in Pictures/Screenshots, Desktop, or Downloads."
        data_url = encode_image_file(ss_path, max_dim=1280)
        ans = ask_vision_llm(text, [data_url])
        return f"_Analyzed `{os.path.basename(ss_path)}`_\n\n{ans}"

    # Case 3: Live desktop screen capture (optional delay: "in 4 seconds" / "after 5 sec")
    delay_sec = 0.0
    m_delay = re.search(r"\b(?:in|after|wait)\s+(\d{1,2})\s*(?:s|sec|secs|second|seconds)\b", low)
    if m_delay:
        delay_sec = float(m_delay.group(1))

    data_url, (w, h) = capture_screen_data_url(delay_sec=delay_sec, max_dim=1280)
    ans = ask_vision_llm(
        text,
        [data_url],
        system_prompt=(
            "You are Jarvis looking at a live screenshot of the user's Windows desktop. "
            "Focus on the main active content (code, terminal errors, browser page, diagrams, or dialogs). "
            "Ignore the Open WebUI chat window itself unless the user specifically asks about it."
        ),
    )
    return f"_Captured screen ({w}x{h})_\n\n{ans}"
