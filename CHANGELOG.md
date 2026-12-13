# Changelog

All notable changes are recorded here, newest first. Format follows
Keep a Changelog (Unreleased on top, ISO dates, consumer wording).
Versions follow SemVer once releases exist.

## [Unreleased]

### Added

- OpenAI-compatible loopback endpoint (`gemini_piggyback.server`):
 `/v1/chat/completions` (JSON + SSE), `/v1/models`, `/healthz`,
 optional bearer token — point any harness base_url at it.
- Signed-in merged (B-session) client mode + cookie bootstrap
 (document.cookie header files; converter script).
- `HttpxTransport`: HTTP/2 transport with browser-like headers —
 required for live generation in both lanes (urllib/HTTP1.1 draws
 403 or silent no-generation).
- Apache-2.0 licence.
- Capture-only MV3 browser extension (`extension/`): one-click
 Arm → prompt → Export produces capture JSON + cookie files for
 setup/rotation (stores no session values itself).

### Fixed

- Decoder false-positives: snapshot UUID/token leaves no longer
 terminate generation early (preferred-path streaming extraction,
 restricted deadline fallback). Termination timing unchanged.
- Bind URL template preserved byte-exact except RID/zx.
- Server `--cookies` accepts raw Cookie-header files as well as
 Netscape jars.

### Security

- Cookie export writes values only to gitignored `captures/`;
 template values never accepted via CLI args (`--capture` flag).

## [0.1.0] — 2026-12-12

Initial establishment: standalone WebChannel client library
(bind/poll/frames, delayed-terminator invariant), pseudo-tool loop,
bootstrap handling, proven in-page reference client, test suite
(20 tests), and full documentation scaffold with gate.

### Added

- `WebChannelClient` + `HttpTransport` (urllib, injectable transport).
- Frame encoder/decoder with answer-path extraction.
- `ToolLoop` pseudo-tool grammar (`<calls>`/`<final>`/`<ask>`).
- Documentation set D00–D19 + LEDGER, gate scripts, negative control.

### Fixed

- Poll addressing (`RID=rpc`, gsessionid from bind header) — was the
 main spike blocker; see traps T02/T03.

### Security

- Session material handling rules (never-log, gitignored captures).
