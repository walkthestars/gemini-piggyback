"""Synthetic wire builders shared by tests (no captured session material)."""

import base64
import json

from gemini_piggyback import encoder


def len_field(no: int, payload: bytes) -> bytes:
    return encoder.varint_encode((no << 3) | 2) + encoder.varint_encode(len(payload)) + payload


def varint_field(no: int, value: int) -> bytes:
    return encoder.varint_encode((no << 3) | 0) + encoder.varint_encode(value)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def build_response_proto(answer_text: str, conv_id: str = "c_0123456789abcdef") -> bytes:
    """Build a response proto with answer at root.2.7.1.4.4.5.2.1."""
    # candidate message field5: {2: {1: answer}}
    cand_inner = len_field(1, answer_text.encode("utf-8"))
    cand = len_field(2, cand_inner)
    # field27 twin: {1: {1: answer}} under field4 as well
    twin_inner = len_field(1, answer_text.encode("utf-8"))
    twin = len_field(1, twin_inner)
    level4 = len_field(5, cand) + len_field(27, twin)
    # Live streams nest candidate fields at root.2.7.1.4.4.{5,27}.*
    # (ANSWER_PATHS); mirror that exactly.
    level1 = len_field(4, len_field(4, level4))
    level7 = len_field(1, level1)
    wrapper2 = (
        varint_field(1, 7)
        + len_field(3, conv_id.encode("utf-8"))
        + len_field(7, level7)
    )
    return len_field(2, wrapper2)


def build_poll_text(frames: list) -> str:
    """Serialize [[chan, [payloads]], ...] frame groups length-prefixed."""
    out = []
    for items in frames:
        js = json.dumps(items, separators=(",", ":"))
        out.append(f"{len(js)}\n{js}")
    return "".join(out)


def echo_frame(prompt: str) -> list:
    proto = encoder.encode_prompt_frame(prompt)
    return [6, [b64(proto)]]
