"""WebChannel processSession client with protocol invariants enforced.

Invariants:
- gsessionid is server-issued per bind (response header
  x-http-session-id) and single-use: never reuse across binds.
- SID comes from the bind response body token.
- Poll uses RID="rpc" (literal); post RIDs are bind_RID+1, +2, +3.
- The terminator frame is sent only AFTER the answer has streamed in
  (or on timeout-abort). Sending it immediately cancels generation.
- A preamble frame is required before the prompt frame; prompt-only
  draws server error 400 "Request contains an invalid argument. (1003)".
- Signed-in captures use merged mode: one count=2 post (preamble-
  variant frame + hand-encoded prompt frame) on a fresh bind, no
  terminator.

Transport is injectable for tests. HttpTransport uses urllib with an
optional cookie jar; header values (session material) are never logged.
"""

from __future__ import annotations

import codecs
import queue
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Protocol

from . import encoder
from .frames import extract_answer_text, find_stream_error


class TierCError(Exception):
    """Base class for client errors."""


class BindError(TierCError):
    pass


class PollRejected(TierCError):
    """Poll/post rejected (HTTP 400 HTML page or __sm__ error frame)."""


class GenerationTimeout(TierCError):
    pass


class Transport(Protocol):
    def bind(self, url: str) -> tuple[int, dict[str, str], str]:
        """POST count=0. Returns (status, lowercased headers, body text)."""
        ...

    def poll_chunks(self, url: str) -> Iterator[str]:
        """Yield cumulative poll text snapshots as stream bytes arrive."""
        ...

    def post(self, url: str, body: str) -> tuple[int, str]:
        """POST a frame body. Returns (status, response text)."""
        ...


