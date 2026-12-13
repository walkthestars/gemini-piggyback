"""Convert a raw Cookie-header export to Netscape cookies.txt format.

Proven cookie bootstrap (2026-12-12): Chrome >=127 uses
App-Bound (v20) cookie encryption; user-mode DPAPI decryption and
profile copies cannot recover the HttpOnly jar, and CDP
Storage.getCookies is refused on the default profile. What DOES work:

- Signed-in: the non-HttpOnly set from document.cookie (11 cookies,
  incl. SAPISID) satisfies data-plane authorization (verified live).
  Capture via a browser download blob (values go browser -> disk) or
  any cookies.txt extension export of the visible cookie set, then
  either pass the raw header file to the server (--cookies auto-
  detects format) or convert it here to Netscape format.
- Signed-out: disposable-profile CDP Storage.getCookies works (the
  debugging port is allowed on non-default user-data-dirs) — but
  signed-out generation needs no cookies at all (header-set + HTTP/2
  transport only).

This script only converts formats; it never prints cookie values.
Input format detection: raw "name=value; name=value" header text.
"""

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert Cookie header file to Netscape cookies.txt")
    ap.add_argument("header_file", help="raw Cookie header text file (document.cookie export)")
    ap.add_argument("--out", default="captures/cookies.txt")
    ap.add_argument("--domain", default=".google.com")
    args = ap.parse_args()

    raw = Path(args.header_file).read_text(encoding="utf-8").strip()
    lines = ["# Netscape HTTP Cookie File (gemini-piggyback conversion)"]
    written = 0
    for part in raw.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        lines.append(
            "\t".join([args.domain, "TRUE", "/", "TRUE", "0", name.strip(), value.strip()])
        )
        written += 1
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {written} cookies to {args.out} (values not printed)")


if __name__ == "__main__":
    main()
