"""Frame encoders and URL builders for the processSession WebChannel.

Wire format (signed-out Auto lane):

- Prompt frame (51 bytes for a 43-char prompt):
    12 LL 08 01 4A LL 0A LL <prompt utf8>
    = field2 { 1: varint 1, 9: { 1: prompt-string } }
- Terminator frame: 22 02 08 01 = field4 { 1: varint 1 }
- Bind response: length-prefixed JSON [[0, ["c", "<SID>", "", 8, 15, 30000]]]
- Poll URL params: VER=8, RID=rpc (literal), gsessionid, SID, AID=0, CI=0,
  TYPE=xmlhttp, zx=<12 random>, t=1
- Post URL params: VER=8, gsessionid, RID=<bind+seq>, SID, AID, zx, t=1
  Body: count=1&ofs=<n>&req0_<key>=<base64 frame>
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import string
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

_ZX_ALPHABET = string.ascii_lowercase + string.digits

# Answer string leaves inside the response proto (the
# trailing .1 is the nested {1: text} wrapper inside the candidate field).
ANSWER_PATHS = (
    "root.2.7.1.4.4.5.2.1",
    "root.2.7.1.4.4.27.1.1",
    "root.2.7.1.4.4.5.2",
    "root.2.7.1.4.4.27.1",
)

TERMINATOR_FRAME = bytes([0x22, 0x02, 0x08, 0x01])


def varint_encode(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint value must be non-negative")
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _len_field(field_no: int, payload: bytes) -> bytes:
    return varint_encode((field_no << 3) | 2) + varint_encode(len(payload)) + payload


def _varint_field(field_no: int, value: int) -> bytes:
    return varint_encode((field_no << 3) | 0) + varint_encode(value)


def encode_prompt_frame(prompt: str) -> bytes:
    """Encode one user-turn prompt frame: field2{1:1, 9:{1:prompt}}."""
    inner_msg = _len_field(1, prompt.encode("utf-8"))
    inner = _varint_field(1, 1) + _len_field(9, inner_msg)
    return _len_field(2, inner)


def encode_prompt_b64(prompt: str) -> str:
    return base64.b64encode(encode_prompt_frame(prompt)).decode("ascii")


def encode_terminator_b64() -> str:
    return base64.b64encode(TERMINATOR_FRAME).decode("ascii")


def random_zx(length: int = 12) -> str:
    return "".join(secrets.choice(_ZX_ALPHABET) for _ in range(length))


def random_rid5() -> int:
    return secrets.randbelow(90000) + 10000


def _set_params(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    for key, value in params.items():
        qs[key] = [value]
    query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=query))


def build_bind_url(template_url: str, rid: int, zx: str) -> str:
    """Bind URL from a captured template: only RID/zx are regenerated.

    The $httpHeaders template value (api key, server token, ext bins) is
    session material supplied by your own browser capture. It is
    carried opaquely here and must never be logged. RID/zx are replaced
    by raw string substitution so the $httpHeaders blob survives
    byte-exact (a parse/re-encode round trip turns literal '+' into
    spaces and would corrupt ext-bin values).
    """
    url, n_rid = re.subn(r"([?&]RID=)[^&]*", rf"\g<1>{rid}", template_url, count=1)
    url, n_zx = re.subn(r"([?&]zx=)[^&]*", rf"\g<1>{zx}", url, count=1)
    if n_rid and n_zx:
        return url
    return _set_params(template_url, {"RID": str(rid), "zx": zx})


def build_poll_url(base_url: str, sid: str, gsessionid: str, zx: str) -> str:
    return _set_params(
        base_url,
        {
            "VER": "8",
            "RID": "rpc",
            "gsessionid": gsessionid,
            "SID": sid,
            "AID": "0",
            "CI": "0",
            "TYPE": "xmlhttp",
            "zx": zx,
            "t": "1",
        },
    )


def build_post_url(
    base_url: str, sid: str, gsessionid: str, rid: int, aid: int, zx: str
) -> str:
    return _set_params(
        base_url,
        {
            "VER": "8",
            "gsessionid": gsessionid,
            "RID": str(rid),
            "SID": sid,
            "AID": str(aid),
            "zx": zx,
            "t": "1",
        },
    )


def build_post_body(ofs: int, req_key: str, b64_value: str) -> str:
    return urlencode({"count": "1", "ofs": str(ofs), req_key: b64_value})


def build_merged_post_body(entries: list[tuple[str, str]], ofs: int = 0) -> str:
    """Signed-in B-session batch post: count=N with N frame entries.

    Entry 0 is the replayed merged preamble-variant frame; entry 1 is
    the hand-encoded prompt frame under its own captured req key.
    """
    params: dict[str, str] = {"count": str(len(entries)), "ofs": str(ofs)}
    for key, value in entries:
        params[key] = value
    return urlencode(params)


def parse_bind_response(text: str) -> str:
    """Extract SID from a bind response body.

    Shape: length-prefixed JSON, payload
    [[0, ["c", "<SID>", "", 8, 15, 30000]]]. Returns the SID token string.
    Raises ValueError when the shape is not recognised.
    """
    for payload in _iter_length_prefixed(text):
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            continue
        sid = _find_sid(data)
        if sid:
            return sid
    raise ValueError("bind response does not contain a recognisable SID")


def _find_sid(node) -> str | None:
    if isinstance(node, list):
        # [[0, ["c", "<sid>", "", ...]]] shape
        if (
            len(node) == 1
            and isinstance(node[0], list)
            and len(node[0]) >= 2
            and isinstance(node[0][1], list)
            and len(node[0][1]) >= 2
            and isinstance(node[0][1][1], str)
            and len(node[0][1][1]) >= 8
        ):
            return node[0][1][1]
        for item in node:
            found = _find_sid(item)
            if found:
                return found
    return None


def _iter_length_prefixed(text: str):
    """Yield payload strings from a <len>\\n<payload> stream (tolerant)."""
    rest = text
    while rest:
        nl = rest.find("\n")
        if nl < 0:
            return
        len_str = rest[:nl].strip()
        if not len_str.isdigit():
            return
        length = int(len_str)
        payload = rest[nl + 1 : nl + 1 + length]
        if len(payload) < length:
            return
        yield payload
        rest = rest[nl + 1 + length :]
        if rest.startswith("\n"):
            rest = rest[1:]
