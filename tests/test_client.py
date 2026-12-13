import unittest
from urllib.parse import parse_qs, urlparse

from gemini_piggyback.client import PollRejected, WebChannelClient
from tests.helpers import b64, build_poll_text, build_response_proto

SID = "S" * 22
GS = "G" * 43
BIND_TEMPLATE = (
    "https://geminiweb-pa.clients6.google.com/v1/processSession"
    "?VER=8&RID=11111&CVER=22&X-HTTP-Session-Id=1234567890"
    "&%24httpHeaders=X-Goog-Api-Key%3ADUMMY%0D%0AX-Server-Token%3ADUMMY"
    "&zx=zzzzzzzzzzzz&t=1"
)


class FakeTransport:
    """Scripted transport recording an event log for invariant checks."""

    def __init__(self, answer_marker="MARKER9", reject_poll=False):
        self.events = []
        self.answer_marker = answer_marker
        self.reject_poll = reject_poll
        self.answer_available = False

    def bind(self, url):
        self.events.append(("bind", url))
        payload = f'[[0,["c","{SID}","",8,15,30000]]]'
        body = f"{len(payload)}\n{payload}"
        return 200, {"x-http-session-id": GS}, body

    def poll_chunks(self, url):
        self.events.append(("poll", url))
        if self.reject_poll:
            yield "<!DOCTYPE html><html>error page</html>"
            return
        yield build_poll_text([[[1, ["noop"]]]])
        # Answer becomes available only after preamble+prompt posts.
        answer_poll = build_poll_text(
            [[echo_frame("x")], [[5, [b64(build_response_proto(self.answer_marker))]]]]
        )
        self.answer_available = True
        yield build_poll_text([[[1, ["noop"]]]]) + answer_poll

    def post(self, url, body):
        qs = parse_qs(urlparse(url).query)
        body_qs = parse_qs(body)
        ofs = body_qs.get("ofs", ["?"])[0]
        self.events.append(("post", ofs, qs.get("RID", ["?"])[0], qs.get("AID", ["?"])[0]))
        if ofs == "2" and not self.answer_available:
            raise AssertionError("terminator posted before answer became available")
        return 200, "ok"


def echo_frame(prompt):
    from tests.helpers import echo_frame as ef

    return ef(prompt)


class TestClientInvariants(unittest.TestCase):
    def make_client(self, transport):
        return WebChannelClient(
            transport,
            bind_template_url=BIND_TEMPLATE,
            preamble_b64="QUJD",
            req_key="req0___data__",
            terminator_b64="IgIACA==",
        )

    def test_happy_path_order_and_addressing(self):
        transport = FakeTransport()
        client = self.make_client(transport)
        answer = client.ask("Reply with exactly MARKER9 and nothing else")
        self.assertEqual(answer, "MARKER9")
        kinds = [e[0] for e in transport.events]
        self.assertEqual(kinds, ["bind", "poll", "post", "post", "post"])
        poll_url = transport.events[1][1]
        poll_qs = parse_qs(urlparse(poll_url).query)
        self.assertEqual(poll_qs["RID"], ["rpc"])
        self.assertEqual(poll_qs["gsessionid"], [GS])
        self.assertEqual(poll_qs["SID"], [SID])
        posts = [e for e in transport.events if e[0] == "post"]
        self.assertEqual([p[1] for p in posts], ["0", "1", "2"])
        self.assertEqual([p[3] for p in posts], ["0", "2", "8"])
        bind_qs = parse_qs(urlparse(transport.events[0][1]).query)
        bind_rid = int(bind_qs["RID"][0])
        self.assertEqual([int(p[2]) for p in posts], [bind_rid + 1, bind_rid + 2, bind_rid + 3])

    def test_poll_rejection_raises(self):
        transport = FakeTransport(reject_poll=True)
        client = self.make_client(transport)
        with self.assertRaises(PollRejected):
            client.ask("hello")


class IdleGraceTest(unittest.TestCase):
    def test_effective_grace_scales_with_answer_size(self):
        from gemini_piggyback.client import _effective_idle_grace

        self.assertEqual(_effective_idle_grace(10, 1.5), 0.4)
        self.assertEqual(_effective_idle_grace(500, 1.5), 1.0)
        self.assertEqual(_effective_idle_grace(5000, 1.5), 1.5)
        self.assertEqual(_effective_idle_grace(10, 0.2), 0.2)


if __name__ == "__main__":
    unittest.main()
