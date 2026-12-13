import unittest
from urllib.parse import quote

from gemini_piggyback.bootstrap import (
    BootstrapError,
    parse_http_headers,
    redacted_summary,
    validate_template,
)

_CRLF = chr(13) + chr(10)
_HEADER_LINES = [
    "X-Goog-Api-Key:DUMMYKEY",
    "X-Server-Token:DUMMYVALUE",
    "X-WebChannel-Content-Type:application/x-protobuf",
    "x-goog-ext-525001261-bin:DUMMYBIN",
]
SYNTHETIC_URL = (
    "https://geminiweb-pa.clients6.google.com/v1/processSession"
    "?VER=8&RID=12345&CVER=22&X-HTTP-Session-Id=1234567890"
    "&$httpHeaders="
    + quote(_CRLF.join(_HEADER_LINES), safe="")
    + "&zx=zzzzzzzzzzzz&t=1"
)


class TestBootstrap(unittest.TestCase):
    def test_parse_and_validate(self):
        headers = parse_http_headers(SYNTHETIC_URL)
        validate_template(headers)
        summary = redacted_summary(headers)
        self.assertEqual(summary["x-server-token"], len("DUMMYVALUE"))
        self.assertNotIn("DUMMYVALUE", repr(summary))

    def test_missing_header_rejected(self):
        lines = [ln for ln in _HEADER_LINES if not ln.startswith("X-Server-Token")]
        url = (
            "https://geminiweb-pa.clients6.google.com/v1/processSession"
            "?VER=8&RID=12345&CVER=22&X-HTTP-Session-Id=1234567890"
            "&$httpHeaders="
            + quote(_CRLF.join(lines), safe="")
            + "&zx=zzzzzzzzzzzz&t=1"
        )
        headers = parse_http_headers(url)
        with self.assertRaises(BootstrapError):
            validate_template(headers)


if __name__ == "__main__":
    unittest.main()
