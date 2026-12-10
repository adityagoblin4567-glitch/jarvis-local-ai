import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jarvis_brain

HOST = "127.0.0.1"
PORT = 8095
MODEL_ID = "jarvis-local"
BRAIN_LOCK = threading.Lock()
FENCE = "`" * 3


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

    # Extract the latest user turn and pass it through the full Jarvis Brain pipeline
    user_text = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_text = _extract_text(m.get("content", "")).strip()
            break

    if not user_text:
        return "I didn't receive a message."

    with BRAIN_LOCK:
        try:
            reply = jarvis_brain.handle(user_text)
        except Exception as e:
            reply = f"Jarvis encountered an error (make sure llama-server is running on port 8080): {e}"

    return _format_for_webui(reply)


class JarvisAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[JarvisAPI] {self.address_string()} - {fmt % args}")

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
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
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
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
        path = self.path.split("?", 1)[0].rstrip("/")
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": f"Not found: {path}"})
            return

        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            req = json.loads(raw_body.decode("utf-8"))
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        messages = req.get("messages") or []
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
    print(f"[JarvisAPI] Serving {MODEL_ID} at http://{HOST}:{PORT}/v1")
    server = ThreadingHTTPServer((HOST, PORT), JarvisAPIHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[JarvisAPI] Stopped.")

