import http.client
import json
import threading
import unittest

from gemini_piggyback.server import create_server, pack_messages


class FakeAsk:
    def __init__(self, answer="hi there", exc=None):
        self.answer = answer
        self.exc = exc
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if self.exc is not None:
            raise self.exc
        return self.answer


class ServerCase(unittest.TestCase):
    def start(self, ask, token=None):
        self.ask = ask
        self.server = create_server("127.0.0.1", 0, ask, token=token)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        server = getattr(self, "server", None)
        if server is not None:
            server.shutdown()
            server.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = json.dumps(body) if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        return resp.status, resp.getheader("Content-Type") or "", raw

    def test_healthz_and_models(self):
        self.start(FakeAsk())
        status, _, raw = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "ok")
        status, _, raw = self.request("GET", "/v1/models")
        self.assertEqual(status, 200)
        ids = [m["id"] for m in json.loads(raw)["data"]]
        self.assertEqual(ids, ["gemini-piggyback"])

    def test_completion_single_user_bare_prompt(self):
        ask = FakeAsk("answer-42")
        self.start(ask)
        status, ctype, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"model": "gemini-piggyback", "messages": [{"role": "user", "content": "ping?"}]},
        )
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype)
        payload = json.loads(raw)
        self.assertEqual(payload["object"], "chat.completion")
        choice = payload["choices"][0]
        self.assertEqual(choice["message"]["content"], "answer-42")
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertEqual(ask.prompts, ["ping?"])

    def test_completion_multi_turn_packed(self):
        ask = FakeAsk("ok")
        self.start(ask)
        status, _, _ = self.request(
            "POST",
            "/v1/chat/completions",
            {
                "messages": [
                    {"role": "system", "content": "be terse"},
                    {"role": "user", "content": "one"},
                    {"role": "assistant", "content": "two"},
                    {"role": "user", "content": "three"},
                ]
            },
        )
        self.assertEqual(status, 200)
        packed = ask.prompts[0]
        self.assertIn("SYSTEM:\nbe terse", packed)
        self.assertIn("USER:\none", packed)
        self.assertIn("ASSISTANT:\ntwo", packed)

    def test_completion_stream_sse(self):
        self.start(FakeAsk("streamed-answer"))
        status, ctype, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"messages": [{"role": "user", "content": "go"}], "stream": True},
        )
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", ctype)
        self.assertIn("streamed-answer", raw)
        self.assertIn("[DONE]", raw)

    def test_errors_404_400(self):
        self.start(FakeAsk())
        self.assertEqual(self.request("GET", "/nope")[0], 404)
        self.assertEqual(
            self.request("POST", "/v1/chat/completions", {"messages": []})[0], 400
        )
        self.assertEqual(
            self.request(
                "POST",
                "/v1/chat/completions",
                {
                    "messages": [{"role": "user", "content": "x"}],
                    "tools": [{"type": "function", "function": {"name": "f"}}],
                },
            )[0],
            400,
        )

    def test_auth_token_enforced(self):
        self.start(FakeAsk("secret-answer"), token="abc123")
        body = {"messages": [{"role": "user", "content": "x"}]}
        self.assertEqual(self.request("POST", "/v1/chat/completions", body)[0], 401)
        self.assertEqual(
            self.request(
                "POST",
                "/v1/chat/completions",
                body,
                headers={"Authorization": "Bearer wrong"},
            )[0],
            401,
        )
        status, _, raw = self.request(
            "POST",
            "/v1/chat/completions",
            body,
            headers={"Authorization": "Bearer " + "abc" + "123"},
        )
        self.assertEqual(status, 200)
        self.assertIn("secret-answer", raw)

    def test_ask_failure_is_502_without_url(self):
        self.start(FakeAsk(exc=RuntimeError("bind failed: HTTP 400")))
        status, _, raw = self.request(
            "POST",
            "/v1/chat/completions",
            {"messages": [{"role": "user", "content": "x"}]},
        )
        self.assertEqual(status, 502)
        payload = json.loads(raw)
        self.assertEqual(payload["error"]["type"], "upstream_error")
        self.assertIn("bind failed", payload["error"]["message"])
        self.assertNotIn("http://", payload["error"]["message"])


class PackMessagesTest(unittest.TestCase):
    def test_list_content_flattened(self):
        packed = pack_messages(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hel"},
                        {"type": "text", "text": "lo"},
                    ],
                }
            ]
        )
        self.assertEqual(packed, "hello")


if __name__ == "__main__":
    unittest.main()
