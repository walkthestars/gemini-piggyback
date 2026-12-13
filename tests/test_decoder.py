import unittest

from gemini_piggyback.frames import extract_answer_text, find_stream_error
from tests.helpers import b64, build_poll_text, build_response_proto, echo_frame


class TestExtractAnswer(unittest.TestCase):
    def test_extracts_answer_at_preferred_path(self):
        prompt = "Reply with exactly MARKER1 and nothing else"
        poll = build_poll_text(
            [
                [[1, ["noop"]]],
                [[2, ["CgA="]]],
                [echo_frame(prompt)],
                [[5, [b64(build_response_proto("MARKER1"))]]],
            ]
        )
        self.assertEqual(extract_answer_text(poll, echo_prompt=prompt), "MARKER1")

    def test_returns_none_before_answer_arrives(self):
        poll = build_poll_text([[[1, ["noop"]]], [[2, ["CgA="]]]])
        self.assertIsNone(extract_answer_text(poll))

    def test_echo_only_does_not_count_as_answer(self):
        prompt = "Reply with exactly MARKER2 and nothing else"
        poll = build_poll_text([echo_frame(prompt)])
        # With echo exclusion the frame yields no answer.
        self.assertIsNone(extract_answer_text(poll, echo_prompt=prompt))

    def test_finds_error_frame(self):
        poll = build_poll_text(
            [
                [2, {"__sm__": {"status": [[{"error": {"code": 400, "message": "Request contains an invalid argument."}}]]}}]
            ]
        )
        found = find_stream_error(poll)
        self.assertIsNotNone(found)
        code, message = found
        self.assertEqual(code, "400")
        self.assertEqual(message, "Request contains an invalid argument.")

    def test_uuid_snapshot_leaf_is_not_an_answer(self):
        # Regression: fallback must not return $-prefixed or
        # bare UUID leaves from snapshot frames; doing so made ask()
        # send the terminator before generation streamed in.
        from tests.helpers import len_field

        for leaf in (
            "$12345678-1234-1234-1234-1234567890ab",
            "12345678-1234-1234-1234-1234567890ab",
        ):
            proto = len_field(9, len_field(1, leaf.encode("utf-8")))
            poll = build_poll_text([[[5, [b64(proto)]]]])
            self.assertIsNone(extract_answer_text(poll), leaf)

    def _wrap_candidate(self, level4_inner: bytes) -> bytes:
        from tests.helpers import len_field, varint_field

        level1 = len_field(4, len_field(4, level4_inner))
        level7 = len_field(1, level1)
        wrapper2 = varint_field(1, 7) + len_field(7, level7)
        return len_field(2, wrapper2)

    def test_token_field_junk_excluded_from_fallback(self):
        # Regression: token leaf at root.2.7.1.4.4.21.1 in
        # snapshot frames must not be returned as the answer.
        from tests.helpers import len_field

        token = "Ab3dEf6hIjKlMnOpQrStUvWxYz0123456789abcdE"
        proto = self._wrap_candidate(len_field(21, len_field(1, token.encode("utf-8"))))
        poll = build_poll_text([[[5, [b64(proto)]]]])
        self.assertIsNone(extract_answer_text(poll))
        self.assertIsNone(extract_answer_text(poll, allow_fallback=True))

    def test_candidate_subtree_fallback_for_path_drift(self):
        from tests.helpers import len_field

        drifted = len_field(5, len_field(9, len_field(1, b"DRIFTED-ANSWER")))
        poll = build_poll_text([[[5, [b64(self._wrap_candidate(drifted))]]]])
        self.assertIsNone(extract_answer_text(poll, allow_fallback=False))
        self.assertEqual(extract_answer_text(poll, allow_fallback=True), "DRIFTED-ANSWER")


if __name__ == "__main__":
    unittest.main()