class HttpTransport:
    """urllib transport. Cookies are sent when a jar is supplied.

    NOTE: HTTP/1.1+urllib draws 403 (header-less) or silent
    no-generation (full headers) against the live tier. Kept for
    bind-shape probing; live generation needs HttpxTransport (HTTP/2).
    """

    def __init__(self, cookie_jar=None, timeout_s: float = 30.0):
        self._jar = cookie_jar
        self._timeout_s = timeout_s
        self._opener = urllib.request.build_opener()
        if cookie_jar is not None:
            self._opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(cookie_jar)
            )

    def bind(self, url: str) -> tuple[int, dict[str, str], str]:
        req = urllib.request.Request(
            url,
            data=b"count=0",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return self._open(req)

    def post(self, url: str, body: str) -> tuple[int, str]:
        req = urllib.request.Request(
            url,
            data=body.encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        status, _headers, text = self._open(req)
        return status, text

    def poll_chunks(self, url: str) -> Iterator[str]:
        req = urllib.request.Request(url, method="GET")
        try:
            resp = self._opener.open(req, timeout=self._timeout_s)
        except urllib.error.HTTPError as exc:
            yield exc.read().decode("utf-8", errors="replace")
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        cumulative = ""
        while True:
            chunk = resp.read(8192)
            if not chunk:
                break
            cumulative += decoder.decode(chunk)
            yield cumulative

    def _open(self, req) -> tuple[int, dict[str, str], str]:
        try:
            with self._opener.open(req, timeout=self._timeout_s) as resp:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, headers, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
            return exc.code, headers, exc.read().decode("utf-8", errors="replace")


DEFAULT_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    ),
    "Origin": "https://gemini.google.com",
    "Referer": "https://gemini.google.com/",
    "Accept-Language": "en-US,en;q=0.9",
    "sec-ch-ua": '"Google Chrome";v="159", "Chromium";v="159", "Not?A_Brand";v="8"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


class HttpxTransport:
    """httpx HTTP/2 transport (live-proven signed-out).

    Sends browser-like headers by default; cookies via an optional
    http.cookiejar.CookieJar (e.g. MozillaCookieJar from a Netscape
    export) or an explicit Cookie header value. Requires
    httpx[http2] (lazy import so stdlib-only test runs still work).
    """

    def __init__(
        self,
        headers: dict[str, str] | None = None,
        cookie_jar=None,
        cookie_header: str | None = None,
        timeout_s: float = 60.0,
    ):
        try:
            import httpx
        except ImportError as exc:
            raise TierCError(
                "HttpxTransport requires httpx: install with 'httpx[http2]'"
            ) from exc
        hdrs = dict(DEFAULT_BROWSER_HEADERS)
        if headers:
            hdrs.update(headers)
        if cookie_header:
            hdrs["Cookie"] = cookie_header
        cookies = httpx.Cookies(cookie_jar) if cookie_jar is not None else None
        self._client = httpx.Client(
            http2=True, headers=hdrs, cookies=cookies, timeout=timeout_s
        )

    def bind(self, url: str) -> tuple[int, dict[str, str], str]:
        r = self._client.post(
            url,
            content=b"count=0",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text

    def post(self, url: str, body: str) -> tuple[int, str]:
        r = self._client.post(
            url,
            content=body.encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return r.status_code, r.text

    def poll_chunks(self, url: str) -> Iterator[str]:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        cumulative = ""
        with self._client.stream("GET", url) as resp:
            for chunk in resp.iter_bytes():
                cumulative += decoder.decode(chunk)
                yield cumulative

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpxTransport":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _effective_idle_grace(candidate_len: int, idle_grace_s: float) -> float:
    """Drain grace scaled by answer size.

    Short answers arrive complete in one leaf snapshot, so a long
    fixed grace is pure latency tax (~45% of a trivial ask measured);
    long structured replies may still grow across snapshots and keep
    the full grace.
    """
    if candidate_len < 200:
        return min(idle_grace_s, 0.4)
    if candidate_len < 2000:
        return min(idle_grace_s, 1.0)
    return idle_grace_s


class WebChannelClient:
    """One fresh bind session per ask (matches the page client's model)."""

    def __init__(
        self,
        transport: Transport,
        bind_template_url: str,
        preamble_b64: str,
        req_key: str,
        terminator_b64: str | None = None,
        merged_req0_key: str | None = None,
        merged_req0_b64: str | None = None,
        merged_req1_key: str | None = None,
    ):
        self._transport = transport
        self._bind_template_url = bind_template_url
        self._preamble_b64 = preamble_b64
        self._req_key = req_key
        self._terminator_b64 = terminator_b64 or encoder.encode_terminator_b64()
        self._merged_req0_key = merged_req0_key
        self._merged_req0_b64 = merged_req0_b64
        self._merged_req1_key = merged_req1_key

    def ask(self, prompt: str, timeout_s: float = 60.0, idle_grace_s: float = 1.5) -> str:
        """Send one prompt on a fresh bind session; return answer text.

        Raises PollRejected on HTTP-400 poll/post or a __sm__ error frame,
        BindError on bind failure, GenerationTimeout when no answer leaf
        arrives within timeout_s (terminator is still sent to close the
        request before raising).
        """
        bind_rid = encoder.random_rid5()
        bind_url = encoder.build_bind_url(
            self._bind_template_url, bind_rid, encoder.random_zx()
        )
        status, headers, text = self._transport.bind(bind_url)
        if status != 200:
            raise BindError(f"bind failed with HTTP {status}")
        try:
            sid = encoder.parse_bind_response(text)
        except ValueError as exc:
            raise BindError(f"bind response unparseable: {exc}") from exc
        gsessionid = headers.get("x-http-session-id", "")
        if not gsessionid:
            raise PollRejected("bind response missing x-http-session-id header")

        base_url = bind_url.split("?")[0]
        poll_url = encoder.build_poll_url(
            base_url, sid, gsessionid, encoder.random_zx()
        )
        deadline = time.monotonic() + timeout_s
        answer: str | None = None
        poll_text = ""
        terminator_sent = False
        def inspect(snapshot: str, allow_fallback: bool = False) -> str | None:
            if snapshot.lstrip().startswith("<!DOCTYPE") or snapshot.lstrip().startswith("<html"):
                raise PollRejected(
                    f"poll rejected with HTTP error page ({len(snapshot)} bytes)"
                )
            err = find_stream_error(snapshot)
            if err is not None:
                code, message = err
                raise PollRejected(f"server error {code}: {message}")
            return extract_answer_text(
                snapshot, echo_prompt=prompt, allow_fallback=allow_fallback
            )

        def _finish(ans: str) -> str:
            nonlocal terminator_sent
            if self._merged_req0_key is None:
                terminator_sent = True
                self._post_frame(
                    base_url, sid, gsessionid, bind_rid + 3, 2, 8, self._terminator_b64
                )
            return ans

        try:
            # Pump poll snapshots on a thread so the consume loop can
            # apply an idle grace: the preferred answer leaf can first
            # appear partial (long structured replies stream across
            # snapshots), so returning on first hit truncates answers
            # The daemon pump exits
            # when the transport stream ends (post-terminator).
            snapshots: queue.Queue = queue.Queue(maxsize=64)

            def _pump() -> None:
                try:
                    for snap in self._transport.poll_chunks(poll_url):
                        snapshots.put(snap)
                except Exception:
                    pass
                snapshots.put(None)

            threading.Thread(target=_pump, daemon=True).start()

            def _next_snap(timeout: float) -> str | None:
                try:
                    return snapshots.get(timeout=max(0.0, timeout))
                except queue.Empty:
                    return ""

            candidate: str | None = None
            last_growth = time.monotonic()
            stream_ended = False
            # Open the poll before posting frames (matches the page
            # client's bind -> poll -> posts sequence).
            first = _next_snap(deadline - time.monotonic())
            if first is None:
                stream_ended = True
            elif first:
                poll_text = first
                candidate = inspect(poll_text)
            if candidate is None:
                if self._merged_req0_key is not None:
                    self._post_merged(base_url, sid, gsessionid, bind_rid + 1, prompt)
                else:
                    self._post_frame(base_url, sid, gsessionid, bind_rid + 1, 0, 0, self._preamble_b64)
                    self._post_frame(
                        base_url, sid, gsessionid, bind_rid + 2, 1, 2, encoder.encode_prompt_b64(prompt)
                    )
            while True:
                if candidate is not None and time.monotonic() - last_growth > _effective_idle_grace(
                    len(candidate), idle_grace_s
                ):
                    return _finish(candidate)
                if stream_ended or time.monotonic() > deadline:
                    # Stream end / deadline: one restricted-fallback
                    # attempt (streaming checks trust preferred paths).
                    final = candidate or inspect(poll_text, allow_fallback=True)
                    if final is not None:
                        return _finish(final)
                    raise GenerationTimeout(
                        f"no answer leaf within {timeout_s}s (poll bytes={len(poll_text)})"
                    )
                snap = _next_snap(0.2)
                if snap is None:
                    stream_ended = True
                    continue
                if not snap:
                    continue
                if len(snap) > len(poll_text):
                    last_growth = time.monotonic()
                poll_text = snap
                got = inspect(poll_text)
                if got is not None:
                    candidate = got
        finally:
            if not terminator_sent and self._merged_req0_key is None:
                try:
                    self._post_frame(
                        base_url, sid, gsessionid, bind_rid + 3, 2, 8, self._terminator_b64
                    )
                except Exception:
                    pass

    def _post_frame(
        self, base_url: str, sid: str, gsessionid: str, rid: int, ofs: int, aid: int, b64_value: str
    ) -> None:
        url = encoder.build_post_url(base_url, sid, gsessionid, rid, aid, encoder.random_zx())
        body = encoder.build_post_body(ofs, self._req_key, b64_value)
        status, _text = self._transport.post(url, body)
        if status != 200:
            raise PollRejected(f"frame post ofs={ofs} failed with HTTP {status}")

    def _post_merged(
        self, base_url: str, sid: str, gsessionid: str, rid: int, prompt: str
    ) -> None:
        """Signed-in B-session: one count=2 post (merged preamble + prompt)."""
        assert self._merged_req0_key is not None
        assert self._merged_req0_b64 is not None
        assert self._merged_req1_key is not None
        url = encoder.build_post_url(base_url, sid, gsessionid, rid, 0, encoder.random_zx())
        body = encoder.build_merged_post_body(
            [
                (self._merged_req0_key, self._merged_req0_b64),
                (self._merged_req1_key, encoder.encode_prompt_b64(prompt)),
            ],
            ofs=0,
        )
        status, _text = self._transport.post(url, body)
        if status != 200:
            raise PollRejected(f"merged post failed with HTTP {status}")
