import sys
import tempfile
import unittest
from pathlib import Path

from gemini_piggyback.executor import (
    BudgetExceeded,
    ScopedExecutor,
    docs_read_executor,
    shell_spec,
)
from gemini_piggyback.toolloop import ToolLoop


class SeqAsk:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.replies.pop(0)


class ExecutorCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "docs" / "note.txt").write_text("hello docs\n", encoding="utf-8")

    def executor(self, **kw):
        return docs_read_executor([self.root], **kw)


class ReadScopeTest(ExecutorCase):
    def test_read_inside_root(self):
        ex = self.executor()
        out = ex.execute("read_file", {"path": str(self.root / "docs" / "note.txt")})
        self.assertEqual(out, "hello docs\n")

    def test_escape_with_dotdot_rejected(self):
        ex = self.executor()
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            ex.execute("read_file", {"path": str(self.root / "docs" / ".." / ".." / "outside.txt")})

    def test_absolute_outside_rejected(self):
        ex = self.executor()
        with self.assertRaises(PermissionError):
            ex.execute("read_file", {"path": str(Path(self.tmp.name) / "outside.txt")})

    def test_deny_segment_and_filenames(self):
        (self.root / "captures").mkdir()
        (self.root / "captures" / "x.txt").write_text("cap\n", encoding="utf-8")
        (self.root / "docs" / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
        (self.root / "docs" / "key.pem").write_text("pem\n", encoding="utf-8")
        ex = self.executor()
        for rel in ("captures/x.txt", "docs/.env", "docs/key.pem"):
            with self.assertRaises(PermissionError, msg=rel):
                ex.execute("read_file", {"path": str(self.root / rel)})

    def test_list_dir_inside_ok(self):
        ex = self.executor()
        out = ex.execute("list_dir", {"path": str(self.root / "docs")})
        self.assertIn("note.txt", out)


class WriteTierTest(ExecutorCase):
    def test_write_tool_absent_by_default(self):
        ex = self.executor()
        self.assertNotIn("write_file", ex.tools)

    def test_write_disabled_without_enable(self):
        ex = docs_read_executor([self.root], extra_write_roots=[self.root], enable_write=False)
        self.assertNotIn("write_file", ex.tools)
        ex2 = docs_read_executor([self.root], extra_write_roots=[self.root], enable_write=True)
        # enable_write at construction registers the tool; a second
        # executor without it cannot be built via the helper, so flip
        # the flag to simulate a misconfigured rig.
        ex2.enable_write = False
        with self.assertRaises(PermissionError):
            ex2.execute("write_file", {"path": str(self.root / "docs" / "n.txt"), "content": "x"})

    def test_write_approver_gates(self):
        target = self.root / "docs" / "out.txt"
        denied = docs_read_executor(
            [self.root],
            extra_write_roots=[self.root],
            enable_write=True,
            approve=lambda name, args: False,
        )
        with self.assertRaises(PermissionError):
            denied.execute("write_file", {"path": str(target), "content": "data"})
        self.assertFalse(target.exists())

        allowed = docs_read_executor(
            [self.root],
            extra_write_roots=[self.root],
            enable_write=True,
            approve=lambda name, args: True,
        )
        result = allowed.execute("write_file", {"path": str(target), "content": "data"})
        self.assertIn("wrote 4 chars", result)
        self.assertEqual(target.read_text(encoding="utf-8"), "data")
        self.assertTrue(allowed.audit[-1]["ok"])
        self.assertEqual(allowed.audit[-1]["tier"], "write")


class RedactionTest(ExecutorCase):
    def test_patterns_filter_and_count(self):
        aws = "AK" + "IA" + "IOSFODNN7EXAMPLE"
        gh = "ghp_" + "x" * 36
        text = f"aws={aws} gh={gh} " + "api_key = " + "super" + "secretvalue123" + " end"
        ex = self.executor()
        out = ex.redact_text(text)
        self.assertNotIn(aws, out)
        self.assertNotIn(gh, out)
        self.assertNotIn("supersecretvalue123", out)
        self.assertIn("[FILTERED]", out)
        self.assertGreaterEqual(ex.redaction_count, 3)

    def test_read_output_redacted_and_audit_clean(self):
        aws = "AK" + "IA" + "IOSFODNN7EXAMPLE"
        (self.root / "docs" / "leak.txt").write_text(f"key {aws}\n", encoding="utf-8")
        ex = self.executor()
        out = ex.execute("read_file", {"path": str(self.root / "docs" / "leak.txt")})
        self.assertNotIn(aws, out)
        self.assertNotIn(aws, repr(ex.audit))


class BudgetTest(ExecutorCase):
    def test_budget_exceeded_is_fatal(self):
        ex = self.executor(max_calls=1)
        ex.execute("read_file", {"path": str(self.root / "docs" / "note.txt")})
        with self.assertRaises(BudgetExceeded) as ctx:
            ex.execute("read_file", {"path": str(self.root / "docs" / "note.txt")})
        self.assertTrue(ctx.exception.fatal)

    def test_budget_stops_tool_loop(self):
        ex = self.executor(max_calls=1)
        note = (self.root / "docs" / "note.txt").as_posix()
        calls = '<calls>{"calls": [{"id": "1", "tool": "read_file", "args": {"path": "' + note + '"}}]}</calls>'
        ask = SeqAsk([calls, calls, calls])
        loop = ToolLoop(ask, ex, redact=ex.redact_text)
        with self.assertRaises(BudgetExceeded):
            loop.run("read the note twice")


class ShellTest(ExecutorCase):
    pyexe = Path(sys.executable).name.removesuffix(".exe")

    def shell_only(self, **kw):
        kw.setdefault("enable_write", True)
        return ScopedExecutor([shell_spec((self.pyexe,), self.root)], **kw)

    def test_allowed_run_and_cwd_pinned(self):
        ex = self.shell_only()
        out = ex.execute(
            "shell",
            {"argv": [sys.executable, "-c", "import os; print(os.getcwd())"]},
        )
        self.assertIn("exit=0", out)
        self.assertIn(self.root.name, out.replace("\\", "/"))

    def test_disallowed_executable_rejected(self):
        ex = self.shell_only()
        with self.assertRaises(PermissionError):
            ex.execute("shell", {"argv": ["definitely-not-allowlisted-xyz", "--version"]})

    def test_timeout_enforced(self):
        ex = self.shell_only()
        with self.assertRaises(RuntimeError):
            ex.execute(
                "shell",
                {
                    "argv": [sys.executable, "-c", "import time; time.sleep(5)"],
                    "timeout_s": 1,
                },
            )

    def test_approver_denies_shell(self):
        ex = self.shell_only(approve=lambda name, args: False)
        with self.assertRaises(PermissionError):
            ex.execute("shell", {"argv": [sys.executable, "-c", "print(1)"]})


class CompactionTest(unittest.TestCase):
    def test_old_tool_results_compacted(self):
        class EchoExecutor:
            tools = {"read_file": {"description": "x", "args": {"path": "p"}}}

            def execute(self, name, args):
                return args["path"][0].upper() * 3000

        def calls(letter):
            return (
                '<calls>{"calls": [{"id": "1", "tool": "read_file", '
                f'"args": {{"path": "{letter}.txt"}}}}]}}</calls>'
            )

        ask = SeqAsk([calls("a"), calls("b"), calls("c"), "<final>ok</final>"])
        loop = ToolLoop(ask, EchoExecutor(), compact_threshold_chars=3000)
        self.assertEqual(loop.run("read three files"), "ok")
        third = ask.prompts[3]
        self.assertIn("[compacted", third)
        self.assertNotIn("A" * 500, third)  # oldest result stubbed
        self.assertIn("C" * 500, third)  # newest result verbatim

    def test_batched_results_compact_per_block(self):
        class EchoExecutor:
            tools = {"read_file": {"description": "x", "args": {"path": "p"}}}

            def execute(self, name, args):
                return args["path"][0].upper() * 3000

        batched = (
            '<calls>{"calls": ['
            '{"id": "1", "tool": "read_file", "args": {"path": "a.txt"}}, '
            '{"id": "2", "tool": "read_file", "args": {"path": "b.txt"}}, '
            '{"id": "3", "tool": "read_file", "args": {"path": "c.txt"}}]}</calls>'
        )
        ask = SeqAsk([batched, "<final>ok</final>"])
        loop = ToolLoop(ask, EchoExecutor(), compact_threshold_chars=3000)
        self.assertEqual(loop.run("batch read"), "ok")
        second = ask.prompts[1]
        self.assertIn("[compacted", second)  # first block stubbed despite batching
        self.assertNotIn("A" * 500, second)
        self.assertIn("B" * 500, second)  # middle block kept (last two)
        self.assertIn("C" * 500, second)


if __name__ == "__main__":
    unittest.main()
