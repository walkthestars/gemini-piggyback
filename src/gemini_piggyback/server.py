"""OpenAI-compatible loopback endpoint over WebChannelClient.

Lets any harness that speaks the OpenAI chat-completions shape
(point its base_url here) use the Tier C client without code changes.

Endpoints:
  GET  /healthz             -> {"status": "ok", "model": "gemini-piggyback"}
  GET  /v1/models           -> one-model listing
  POST /v1/chat/completions -> non-streaming JSON, or single-chunk SSE
                               when "stream": true (answer arrives whole;
                               the wire protocol yields complete answers).

Auth: optional bearer token (constant-time compare). Bind loopback by
default. Native OpenAI "tools" parameters are not supported (400);
pseudo-tool loops use gemini_piggyback.toolloop.ToolLoop in-process.
"""

from __future__ import annotations

import argparse
import json
import secrets
import time
from pathlib import Path
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .bootstrap import (
    CapturedPreamble,
    load_captured_preamble,
    parse_http_headers,
    validate_template,
)
from .client import HttpxTransport, WebChannelClient

MODEL_ID = "gemini-piggyback"


def pack_messages(messages: Iterable[dict]) -> str:
    """Pack OpenAI-style messages into one prompt string.

    A single user message passes through bare (the common harness case);
    multi-turn transcripts are framed by role. List-form content parts
    (``[{"type": "text", "text": ...}]``) are flattened to their text.
    """
    parts: list[tuple[str, str]] = []
    for msg in messages:
        role = str(msg.get("role", "user"))
        content = msg.get("content", "")
        if isinstance(content, list):
            content = "".join(
                str(p.get("text", "")) for p in content if isinstance(p, dict)
            )
        parts.append((role, str(content)))
    if len(parts) == 1 and parts[0][0] == "user":
        return parts[0][1]
    return "\n\n".join(f"{role.upper()}:\n{text}" for role, text in parts)


def _completion_payload(model: str, content: str) -> dict:
    return {
        "id": "chatcmpl-" + secrets.token_hex(12),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def _chunk_payload(model: str, content: str | None, finish: str | None) -> dict:
    delta = {} if content is None else {"content": content}
    return {
        "id": "chatcmpl-" + secrets.token_hex(12),
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def make_handler(
    ask: Callable[[str], str], *, token: str | None = None, model: str = MODEL_ID
):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:  # keep stdout clean
            pass

        def _send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, status: int, message: str, etype: str) -> None:
            self._send_json(status, {"error": {"message": message, "type": etype}})

        def _authorized(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            supplied = header[len("Bearer ") :] if header.startswith("Bearer ") else ""
            return secrets.compare_digest(supplied, token)

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self._send_json(200, {"status": "ok", "model": model})
            elif self.path == "/v1/models":
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {"id": model, "object": "model", "owned_by": "gemini-piggyback"}
                        ],
                    },
                )
            else:
                self._send_error_json(404, "not found", "not_found")

        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self._send_error_json(404, "not found", "not_found")
                return
            if not self._authorized():
                self._send_error_json(401, "unauthorized", "auth_error")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error_json(400, "invalid JSON body", "invalid_request")
                return
            if body.get("tools") or body.get("tool"):
                self._send_error_json(
                    400,
                    "native tools unsupported; use gemini_piggyback.toolloop.ToolLoop",
                    "invalid_request",
                )
                return
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                self._send_error_json(
                    400, "messages must be a non-empty list", "invalid_request"
                )
                return
            req_model = str(body.get("model") or model)
            try:
                answer = ask(pack_messages(messages))
            except Exception as exc:  # upstream/protocol failure; messages are token-free by client design
                self._send_error_json(502, f"{type(exc).__name__}: {exc}", "upstream_error")
                return
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                for payload in (
                    _chunk_payload(req_model, answer, None),
                    _chunk_payload(req_model, None, "stop"),
                ):
                    line = f"data: {json.dumps(payload)}\n\n"
                    self.wfile.write(line.encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self._send_json(200, _completion_payload(req_model, answer))

    return Handler


def create_server(
    host: str,
    port: int,
    ask: Callable[[str], str],
    *,
    token: str | None = None,
    model: str = MODEL_ID,
) -> ThreadingHTTPServer:
    handler = make_handler(ask, token=token, model=model)
    return ThreadingHTTPServer((host, port), handler)


def build_ask_from_captures(
    bind_url: str,
    preamble: CapturedPreamble,
    cookies_path: str | None = None,
    ask_timeout: float = 120.0,
) -> Callable[[str], str]:
    validate_template(parse_http_headers(bind_url))
    jar = None
    cookie_header = None
    if cookies_path:
        head = Path(cookies_path).read_text(encoding="utf-8", errors="ignore")[:512]
        head_lines = head.splitlines()
        is_netscape = head.startswith("# Netscape") or any(
            "\t" in line for line in head_lines[:5]
        )
        if is_netscape:
            from http.cookiejar import MozillaCookieJar

            jar = MozillaCookieJar(cookies_path)
            jar.load(ignore_discard=True, ignore_expires=True)
        else:
            # Raw Cookie header file (document.cookie export): sent
            # verbatim on every request (live-proven 2026-12-12).
            cookie_header = Path(cookies_path).read_text(encoding="utf-8").strip()
    transport = HttpxTransport(cookie_jar=jar, cookie_header=cookie_header)
    client = WebChannelClient(
        transport,
        bind_url,
        preamble.preamble_b64,
        preamble.req_key,
        merged_req0_key=preamble.merged_req0_key,
        merged_req0_b64=preamble.merged_req0_b64,
        merged_req1_key=preamble.merged_req1_key,
    )
    return lambda prompt: client.ask(prompt, timeout_s=ask_timeout)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="gemini-piggyback OpenAI-compatible endpoint")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bind-template", default=None, help="bind URL incl. $httpHeaders")
    parser.add_argument("--preamble", default=None, help="path to captures/preamble.json")
    parser.add_argument(
        "--capture",
        default=None,
        help="one capture JSON containing bind_url + preamble fields",
    )
    parser.add_argument("--cookies", default=None, help="optional Netscape cookie.txt")
    parser.add_argument("--token-env", default=None, help="env var holding bearer token")
    parser.add_argument(
        "--ask-timeout", type=float, default=120.0, help="per-request generation timeout seconds"
    )
    args = parser.parse_args(argv)

    import os

    token = os.environ.get(args.token_env) if args.token_env else None
    if args.capture:
        cap_data = json.loads(Path(args.capture).read_text(encoding="utf-8"))
        bind_url = cap_data["bind_url"]
        preamble = load_captured_preamble(args.capture)
    elif args.bind_template and args.preamble:
        bind_url = args.bind_template
        preamble = load_captured_preamble(args.preamble)
    else:
        parser.error("--capture, or both --bind-template and --preamble, required")
    ask = build_ask_from_captures(bind_url, preamble, args.cookies, ask_timeout=args.ask_timeout)
    server = create_server(args.host, args.port, ask, token=token)
    print(f"gemini-piggyback endpoint on http://{args.host}:{server.server_port}/v1")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
