import unittest

from gemini_piggyback import encoder


class TestPromptFrame(unittest.TestCase):
    def test_byte_exact_against_captured_prefix(self):
        # Captured headHex for a 43-char prompt (2026-12-12 spike):
        # 12 31 08 01 4a 2d 0a 2b <prompt>
        prompt = "Reply with exactly PAGEOK8 and nothing else"
        self.assertEqual(len(prompt), 43)
        frame = encoder.encode_prompt_frame(prompt)
        self.assertEqual(
            frame[:8],
            bytes([0x12, 0x31, 0x08, 0x01, 0x4A, 0x2D, 0x0A, 0x2B]),
        )
        self.assertEqual(frame[8:], prompt.encode("utf-8"))
        self.assertEqual(len(frame), 51)

    def test_terminator_bytes(self):
        self.assertEqual(encoder.TERMINATOR_FRAME, bytes([0x22, 0x02, 0x08, 0x01]))
        self.assertEqual(encoder.encode_terminator_b64(), "IgIIAQ==")

    def test_long_prompt_uses_multibyte_lengths(self):
        prompt = "x" * 200
        frame = encoder.encode_prompt_frame(prompt)
        self.assertTrue(frame.endswith(prompt.encode("utf-8")))


class TestBindParse(unittest.TestCase):
    def test_parse_bind_response(self):
        payload = '[[0,["c","abcdefghijklmnopqrstuv","",8,15,30000]]]'
        text = f"{len(payload)}\n{payload}"
        self.assertEqual(encoder.parse_bind_response(text), "abcdefghijklmnopqrstuv")

    def test_parse_bind_response_rejects_garbage(self):
        with self.assertRaises(ValueError):
            encoder.parse_bind_response("not a bind response")

    def test_poll_url_rid_is_rpc_literal(self):
        url = encoder.build_poll_url(
            "https://geminiweb-pa.clients6.google.com/v1/processSession",
            sid="S" * 22,
            gsessionid="G" * 43,
            zx="z" * 12,
        )
        self.assertIn("RID=rpc", url)
        self.assertIn("AID=0", url)
        self.assertIn("TYPE=xmlhttp", url)

    def test_bind_url_preserves_headers_blob_byte_exact(self):
        template = (
            "https://geminiweb-pa.clients6.google.com/v1/processSession"
            "?VER=8&RID=11111&CVER=22&$httpHeaders=a%3Ab%2Bc+d%0D%0Ae%3Af&t=1&zx=zzzzzzzzzzzz"
        )
        url = encoder.build_bind_url(template, 22222, "newzxnewzx12")
        self.assertIn("$httpHeaders=a%3Ab%2Bc+d%0D%0Ae%3Af", url)
        self.assertIn("RID=22222", url)
        self.assertIn("zx=newzxnewzx12", url)


if __name__ == "__main__":
    unittest.main()
