# Security

## Reporting a vulnerability

This is a personal project with no security program. If you find a
problem, open an issue or contact the maintainer (matth) directly.
Please don't post working exploit details publicly before a fix exists.

## Session material

The client uses captures from your own browser session: a bind-URL
template (which embeds session tokens), preamble frames, and cookies.
Treat those files like passwords:

- They live in `captures/`, which is gitignored. Nothing in this
  repository should ever contain their values — only shapes, lengths,
  and field names.
- Library code never logs, prints, or includes them in errors/reprs.
- Delete or overwrite them when you rotate captures.
- The capture extension stores no session values itself; values flow
  from the page to downloaded files only.

## The executor is the safety boundary

Model output is untrusted. Nothing the model asks for runs directly;
it goes through `ScopedExecutor`:

- Per-tool directory roots with resolved-path checks (symlink and
  `..` escapes rejected), a deny-list (`.git`, `captures/`, `.env*`,
  keys, etc.), and read/write tiers.
- Writes and shell commands are off unless you enable them, and can
  require an approver callback that sees exactly what would run.
  Shell tools take argv lists only — no shell strings, pipes, or
  globbing — with an executable allowlist, pinned working directory,
  scrubbed environment, and timeouts.
- Output fed back to the model is scanned for secret patterns
  (private keys, common token formats, `key=value` assignments) and
  redacted; call budgets stop runaway loops.

Redaction is best-effort pattern matching, not a guarantee. Don't
point the executor at directories containing secrets you can't afford
to expose to a model.

## Known risks

- **Undocumented protocol.** This speaks the consumer web app's
  private wire protocol. It can break at any time, and automated use
  of consumer accounts may violate the provider's terms. Use it only
  with your own account/session and within your plan limits.
- **Free-tier throttling.** Anonymous/free lanes slow down and stall
  under sustained use; treat timeouts as expected behaviour, not
  attacks.
- **Supply chain.** Runtime dependencies: `httpx[http2]` (see
  `pyproject.toml` / `uv.lock`). The browser extension is unpacked
  source in `extension/` — read it before loading it.

## Privacy

No telemetry. Network egress goes to the Gemini web tier endpoints
only (plus whatever your own rig tools do). Session material never
leaves your machine except as protocol fields to Google's endpoints.
