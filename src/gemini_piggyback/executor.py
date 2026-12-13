"""Scoped local executor for ToolLoop.

The model has no direct access to local resources; every tool call
lands here. Safety properties:

- Path scoping: every path argument is resolved and must stay inside
  the spec's allowed roots (escapes, ``..`` and symlink hops rejected
  by resolved-path prefix checks).
- Deny-list: ``captures/``, ``.git/``, ``.venv/``, ``node_modules/``
  path segments and credential-shaped filenames (.env*, *.pem,
  *.key, id_rsa*) are refused even inside allowed roots.
- Tiers: ``read`` tools run by default; ``write`` tools require
  explicit ``enable_write=True`` at construction AND, when an
  approver callback is supplied, per-call approval (default deny).
- Redaction: a built-in secret-pattern scanner (plus caller-
  supplied patterns) rewrites tool output before it re-enters the prompt;
  pass ``executor.redact_text`` as ToolLoop's ``redact`` hook.
- Budgets: a per-executor call budget; exhaustion raises
  ``BudgetExceeded`` (fatal — the loop stops instead of feeding
  errors back forever).
- Audit: in-memory records of tool/path/tier/sizes/redaction counts
  (never file contents or secret values).

Built-in tools: read_file, list_dir (read tier), write_file (write),
and shell (write tier): argv-list execution only — no shell
string is ever interpreted; the executable basename must be on the
spec's allowlist and the working directory is pinned to the spec's
shell_root. Approver callbacks see the full argv.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

DENY_SEGMENTS = {"captures", ".git", ".venv", "node_modules", "__pycache__"}


def _is_denied_name(name: str) -> bool:
    low = name.lower()
    return (
        low == ".env"
        or low.startswith(".env.")
        or low.endswith((".pem", ".key"))
        or low.startswith("id_rsa")
        or low.startswith("id_ed25519")
    )


DEFAULT_REDACT_PATTERNS: tuple[str, ...] = (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"ghp_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"sk-[A-Za-z0-9_-]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"AIza[0-9A-Za-z_-]{20,}",
    r"xox[baprs]-[A-Za-z0-9-]{10,}",
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|secret|password|passwd)\b\s*[:=]\s*\S+",
    r"(?i)\bBearer\s+\S+",
    r"(?i)\bcookie\s*:\s*\S+",
)

REDACTION_MARKER = "[FILTERED]"


class BudgetExceeded(Exception):
    """Call budget exhausted. Fatal: ToolLoop must stop, not feed back."""

    fatal = True


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: dict
    tier: str  # "read" | "write"
    roots: tuple[Path, ...]
    kind: str  # "read_file" | "list_dir" | "write_file" | "shell"
    executables: tuple[str, ...] = ()
    shell_root: Path | None = None


@dataclass
class ScopedExecutor:
    specs: list[ToolSpec]
    enable_write: bool = False
    approve: Callable[[str, dict], bool] | None = None
    max_calls: int = 50
    extra_redact_patterns: tuple[str, ...] = ()
    _calls: int = 0
    _redactions: int = 0
    audit: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._patterns = [
            re.compile(p) for p in (*DEFAULT_REDACT_PATTERNS, *self.extra_redact_patterns)
        ]
        self.tools: dict[str, dict] = {
            s.name: {
                "description": f"{s.description} (tier={s.tier})",
                "args": dict(s.args),
            }
            for s in self.specs
        }
        self._by_name = {s.name: s for s in self.specs}
        for s in self.specs:
            if s.tier not in ("read", "write"):
                raise ValueError(f"tool {s.name}: tier must be read|write")

    # -- redaction -----------------------------------------------------
    def redact_text(self, text: str) -> str:
        out = text
        for pat in self._patterns:
            out, n = pat.subn(REDACTION_MARKER, out)
            self._redactions += n
        return out

    @property
    def redaction_count(self) -> int:
        return self._redactions

    # -- path safety ---------------------------------------------------
    def _resolve_scoped(self, spec: ToolSpec, raw_path: object) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(f"{spec.name}: args.path must be a non-empty string")
        target = (Path(raw_path) if Path(raw_path).is_absolute() else Path.cwd() / raw_path)
        resolved = target.resolve()
        roots = [r.resolve() for r in spec.roots]
        if not any(resolved == r or resolved.is_relative_to(r) for r in roots):
            raise PermissionError(f"{spec.name}: path outside allowed roots: {raw_path}")
        parts = set(resolved.parts)
        if parts & DENY_SEGMENTS or _is_denied_name(resolved.name):
            raise PermissionError(f"{spec.name}: path denied by policy: {raw_path}")
        return resolved

    def _execute_shell(self, spec: ToolSpec, args: dict) -> str:
        argv = args.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(a, str) for a in argv)
        ):
            raise ValueError("shell: args.argv must be a non-empty list of strings")
        exe = Path(argv[0]).name.lower().removesuffix(".exe")
        allowed = {e.lower().removesuffix(".exe") for e in spec.executables}
        if exe not in allowed:
            raise PermissionError(f"shell: executable not allowlisted: {argv[0]!r}")
        raw_timeout = args.get("timeout_s", 30)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise ValueError("shell: args.timeout_s must be a number")
        timeout = max(1.0, min(float(raw_timeout), 120.0))
        env = {
            k: os.environ[k]
            for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
            if k in os.environ
        }
        try:
            cp = subprocess.run(
                argv,
                cwd=str(spec.shell_root),
                env=env,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"shell: timeout after {timeout}s: {argv[0]}") from None
        except FileNotFoundError:
            raise RuntimeError(f"shell: executable not found: {argv[0]}") from None
        out = cp.stdout.decode("utf-8", "replace")
        if cp.stderr:
            err = cp.stderr.decode("utf-8", "replace")
            out = f"{out}\n[stderr]\n{err}" if out else err
        return f"exit={cp.returncode}\n{self.redact_text(out)}"

    # -- execution -----------------------------------------------------
    def execute(self, name: str, args: dict) -> str:
        spec = self._by_name.get(name)
        if spec is None:
            raise ValueError(f"unknown tool {name!r}")
        if self._calls >= self.max_calls:
            raise BudgetExceeded(f"call budget exhausted ({self.max_calls})")
        if spec.tier == "write":
            if not self.enable_write:
                raise PermissionError(f"{name}: write tier disabled (enable_write=False)")
            if self.approve is not None and not self.approve(name, dict(args)):
                raise PermissionError(f"{name}: denied by approver")
        self._calls += 1
        if spec.kind == "shell":
            record_shell: dict = {
                "tool": name,
                "tier": spec.tier,
                "path": str(spec.shell_root or ""),
                "ok": False,
                "chars_out": 0,
                "redactions": 0,
            }
            try:
                before = self._redactions
                result = self._execute_shell(spec, args)
                record_shell["redactions"] = self._redactions - before
                record_shell["ok"] = True
                record_shell["chars_out"] = len(result)
                return result
            finally:
                self.audit.append(record_shell)
        target = self._resolve_scoped(spec, args.get("path"))
        record: dict = {
            "tool": name,
            "tier": spec.tier,
            "path": str(target),
            "ok": False,
            "chars_out": 0,
            "redactions": 0,
        }
        try:
            if spec.kind == "read_file":
                text = target.read_text(encoding="utf-8", errors="replace")
                before = self._redactions
                result = self.redact_text(text)
                record["redactions"] = self._redactions - before
            elif spec.kind == "list_dir":
                if not target.is_dir():
                    raise ValueError(f"list_dir: not a directory: {args.get('path')}")
                entries = sorted(e.name + ("/" if e.is_dir() else "") for e in target.iterdir())
                result = "\n".join(entries[:200])
                record["redactions"] = 0
            elif spec.kind == "write_file":
                content = args.get("content")
                if not isinstance(content, str):
                    raise ValueError("write_file: args.content must be a string")
                if not target.parent.is_dir():
                    raise ValueError(f"write_file: parent directory does not exist: {target.parent}")
                target.write_text(content, encoding="utf-8")
                result = f"wrote {len(content)} chars to {target}"
                record["redactions"] = 0
            else:  # pragma: no cover - guarded by construction in helpers
                raise ValueError(f"tool {name}: unsupported kind {spec.kind!r}")
            record["ok"] = True
            record["chars_out"] = len(result)
            return result
        finally:
            self.audit.append(record)


def docs_read_executor(
    roots: list[Path] | tuple[Path, ...],
    *,
    extra_write_roots: list[Path] | tuple[Path, ...] = (),
    enable_write: bool = False,
    approve: Callable[[str, dict], bool] | None = None,
    max_calls: int = 50,
    extra_redact_patterns: tuple[str, ...] = (),
) -> ScopedExecutor:
    """Standard rig: read_file + list_dir over `roots`, optional write_file."""
    read_roots = tuple(Path(r) for r in roots)
    specs = [
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file under an allowed root. path: relative or absolute.",
            args={"path": "relative or absolute path inside allowed roots"},
            tier="read",
            roots=read_roots,
            kind="read_file",
        ),
        ToolSpec(
            name="list_dir",
            description="List names in a directory under an allowed root.",
            args={"path": "directory path inside allowed roots"},
            tier="read",
            roots=read_roots,
            kind="list_dir",
        ),
    ]
    if enable_write:
        specs.append(
            ToolSpec(
                name="write_file",
                description="Write UTF-8 text to a file under an allowed write root. Parent must exist.",
                args={"path": "file path inside write roots", "content": "text to write"},
                tier="write",
                roots=tuple(Path(r) for r in extra_write_roots),
                kind="write_file",
            )
        )
    return ScopedExecutor(
        specs,
        enable_write=enable_write,
        approve=approve,
        max_calls=max_calls,
        extra_redact_patterns=extra_redact_patterns,
    )


def shell_spec(executables: tuple[str, ...], root: Path, name: str = "shell") -> ToolSpec:
    """Allowlisted argv executor spec (write tier)."""
    return ToolSpec(
        name=name,
        description=(
            "Run an allowlisted executable with an argv list (no shell "
            "interpretation), working directory pinned to the rig root."
        ),
        args={"argv": ["git", "status", "--short"], "timeout_s": 30},
        tier="write",
        roots=(Path(root),),
        kind="shell",
        executables=tuple(executables),
        shell_root=Path(root),
    )


def workspace_executor(
    read_roots: list[Path] | tuple[Path, ...] = (),
    write_roots: list[Path] | tuple[Path, ...] = (),
    shell_executables: tuple[str, ...] = (),
    shell_root: Path | None = None,
    **kwargs,
) -> ScopedExecutor:
    """Compose read/list (+ optional write/shell) into one executor.

    Extra kwargs (enable_write, approve, max_calls,
    extra_redact_patterns) pass through to ScopedExecutor.
    """
    specs: list[ToolSpec] = []
    if read_roots:
        specs.append(
            ToolSpec(
                name="read_file",
                description="Read a UTF-8 text file under an allowed root. path: relative to rig working directory or absolute.",
                args={"path": "path inside allowed roots"},
                tier="read",
                roots=tuple(Path(r) for r in read_roots),
                kind="read_file",
            )
        )
        specs.append(
            ToolSpec(
                name="list_dir",
                description="List names in a directory under an allowed root.",
                args={"path": "directory path inside allowed roots"},
                tier="read",
                roots=tuple(Path(r) for r in read_roots),
                kind="list_dir",
            )
        )
    if write_roots:
        specs.append(
            ToolSpec(
                name="write_file",
                description="Write UTF-8 text to a file under an allowed write root. Parent must exist.",
                args={"path": "file path inside write roots", "content": "text to write"},
                tier="write",
                roots=tuple(Path(r) for r in write_roots),
                kind="write_file",
            )
        )
    if shell_executables:
        root = shell_root or (Path(read_roots[0]) if read_roots else Path.cwd())
        specs.append(shell_spec(tuple(shell_executables), Path(root)))
    return ScopedExecutor(specs, **kwargs)
