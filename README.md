# gemini-piggyback

Disclaimer: Use at your own risk. There is always a risk Google could ban your account for usage of this tool.

A standalone client for the Gemini web app's `processSession` WebChannel
protocol, with an OpenAI-compatible endpoint and a pseudo-tool-calling
loop that pipes model output to a local rig executor. It speaks the
consumer web app's own wire protocol from your own signed-in session —
not an official Google API, and not a port of any other tool.

## Table of Contents

- [Features](#features)
- [Installation](#installation)
- [Quickstart](#quickstart)
- [Run it](#run-it)
- [Configuration](#configuration)
- [How it works](#how-it-works)
- [Limitations](#limitations)
- [Verify it](#verify-it)
- [Status](#status)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Standalone protocol client** — bind/poll/frame state machine for both
  lanes (signed-out classic, signed-in merged), live-proven end-to-end.
- **OpenAI-compatible endpoint** — `POST /v1/chat/completions` (JSON + SSE),
  `/v1/models`, `/healthz`; point any harness at it via `base_url`.
- **Pseudo-tool loop** (`ToolLoop`) — framed `<calls>`/`<final>`/`<ask>`
  grammar over plain prompts, with transcript packing and compaction
  for long loops.
- **Scoped executor** — read/write/shell tools with path roots,
  deny-list, secret-pattern redaction, call budgets, approver gates,
  and audit records (the model never touches your disk directly).
- **One-click capture extension** (`extension/`) — Arm → prompt → Export
  produces the session capture + full cookie jar for setup/rotation.
- **Offline-verifiable** — 58 unit tests against fake transports plus a
  documentation gate; no network needed to hack on the client.

## Installation

Requirements: Python ≥3.11 and Chrome (one-time session capture).

```bash
git clone https://github.com/walkthestars/gemini-piggyback.git
cd gemini-piggyback
uv sync          # or: pip install .
```

## Quickstart

1. **Capture session material** (from your own Gemini session):
   - *Extension (recommended):* `chrome://extensions` → Developer mode →
     Load unpacked → select `extension/`. Open `gemini.google.com/app`,
     click the toolbar button → **Arm capture** → send any prompt →
     **Export**. Files land in Downloads.
   - *Manual:* see `reference/inpage/manual_client.js`.
2. **Place the files** (gitignored — never commit them):

   ```bash
   mkdir captures
   mv ~/Downloads/gemini-piggyback-capture.json ~/Downloads/gemini-piggyback-cookies.txt captures/
   ```

3. **Run the endpoint:**

   ```bash
   uv run python -m gemini_piggyback.server \
     --capture captures/gemini-piggyback-capture.json \
     --cookies captures/gemini-piggyback-cookies.txt
   # signed-out lane: omit --cookies
   ```

4. **First request:**

   ```bash
   curl http://127.0.0.1:8765/v1/chat/completions \
     -H 'Content-Type: application/json' \
     -d '{"model":"gemini-piggyback","messages":[{"role":"user","content":"Reply with exactly hello"}]}'
   ```

Rotation: repeat step 1 when generation starts failing (templates last
hours or more).

## Run it

Library use:

```python
from pathlib import Path

from gemini_piggyback.bootstrap import load_captured_preamble
from gemini_piggyback.client import HttpxTransport, WebChannelClient
from gemini_piggyback.executor import docs_read_executor
from gemini_piggyback.toolloop import ToolLoop

preamble = load_captured_preamble("captures/gemini-piggyback-capture.json")
client = WebChannelClient(
    HttpxTransport(),
    bind_template_url=OPERATOR_BIND_TEMPLATE_URL,  # capture JSON's bind_url
    preamble_b64=preamble.preamble_b64,
    req_key=preamble.req_key,
    merged_req0_key=preamble.merged_req0_key,  # signed-in captures
    merged_req0_b64=preamble.merged_req0_b64,
    merged_req1_key=preamble.merged_req1_key,
)
executor = docs_read_executor([Path(".")])
loop = ToolLoop(client.ask, executor, redact=executor.redact_text)
answer = loop.run("Read README.md and summarize the Limitations section")
```

A proven in-page reference client (same protocol, driven inside
gemini.google.com) lives at `reference/inpage/manual_client.js`.

## Configuration

Server flags (`python -m gemini_piggyback.server --help` for the full list):

| Flag | Default | Purpose |
| :--- | :--- | :--- |
| `--capture` | — | One capture JSON (bind_url + preamble fields); preferred |
| `--bind-template` + `--preamble` | — | Alternative to `--capture` |
| `--cookies` | — | Netscape jar **or** raw Cookie-header file (auto-detected); omit for signed-out |
| `--host` / `--port` | `127.0.0.1` / `8765` | Bind address (loopback by default) |
| `--ask-timeout` | `120` | Per-request generation timeout (seconds) |
| `--token-env` | — | Name of env var holding a bearer token; when set, requests need `Authorization: Bearer …` |

Key files (all gitignored):

| File | What |
| :--- | :--- |
| `captures/gemini-piggyback-capture.json` | bind template + preamble frames |
| `captures/gemini-piggyback-cookies.txt` | cookie header (signed-in lane) |

## How it works

```
Harness ──OpenAI API──▶ gemini_piggyback.server ──▶ WebChannelClient (fresh bind per turn)
                                                    │  bind → poll (RID=rpc)
   ToolLoop ◀── answers ────────────────────────────┤  preamble + prompt frames
      │                                             └──▶ geminiweb-pa…/v1/processSession
      ▼
ScopedExecutor (read / write / shell — scoped, redacted, budgeted)
```

Protocol invariants: `gsessionid` is server-issued
per bind and single-use; poll uses literal `RID=rpc`; the preamble frame
precedes the prompt; the terminator is sent only after the answer streams
in.

## Limitations

- This is an undocumented consumer protocol (`VER=8`/`CVER=22` as of
  2026-12-12). It can break without notice.
- Free/anonymous lanes throttle under sustained use (latencies climb,
  then silent timeouts). Long loops need timeouts ≥240s, retries,
  and supervision; unattended 25-turn loops are not yet proven.
- No token streaming (whole-answer SSE chunks) and no native `tools`
  parameter (400 by design — use `ToolLoop` in-process for tool calls).
- Paid-plan surfaces (Ultra modes beyond Auto, uploads, Canvas/Deep
  Research frames) are unverified; only the free signed-in profile was
  diffed.
- When a supported API path exists, prefer it; this project exists
  because the web lane's protocol is the point.

## Verify it

```bash
python -m unittest discover -s tests -t . -v   # 58 tests (2026-12-12)
```

## Status

Active. Client (classic + merged modes over HTTP/2), tool loop, scoped
executor, capture extension, and endpoint are implemented and
unit-tested (58 tests). Live generation proven signed-out
(cookie-less) and signed-in (document.cookie/full-jar), endpoint
serving live completions, extension capture certified live
.

## Contributing

Run the tests before committing, and keep the docs accurate in the
same change. Security posture and disclosure: `SECURITY.md`.

## License

Apache-2.0 (see `LICENSE`). Protocol facts were derived from the
your own browser session traffic (2026-12-12); no session
material is committed to this repository (`captures/` is gitignored).
