"""Pseudo-tool-calling loop over the prompt/response channel.

The model has no native tool calls on this surface, so the rig speaks a
framed text grammar carried in ordinary prompts (exact structured
JSON replies are producible on charter):

    <calls>{"calls": [{"id": "1", "tool": "read_file", "args": {...}}]}</calls>
    <final>answer text</final>
    <ask>question for the human</ask>

Tool results return as <tool_result> user turns. The executor is
rig-supplied; this module validates names/args shape, bounds result
sizes, and routes errors back as ok=false results so the model can
self-correct. Secret redaction is a caller-supplied hook: production
deployments MUST supply a scanner before tool output re-enters the
prompt (see SECURITY.md).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Protocol

_CALLS_RE = re.compile(r"<calls>\s*(.*?)\s*</calls>", re.DOTALL)
_FINAL_RE = re.compile(r"<final>\s*(.*?)\s*</final>", re.DOTALL)
_ASK_RE = re.compile(r"<ask>\s*(.*?)\s*</ask>", re.DOTALL)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class ToolLoopError(Exception):
    pass


class AskHuman(Exception):
    """Model asked for the human (<ask> frame)."""

    def __init__(self, question: str):
        super().__init__(question)
        self.question = question


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    tool: str
    args: dict


class Executor(Protocol):
    tools: dict[str, dict]

    def execute(self, name: str, args: dict) -> str:
        ...


def build_instructions(tools: dict[str, dict]) -> str:
    """Charter prompt: tool schemas + frame grammar + discipline rules."""
    rendered = []
    for name, spec in tools.items():
        rendered.append(
            f"- {name}: {spec.get('description', '')} "
            f"args schema: {json.dumps(spec.get('args', {}), sort_keys=True)}"
        )
    tool_lines = "\n".join(rendered) if rendered else "- (none)"
    return (
        "You are the reasoning brain of a local coding rig. You have no direct "
        "access to files or commands; the rig executes tools and returns results.\n"
        "Tools:\n"
        f"{tool_lines}\n"
        "Reply with exactly ONE frame and nothing outside it:\n"
        '<calls>{"calls": [{"id": "1", "tool": "NAME", "args": {...}}]}</calls>\n'
        "Batch independent calls in one frame (max 8). "
        "Or reply <final>your answer</final> when the task is complete. "
        "Or reply <ask>question</ask> when only the human can proceed. "
        "Never invent tool results. If a result is an error, adapt."
    )


def parse_frame(text: str) -> tuple[str, object]:
    """Parse one model reply. Returns (kind, payload).

    kind is "calls" (payload: list[ToolCall]), "final" (str),
    "ask" (str), or "unparsed" (raw text).
    """
    m = _CALLS_RE.search(text)
    if m:
        raw = _FENCE_RE.sub("", m.group(1)).strip()
        try:
            data = json.loads(raw)
        except ValueError:
            inner = raw.strip("`").strip()
            data = json.loads(inner)
        entries = data.get("calls") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            raise ToolLoopError("calls frame is not a JSON array")
        calls: list[ToolCall] = []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or "tool" not in entry:
                raise ToolLoopError(f"calls entry {i} missing tool name")
            args = entry.get("args", {})
            if not isinstance(args, dict):
                raise ToolLoopError(f"calls entry {i} args is not an object")
            calls.append(
                ToolCall(
                    call_id=str(entry.get("id", i + 1)),
                    tool=str(entry["tool"]),
                    args=args,
                )
            )
        return "calls", calls
    m = _FINAL_RE.search(text)
    if m:
        return "final", m.group(1).strip()
    m = _ASK_RE.search(text)
    if m:
        return "ask", m.group(1).strip()
    return "unparsed", text


class ToolLoop:
    """Drives ask->execute->tool_result turns until <final>."""

    def __init__(
        self,
        ask: Callable[[str], str],
        executor: Executor,
        max_turns: int = 25,
        max_result_chars: int = 8000,
        redact: Callable[[str], str] | None = None,
        max_parse_failures: int = 2,
        compact_threshold_chars: int = 12000,
    ):
        self._ask = ask
        self._executor = executor
        self._max_turns = max_turns
        self._max_result_chars = max_result_chars
        self._redact = redact or (lambda s: s)
        self._max_parse_failures = max_parse_failures
        self._compact_threshold_chars = compact_threshold_chars

    def run(self, task: str) -> str:
        # Each ask() is a fresh bind with no memory, so every
        # turn re-packs charter + task + full transcript. Sending only
        # the tool_result (or only a correction) strands the model
        # without context.
        base_prompt = build_instructions(self._executor.tools) + "\n\nTask:\n" + task
        prompt = base_prompt
        history: list[str] = []
        parse_failures = 0
        for _turn in range(self._max_turns):
            reply = self._ask(prompt)
            try:
                kind, payload = parse_frame(reply)
            except (ToolLoopError, ValueError):
                kind, payload = "unparsed", reply
            if kind == "final":
                return str(payload)
            if kind == "ask":
                if self._is_tool_refusal(str(payload)):
                    # Model falsely claims tools are unavailable
                    # (frequent variance): treat
                    # as unparsed so the correction path re-asserts
                    # the tool list instead of aborting the loop.
                    kind = "unparsed"
                else:
                    raise AskHuman(str(payload))
            history.append(f"ASSISTANT:\n{reply}")
            if kind == "calls":
                parse_failures = 0
                history.append(
                    "TOOL RESULTS:\n" + self._execute_calls(payload)  # type: ignore[arg-type]
                )
            else:
                parse_failures += 1
                if parse_failures > self._max_parse_failures:
                    raise ToolLoopError(
                        f"model produced {parse_failures} unparseable replies in a row"
                    )
                history.append(
                    "SYSTEM: Your last reply was not a valid frame. Reply with "
                    "exactly one <calls>...</calls>, <final>...</final>, or "
                    "<ask>...</ask> frame, with no prose outside it."
                )
            prompt = base_prompt + "\n\n" + "\n\n".join(history)
            if len(prompt) > self._compact_threshold_chars:
                history = self._compact_history(history)
                prompt = base_prompt + "\n\n" + "\n\n".join(history)
        raise ToolLoopError(f"tool loop exceeded {self._max_turns} turns")

    _REFUSAL_MARKERS = (
        "don't have access",
        "do not have access",
        "not have access",
        "no access to",
        "tool access",
        "have access to",
        "available in this environment",
        "tools are not available",
        "don't have the tool",
        "do not have the tool",
        "can't run",
        "cannot run",
        "can't access",
        "cannot access",
    )

    def _is_tool_refusal(self, text: str) -> bool:
        if not self._executor.tools:
            return False
        low = text.lower()
        if not any(m in low for m in self._REFUSAL_MARKERS):
            return False
        # Genuine asks usually request a choice/scope; refusals assert
        # the environment lacks tools. Prefer asking when a question
        # about WHICH resource is present without access claims.
        if "?" in text and "access" not in low and "available" not in low:
            return False
        return True

    def _compact_history(self, history: list[str]) -> list[str]:
        """Stub older tool_result blocks (keep the last two verbatim).

        Mechanical compaction (no model call): stateless turns resend
        the whole transcript, so without this the prompt grows
        quadratically in turns x result size. Operates per
        <tool_result> block (batched calls share one history entry);
        assistant frames stay verbatim. Stubs keep the opening tag
        (id/tool/ok attributes) plus size and first content line.
        """
        block_re = re.compile(r"<tool_result\b.*?</tool_result>", re.DOTALL)
        spans: list[tuple[int, int, int, str]] = []
        for ei, entry in enumerate(history):
            for m in block_re.finditer(entry):
                spans.append((ei, m.start(), m.end(), m.group(0)))
        keep_from = max(0, len(spans) - 2)
        stubs: dict[int, list[tuple[int, int, str]]] = {}
        for idx, (ei, start, end, block) in enumerate(spans):
            if idx >= keep_from or len(block) <= 400:
                continue
            head = block.split(">", 1)[0] + ">"
            inner = block[len(head) : -len("</tool_result>")]
            first_line = inner.strip().splitlines()[0][:120] if inner.strip() else ""
            stub = f"{head}[compacted {len(block)} chars; begins: {first_line}]</tool_result>"
            stubs.setdefault(ei, []).append((start, end, stub))
        out = list(history)
        for ei, reps in stubs.items():
            entry = out[ei]
            for start, end, stub in sorted(reps, reverse=True):
                entry = entry[:start] + stub + entry[end:]
            out[ei] = entry
        return out

    def _execute_calls(self, calls: list[ToolCall]) -> str:
        blocks: list[str] = []
        for call in calls[:8]:
            if call.tool not in self._executor.tools:
                result_text = f"unknown tool {call.tool!r}; available: {sorted(self._executor.tools)}"
                ok = "false"
            else:
                try:
                    raw = self._executor.execute(call.tool, dict(call.args))
                    if isinstance(raw, bytes):
                        raw_text = raw.decode("utf-8", errors="replace")
                    else:
                        raw_text = str(raw)
                    result_text = self._redact(raw_text)
                    ok = "true"
                except Exception as exc:  # rig errors feed back, never crash loop
                    if getattr(exc, "fatal", False):
                        raise  # fatal (e.g. budget) stops the loop
                    result_text = f"{type(exc).__name__}: {exc}"
                    ok = "false"
            if len(result_text) > self._max_result_chars:
                result_text = (
                    result_text[: self._max_result_chars]
                    + f"\n[truncated: {len(result_text)} chars total]"
                )
            blocks.append(
                f'<tool_result id="{call.call_id}" tool="{call.tool}" ok="{ok}">\n'
                f"{result_text}\n</tool_result>"
            )
        return (
            "\n".join(blocks)
            + "\nContinue: reply with the next <calls> frame, or <final> when done."
        )
