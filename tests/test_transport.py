import importlib.util
import unittest

from gemini_piggyback.client import HttpxTransport, TierCError


class HttpxTransportTest(unittest.TestCase):
    def test_lazy_import_guard(self):
        if importlib.util.find_spec("httpx") is None:
            with self.assertRaises(TierCError):
                HttpxTransport()
        else:
            transport = HttpxTransport()
            ua = transport._client.headers.get("User-Agent", "")
            self.assertIn("Chrome", ua)
            transport.close()


if __name__ == "__main__":
    unittest.main()
