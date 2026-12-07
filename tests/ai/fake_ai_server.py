"""A local HTTP server that speaks the wire formats of the supported AI APIs (for tests only).

It checks authentication headers exactly like the real services do, so adapters are exercised over
real HTTP without any real account. Special model names trigger failure modes:

* ``rate-limited``  → 429 with Retry-After: 0 (always)
* ``flaky``         → 503 on the first call, then success
* ``slow``          → waits 3 s before answering (timeouts, cancellation, GUI responsiveness)
* ``drip``          → streams 40 chunks with 50 ms pauses (cancellation mid-stream)
* any name not in MODELS → the provider's own "model not found" error
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

GOOD_KEY = "sk-test-GOOD-0123456789abcdef"
GEMINI_KEY = "AIzaTESTKEY0123456789abcdefghijklmnopqrs"
MODELS = ["good-model", "rate-limited", "flaky", "slow", "drip", "llama3.2:latest"]
REPLY = "Hello from the fake provider."


class FakeAIServer:
    def __init__(self):
        self.requests: list[dict] = []
        self.counters: dict[str, int] = {}
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # quiet
                pass

            def _body(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                return json.loads(raw) if raw else {}

            def _send(self, status: int, payload, headers: dict | None = None) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _start_stream(self, ctype: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def _write(self, text: str) -> None:
                self.wfile.write(text.encode())
                self.wfile.flush()

            def do_GET(self):
                server._record(self, None)
                self._route("GET", None)

            def do_POST(self):
                body = self._body()
                server._record(self, body)
                self._route("POST", body)

            # -- routing ------------------------------------------------------------------------------
            def _route(self, method: str, body: dict | None) -> None:
                path = urlsplit(self.path).path
                if path.startswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "http://example.com/steal")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if path.startswith("/v1beta/"):
                    return self._gemini(method, path, body)
                if path.startswith("/api/"):
                    return self._ollama(method, path, body)
                if self.headers.get("x-api-key") is not None or path == "/v1/messages":
                    return self._anthropic(method, path, body)
                if path.startswith("/v1/") or path.startswith("/deepseek/") or path.startswith("/or/"):
                    return self._openai(method, path, body)
                self._send(404, {"error": "no route"})

            # -- failure modes shared by all formats ------------------------------------------------
            def _special(self, model: str) -> bool:
                if model == "rate-limited":
                    self._send(429, {"error": {"message": "Rate limit reached", "type": "rate_limit_error"}},
                               {"Retry-After": "0"})
                    return True
                if model == "flaky" and server._bump("flaky") == 1:
                    self._send(503, {"error": {"message": "temporarily overloaded"}})
                    return True
                if model == "slow":
                    time.sleep(3)
                return False

            # -- OpenAI-compatible -------------------------------------------------------------------
            def _openai(self, method, path, body):
                if self.headers.get("Authorization") != f"Bearer {GOOD_KEY}":
                    return self._send(401, {"error": {"message": "Incorrect API key provided: sk-tes***",
                                                      "type": "invalid_request_error", "code": "invalid_api_key"}})
                if path.endswith("/models"):
                    return self._send(200, {"object": "list", "data": [
                        {"id": m, "object": "model", "name": m.title(), "context_length": 8192,
                         "pricing": {"prompt": "0.000001", "completion": "0.000002"}} for m in MODELS]})
                if not path.endswith("/chat/completions"):
                    return self._send(404, {"error": {"message": "Unknown request URL"}})
                model = body.get("model")
                if model not in MODELS:
                    return self._send(404, {"error": {"message": f"The model `{model}` does not exist",
                                                      "type": "invalid_request_error", "code": "model_not_found"}})
                if self._special(model):
                    return
                usage = {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}
                if (body.get("usage") or {}).get("include"):
                    usage["cost"] = 0.000123
                if body.get("stream"):
                    self._start_stream("text/event-stream")
                    words = ["Hello", " from", " the", " fake", " provider."] if model != "drip" else ["x"] * 40
                    self._write(": keep-alive comment\n\n")
                    for w in words:
                        chunk = {"id": "c1", "model": model, "choices": [{"index": 0, "delta": {"content": w}}]}
                        self._write(f"data: {json.dumps(chunk)}\n\n")
                        if model == "drip":
                            time.sleep(0.05)
                    final = {"id": "c1", "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                    self._write(f"data: {json.dumps(final)}\n\n")
                    if (body.get("stream_options") or {}).get("include_usage") or "cost" in usage:
                        self._write(f"data: {json.dumps({'id': 'c1', 'choices': [], 'usage': usage})}\n\n")
                    self._write("data: [DONE]\n\n")
                    return
                self._send(200, {"id": "c1", "model": model, "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": REPLY}, "finish_reason": "stop"}],
                    "usage": usage})

            # -- Anthropic -----------------------------------------------------------------------------
            def _anthropic(self, method, path, body):
                if self.headers.get("anthropic-version") != "2023-06-01":
                    return self._send(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                                       "message": "anthropic-version header is required"}})
                if self.headers.get("x-api-key") != GOOD_KEY:
                    return self._send(401, {"type": "error", "error": {"type": "authentication_error",
                                                                       "message": "invalid x-api-key"}})
                if path == "/v1/models":
                    return self._send(200, {"data": [{"id": m, "display_name": m.upper(), "type": "model"}
                                                     for m in MODELS], "has_more": False})
                model = body.get("model")
                if "max_tokens" not in body or "system" in [m["role"] for m in body.get("messages", [])]:
                    return self._send(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                                       "message": "bad request shape"}})
                if model not in MODELS:
                    return self._send(404, {"type": "error", "error": {"type": "not_found_error",
                                                                       "message": f"model: {model}"}})
                if self._special(model):
                    return
                if body.get("stream"):
                    self._start_stream("text/event-stream")
                    ev = [("message_start", {"type": "message_start", "message": {"model": model, "usage": {"input_tokens": 21}}}),
                          ("content_block_start", {"type": "content_block_start", "index": 0,
                                                   "content_block": {"type": "text", "text": ""}})]
                    for w in (["Hello", " from", " Claude."] if model != "drip" else ["x"] * 40):
                        ev.append(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                           "delta": {"type": "text_delta", "text": w}}))
                    ev += [("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                              "usage": {"output_tokens": 5}}),
                           ("message_stop", {"type": "message_stop"})]
                    for name, payload in ev:
                        self._write(f"event: {name}\ndata: {json.dumps(payload)}\n\n")
                        if model == "drip":
                            time.sleep(0.05)
                    return
                self._send(200, {"type": "message", "model": model, "role": "assistant", "stop_reason": "end_turn",
                                 "content": [{"type": "text", "text": "Hello from Claude."}],
                                 "usage": {"input_tokens": 21, "output_tokens": 5}})

            # -- Gemini --------------------------------------------------------------------------------
            def _gemini(self, method, path, body):
                if "key=" in (urlsplit(self.path).query or ""):
                    return self._send(400, {"error": {"code": 400, "message": "key must not be in the URL (test)"}})
                if self.headers.get("x-goog-api-key") != GEMINI_KEY:
                    return self._send(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                                      "status": "INVALID_ARGUMENT",
                                                      "details": [{"reason": "API_KEY_INVALID"}]}})
                if path == "/v1beta/models":
                    return self._send(200, {"models": [
                        {"name": f"models/{m}", "displayName": m, "inputTokenLimit": 32768,
                         "supportedGenerationMethods": ["generateContent"]} for m in MODELS] +
                        [{"name": "models/embedder", "supportedGenerationMethods": ["embedContent"]}]})
                model, _, action = path.removeprefix("/v1beta/models/").partition(":")
                if model not in MODELS:
                    return self._send(404, {"error": {"code": 404, "status": "NOT_FOUND",
                                                      "message": f"models/{model} is not found"}})
                if self._special(model):
                    return
                if body.get("contents", [{}])[0].get("role") not in ("user", "model"):
                    return self._send(400, {"error": {"code": 400, "message": "bad role"}})
                usage = {"promptTokenCount": 9, "candidatesTokenCount": 4, "totalTokenCount": 13}
                if action == "streamGenerateContent":
                    qs = parse_qs(urlsplit(self.path).query)
                    if qs.get("alt") != ["sse"]:
                        return self._send(400, {"error": {"message": "alt=sse expected"}})
                    self._start_stream("text/event-stream")
                    parts = ["Hello", " from", " Gemini."] if model != "drip" else ["x"] * 40
                    for i, w in enumerate(parts):
                        chunk = {"candidates": [{"content": {"role": "model", "parts": [{"text": w}]}}],
                                 "modelVersion": model}
                        if i == len(parts) - 1:
                            chunk["candidates"][0]["finishReason"] = "STOP"
                            chunk["usageMetadata"] = usage
                        self._write(f"data: {json.dumps(chunk)}\r\n\r\n")
                        if model == "drip":
                            time.sleep(0.05)
                    return
                self._send(200, {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hello from Gemini."}]},
                                                 "finishReason": "STOP"}], "usageMetadata": usage, "modelVersion": model})

            # -- Ollama --------------------------------------------------------------------------------
            def _ollama(self, method, path, body):
                if path == "/api/tags":
                    return self._send(200, {"models": [{"name": "llama3.2:latest", "model": "llama3.2:latest",
                                                        "details": {"parameter_size": "3.2B",
                                                                    "quantization_level": "Q4_K_M"}},
                                                       {"name": "drip:latest"}, {"name": "slow:latest"}]})
                model = body.get("model")
                if model not in ("llama3.2", "llama3.2:latest", "drip", "slow"):
                    return self._send(404, {"error": f"model '{model}' not found, try pulling it first"})
                if model == "slow":
                    time.sleep(3)
                if body.get("stream", True):
                    self._start_stream("application/x-ndjson")
                    words = ["Hello", " from", " Ollama."] if model != "drip" else ["x"] * 40
                    for w in words:
                        self._write(json.dumps({"model": model, "message": {"role": "assistant", "content": w},
                                                "done": False}) + "\n")
                        if model == "drip":
                            time.sleep(0.05)
                    self._write(json.dumps({"model": model, "message": {"role": "assistant", "content": ""},
                                            "done": True, "done_reason": "stop", "prompt_eval_count": 15,
                                            "eval_count": 6}) + "\n")
                    return
                self._send(200, {"model": model, "message": {"role": "assistant", "content": "Hello from Ollama."},
                                 "done": True, "done_reason": "stop", "prompt_eval_count": 15, "eval_count": 6})

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):   # clients cancelling mid-stream is expected
                pass

        self.httpd = QuietServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def _record(self, handler, body) -> None:
        with self._lock:
            self.requests.append({"path": handler.path, "headers": {k.lower(): v for k, v in handler.headers.items()}, "body": body})

    def _bump(self, key: str) -> int:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

    def start(self) -> "FakeAIServer":
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def last(self) -> dict:
        with self._lock:
            return self.requests[-1]
