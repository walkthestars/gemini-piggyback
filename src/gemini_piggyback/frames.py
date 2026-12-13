"""Poll-stream decoding: length-prefixed frames -> answer text.

Stream shape: repeated `<len>\\n<json>` chunks where
each JSON payload is a list of [channel_id, payload] pairs. String payloads
are base64 protobuf frames. The generated answer text lives (among other
duplicated locations) at proto path root.2.7.1.4.4.5.2.1 and
root.2.7.1.4.4.27.1.1 inside channel >= 3 payloads, alongside fresh
c_/r_/rc_ identifiers. Echo frames contain the full prompt sentence;
answer leaves contain only the generated text.
"""

from __future__ import annotations

import base64
import json
import re

from .encoder import ANSWER_PATHS, _iter_length_prefixed

_ID_PREFIXES = ("c_", "r_", "rc_")
_UUID_RE = re.compile(
    r"\$?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def _varint_read(data: bytes, i: int) -> tuple[int, int]:
    shift = 0
    value = 0
    while i < len(data) and shift < 70:
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return value, i


def parse_proto_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    """Parse protobuf wire format into (field_no, wire_type, value) rows.

    value is int for wire type 0 and bytes for wire type 2. Parsing stops
    at the first malformed field; callers walking untrusted payloads must
    tolerate partial parses (server frames are well-formed, but partial
    stream snapshots are not).
    """
    out: list[tuple[int, int, int | bytes]] = []
    i = 0
    n = len(data)
    while i < n:
        tag, i = _varint_read(data, i)
        field_no, wire = tag >> 3, tag & 7
        if field_no == 0:
            break
        if wire == 0:
            value, i = _varint_read(data, i)
            out.append((field_no, wire, value))
        elif wire == 2:
            length, i = _varint_read(data, i)
            if length > n - i:
                break
            out.append((field_no, wire, data[i : i + length]))
            i += length
        elif wire == 5:
            if i + 4 > n:
                break
            out.append((field_no, wire, data[i : i + 4]))
            i += 4
        elif wire == 1:
            if i + 8 > n:
                break
            out.append((field_no, wire, data[i : i + 8]))
            i += 8
        else:
            break
    return out


def _decode_string_leaf(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    if all(32 <= ord(ch) < 127 or ch in "\n\t" for ch in text):
        return text
    return None


def collect_string_leaves(
    data: bytes, path: str = "root", depth: int = 0
) -> list[tuple[str, str]]:
    """Walk a proto message tree collecting printable string leaves."""
    leaves: list[tuple[str, str]] = []
    if depth > 8:
        return leaves
    for field_no, wire, value in parse_proto_fields(data):
        if wire != 2 or not isinstance(value, (bytes, bytearray)):
            continue
        child_path = f"{path}.{field_no}"
        text = _decode_string_leaf(bytes(value))
        if text is not None:
            leaves.append((child_path, text))
        leaves.extend(collect_string_leaves(bytes(value), child_path, depth + 1))
    return leaves


def _is_id_like(text: str) -> bool:
    # Snapshot/state frames carry bare or $-prefixed UUIDs; treating one
    # as the answer made ask() send the terminator before generation
    # streamed in.
    if _UUID_RE.fullmatch(text):
        return True
    return any(text.startswith(p) for p in _ID_PREFIXES) and all(
        ch.isalnum() or ch in "_-" for ch in text
    )


_FALLBACK_PATH_PREFIXES = ("root.2.7.1.4.4.5.", "root.2.7.1.4.4.27.")


def extract_answer_text(
    poll_text: str, echo_prompt: str | None = None, allow_fallback: bool = True
) -> str | None:
    """Extract generated answer text from accumulated poll stream text.

    Preference order: known answer leaf paths first. The fallback
    (longest non-echo, non-identifier leaf inside the candidate fields
    5/27 subtrees) exists for path drift; streaming callers should
    pass allow_fallback=False and only fall back at their deadline —
    snapshot frames carry token/UUID leaves at other paths that must
    never terminate the wait early. Returns None while the
    answer has not arrived yet (callers keep polling).
    """
    preferred: dict[str, str] = {}
    fallback: list[tuple[str, int]] = []  # (text, -len) sortable
    for payload in _iter_length_prefixed(poll_text):
        try:
            items = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if not isinstance(items, list):
            continue
        for item in items:
            if not (isinstance(item, list) and len(item) >= 2):
                continue
            chan, body = item[0], item[1]
            payloads = body if isinstance(body, list) else [body]
            for entry in payloads:
                if not isinstance(entry, str):
                    continue
                try:
                    raw = base64.b64decode(entry.translate(str.maketrans("-_", "+/")))
                except Exception:
                    continue
                for path, text in collect_string_leaves(raw):
                    stripped = text.strip()
                    if not stripped:
                        continue
                    if path in ANSWER_PATHS:
                        preferred[path] = stripped
                    if echo_prompt and echo_prompt in text:
                        continue
                    if _is_id_like(stripped):
                        continue
                    if not path.startswith(_FALLBACK_PATH_PREFIXES):
                        continue
                    fallback.append((stripped, -len(stripped)))
    for path in ANSWER_PATHS:
        if path in preferred:
            return preferred[path]
    if allow_fallback and fallback:
        fallback.sort(key=lambda kv: kv[1])
        return fallback[0][0]
    return None


def find_stream_error(poll_text: str) -> tuple[str, str] | None:
    """Return (code, message) from a __sm__ error frame, if present."""
    if "__sm__" not in poll_text:
        return None
    code_match = re.search(r'"code"\s*:\s*(\d+)', poll_text)
    msg_match = re.search(r'"message"\s*:\s*"([^"]*)"', poll_text)
    code = code_match.group(1) if code_match else ""
    message = msg_match.group(1) if msg_match else ""
    return (code, message)
