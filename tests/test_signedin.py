import base64
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from gemini_piggyback.bootstrap import load_captured_preamble
from gemini_piggyback.client import WebChannelClient
from gemini_piggyback.encoder import build_merged_post_body
from tests.test_client import BIND_TEMPLATE, FakeTransport

MERGED0_KEY = "req0___merged0"
MERGED1_KEY = "req1___merged1"


class MergedBodyTest(unittest.TestCase):
    def test_count2_batch_shape(self):
        body = build_merged_post_body([(MERGED0_KEY, "QUJD"), (MERGED1_KEY, "REVG")], ofs=0)
        qs = parse_qs(body)
        self.assertEqual(qs["count"], ["2"])
        self.assertEqual(qs["ofs"], ["0"])
        self.assertEqual(qs[MERGED0_KEY], ["QUJD"])
        self.assertEqual(qs[MERGED1_KEY], ["REVG"])


class MergedClientTest(unittest.TestCase):
    def test_merged_happy_path_single_post_no_terminator(self):
        transport = _BodyCaptureTransport()
        client = WebChannelClient(
            transport,
            bind_template_url=BIND_TEMPLATE,
            preamble_b64="QUJD",
            req_key="req0___data__",
            merged_req0_key=MERGED0_KEY,
            merged_req0_b64="QUJDRA==",
            merged_req1_key=MERGED1_KEY,
        )
        answer = client.ask("Reply with exactly MARKER9 and nothing else")
        self.assertEqual(answer, "MARKER9")
        kinds = [e[0] for e in transport.events]
        self.assertEqual(kinds, ["bind", "poll", "post"])
        post = transport.events[2]
        self.assertEqual(post[1], "0")  # ofs
        self.assertEqual(post[3], "0")  # AID
        bind_qs = parse_qs(urlparse(transport.events[0][1]).query)
        self.assertEqual(int(post[2]), int(bind_qs["RID"][0]) + 1)
        # The prompt frame rides under the merged req1 key and decodes
        # to bytes containing the prompt text.
        body_qs = parse_qs(transport.last_body)
        self.assertEqual(body_qs["count"], ["2"])
        self.assertEqual(body_qs[MERGED0_KEY], ["QUJDRA=="])
        decoded = base64.b64decode(body_qs[MERGED1_KEY][0])
        self.assertIn(b"Reply with exactly MARKER9", decoded)


class _BodyCaptureTransport(FakeTransport):
    def post(self, url, body):
        self.last_body = body
        return super().post(url, body)


class MergedClientBodyTest(unittest.TestCase):
    def test_merged_body_contents(self):
        transport = _BodyCaptureTransport()
        client = WebChannelClient(
            transport,
            bind_template_url=BIND_TEMPLATE,
            preamble_b64="QUJD",
            req_key="req0___data__",
            merged_req0_key=MERGED0_KEY,
            merged_req0_b64="QUJDRA==",
            merged_req1_key=MERGED1_KEY,
        )
        client.ask("Reply with exactly MARKER9 and nothing else")
        body_qs = parse_qs(transport.last_body)
        self.assertEqual(body_qs["count"], ["2"])
        self.assertEqual(body_qs[MERGED0_KEY], ["QUJDRA=="])
        decoded = base64.b64decode(body_qs[MERGED1_KEY][0])
        self.assertIn(b"Reply with exactly MARKER9", decoded)


class BootstrapMergedTest(unittest.TestCase):
    def write_capture(self, extra):
        data = {"preamble_b64": "QUJD", "req_key": "req0___data__"}
        data.update(extra)
        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        json.dump(data, tmp)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        return tmp.name

    def test_merged_fields_loaded_when_present(self):
        path = self.write_capture(
            {
                "merged_req0_key": MERGED0_KEY,
                "merged_req0_b64": "QUJDRA==",
                "merged_req1_key": MERGED1_KEY,
            }
        )
        cap = load_captured_preamble(path)
        self.assertTrue(cap.merged_mode)
        self.assertEqual(cap.merged_req0_key, MERGED0_KEY)

    def test_merged_absent_means_classic_mode(self):
        cap = load_captured_preamble(self.write_capture({}))
        self.assertFalse(cap.merged_mode)
        self.assertIsNone(cap.merged_req0_key)


if __name__ == "__main__":
    unittest.main()
