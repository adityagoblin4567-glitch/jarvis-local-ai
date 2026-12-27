import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jarvis_brain
import jarvis_hud_api
import jarvis_pdf
import jarvis_security
from jarvis_config import get_env, get_int
from jarvis_utils import get_logger, parse_content_length, redact_secrets

HOST = get_env("JARVIS_API_HOST", "127.0.0.1")
PORT = get_int("JARVIS_API_PORT", 8095)
MODEL_ID = "jarvis-local"
MAX_BODY_BYTES = 16 * 1024 * 1024
BRAIN_LOCK = threading.Lock()
FENCE = "`" * 3
_log = get_logger("JarvisAPI")


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
        return "\n".join(parts)
    return str(content or "")


def _extract_images(content) -> list[str]:
    urls: list[str] = []
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image_url":
                img_obj = item.get("image_url")
                if isinstance(img_obj, dict) and img_obj.get("url"):
                    urls.append(str(img_obj["url"]))
                elif isinstance(img_obj, str) and img_obj:
                    urls.append(img_obj)
    return urls


def _extract_uploaded_doc_context(messages: list[dict]) -> str:
    """Detect PDF/file RAG context injected by Open WebUI into system messages."""
    doc_markers = (
        "<context>",
        "### context",
        "<source",
        "use the following context",
        "provided context",
        "context:",
    )
    chunks: list[str] = []
    for m in messages:
        if m.get("role") != "system":
            continue
        txt = _extract_text(m.get("content", "")).strip()
        if not txt:
            continue
        low = txt.lower()
        if len(txt) >= 350 and any(mk in low for mk in doc_markers):
            chunks.append(txt)
    return "\n\n".join(chunks)


def _is_webui_background_task(messages: list[dict]) -> bool:
    combined = "\n".join(_extract_text(m.get("content", "")) for m in messages).lower()
    markers = (
        "### task:",
        "generate a concise, 3-5 word title",
        "suggest 3-5 relevant follow-up",
        "generate 1-3 broad tags",
        "create a concise",
        "summarizing the chat history",
    )
    return any(marker in combined for marker in markers)


def _format_for_webui(text: str) -> str:
    lines = (text or "").splitlines()
    out = []
    in_block = False

    for line in lines:
        is_box = line.startswith("+-") or line.startswith("| ") or line.startswith("  (")
        if is_box and not in_block:
            out.append(FENCE + "text")
            in_block = True
        elif not is_box and in_block:
            out.append(FENCE)
            in_block = False
        out.append(line)

    if in_block:
        out.append(FENCE)
    return "\n".join(out)


def _run_jarvis(messages: list[dict]) -> str:
    if not messages:
        return "Hello! How can I help?"

    # Route Open WebUI background tasks (chat title, tags, follow-ups) directly to MiniCPM-o
    # so they never accidentally trigger WhatsApp, Gmail, Calendar, or Memory actions.
    if _is_webui_background_task(messages):
        sys_msg = ""
        user_parts = []
        for m in messages:
            role = m.get("role", "")
            txt = _extract_text(m.get("content", "")).strip()
            if role == "system":
                sys_msg = txt
            elif txt:
                user_parts.append(txt)
        try:
            return jarvis_brain.ask_llm(
                sys_msg or "Follow the task instructions concisely.",
                "\n\n".join(user_parts),
                0.2,
                max_tokens=160,
            )
        except Exception:
            return "{}"

    # Extract the latest user turn (text + any Open WebUI uploaded images)
    user_text = ""
    user_images: list[str] = []
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content", "")
            user_text = _extract_text(content).strip()
            user_images = _extract_images(content)
            break

    if not user_text and not user_images:
        return "I didn't receive a message."
    if not user_text and user_images:
        user_text = "Describe what is in this image and read any important text or details."

    uploaded_doc_ctx = _extract_uploaded_doc_context(messages)
    if uploaded_doc_ctx and not user_images:
        with BRAIN_LOCK:
            try:
                _log.info("intent=webui_pdf_upload (%d chars)", len(uploaded_doc_ctx))
                reply = jarvis_pdf.answer_uploaded_context(user_text, uploaded_doc_ctx)
            except Exception as e:
                reply = f"Error reading uploaded document context: {e}"
        return _format_for_webui(reply)

    with BRAIN_LOCK:
        try:
            reply = jarvis_brain.handle(user_text, images=user_images)
        except Exception as e:
            reply = f"Jarvis encountered an error (make sure llama-server is running on port 8080): {e}"

    return _format_for_webui(reply)


class JarvisAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if args and any(p in str(args[0]) for p in ("/hud/telemetry", "/hud/gesture")):
            return
        _log.info("%s - %s", self.address_string(), redact_secrets(fmt % args))

    def _send_cors_headers(self):
        jarvis_security.send_cors(self)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if not jarvis_security.check_request(self):
            return
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self):
        if not jarvis_security.check_request(self):
            return
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/hud" or path.startswith("/hud/"):
            jarvis_hud_api.handle_get(self, path)
            return
        if path in ("", "/health"):
            self._send_json(200, {"status": "ok", "model": MODEL_ID})
            return
        if path in ("/v1/models", "/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL_ID,
                            "object": "model",
                            "created": 1733800000,
                            "owned_by": "jarvis-local-ai",
                        }
                    ],
                },
            )
            return
        self._send_json(404, {"error": f"Not found: {path}"})

    def do_POST(self):
        if not jarvis_security.check_request(self):
            return
        path = self.path.split("?", 1)[0].rstrip("/")
        if path.startswith("/hud/"):
            jarvis_hud_api.handle_post(self, path, brain_lock=BRAIN_LOCK)
            return
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": f"Not found: {path}"})
            return

        try:
            length = parse_content_length(self.headers, MAX_BODY_BYTES)
        except ValueError as e:
            self._send_json(413 if "exceeds" in str(e).lower() else 400, {"error": str(e)})
            return

        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            req = json.loads(raw_body.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("Expected JSON object")
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        messages = req.get("messages") or []
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            self._send_json(400, {"error": "'messages' must be a list of objects"})
            return
        stream = bool(req.get("stream", False))
        model_name = req.get("model") or MODEL_ID

        reply_text = _run_jarvis(messages)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if not stream:
            self._send_json(
                200,
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model_name,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply_text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                },
            )
            return

        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        # Tool-routed turns produce a complete reply; emit valid SSE framing.
        chunk1 = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_name,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": reply_text},
                    "finish_reason": None,
                }
            ],
        }
        chunk2 = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_name,
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }
            ],
        }
        try:
            self.wfile.write(f"data: {json.dumps(chunk1)}\n\n".encode("utf-8"))
            self.wfile.write(f"data: {json.dumps(chunk2)}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except BrokenPipeError:
            pass


if __name__ == "__main__":
    try:
        synced = jarvis_brain.sync_contacts()
        _log.info("Synced %d contact(s).", synced)
    except Exception as e:
        _log.warning("Contact sync skipped: %s", e)
    _log.info("Serving %s at http://%s:%d/v1", MODEL_ID, HOST, PORT)
    server = ThreadingHTTPServer((HOST, PORT), JarvisAPIHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _log.info("Stopped.")

