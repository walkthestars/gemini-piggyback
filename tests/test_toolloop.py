import unittest

from gemini_piggyback.toolloop import AskHuman, ToolLoop, ToolLoopError


class FakeExecutor:
    tools = {
        "read_file": {"description": "read a file", "args": {"path": "string"}},
        "run_cmd": {"description": "run a command", "args": {"cmd": "string"}},
    }

    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def execute(self, name, args):
        self.calls.append((name, dict(args)))
        result = self.results.get(name, f"result-of-{name}")
        if isinstance(result, Exception):
            raise result
        return result


class ScriptedAsk:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError("script exhausted")
        return self.replies.pop(0)


class TestToolLoop(unittest.TestCase):
    def test_calls_then_final(self):
        ask = ScriptedAsk(
            [
                '<calls>{"calls": [{"id": "1", "tool": "read_file", "args": {"path": "a.txt"}}]}</calls>',
                "<final>done</final>",
            ]
        )
        ex = FakeExecutor({"read_file": "file-contents"})
        loop = ToolLoop(ask, ex)
        self.assertEqual(loop.run("read a.txt"), "done")
        self.assertEqual(ex.calls, [("read_file", {"path": "a.txt"})])
        self.assertIn("file-contents", ask.prompts[1])
        self.assertIn('<tool_result id="1"', ask.prompts[1])
        self.assertIn("You are the reasoning brain", ask.prompts[0])

    def test_unknown_tool_feeds_error_back(self):
        ask = ScriptedAsk(
            [
                '<calls>{"calls": [{"id": "9", "tool": "nope", "args": {}}]}</calls>',
                "<final>recovered</final>",
            ]
        )
        loop = ToolLoop(ask, FakeExecutor())
        self.assertEqual(loop.run("try unknown"), "recovered")
        self.assertIn('ok="false"', ask.prompts[1])
        self.assertIn("unknown tool", ask.prompts[1])

    def test_executor_exception_feeds_error_back(self):
        ask = ScriptedAsk(
            [
                '<calls>{"calls": [{"id": "1", "tool": "run_cmd", "args": {"cmd": "x"}}]}</calls>',
                "<final>handled</final>",
            ]
        )
        ex = FakeExecutor({"run_cmd": RuntimeError("boom")})
        loop = ToolLoop(ask, ex)
        self.assertEqual(loop.run("run x"), "handled")
        self.assertIn("RuntimeError: boom", ask.prompts[1])

    def test_result_truncation(self):
        big = "y" * 5000
        ask = ScriptedAsk(
            [
                '<calls>{"calls": [{"id": "1", "tool": "read_file", "args": {}}]}</calls>',
                "<final>ok</final>",
            ]
        )
        loop = ToolLoop(ask, FakeExecutor({"read_file": big}), max_result_chars=100)
        self.assertEqual(loop.run("read"), "ok")
        second = ask.prompts[1]
        self.assertIn("[truncated:", second)
        # Truncation bounds the tool-result block (prompts now re-pack
        # charter + transcript per turn).
        block = second.split("<tool_result")[1].split("</tool_result>")[0]
        self.assertLess(len(block), 250)

    def test_tool_refusal_ask_becomes_correction(self):
        # Model falsely claims tools unavailable -> loop corrects and
        # continues instead of raising AskHuman.
        ask = ScriptedAsk(
            [
                "<ask>I do not have `list_dir` or `read_file` tool access in this environment</ask>",
                '<calls>{"calls": [{"id": "1", "tool": "read_file", "args": {}}]}</calls>',
                "<final>done</final>",
            ]
        )
        loop = ToolLoop(ask, FakeExecutor({"read_file": "contents"}))
        self.assertEqual(loop.run("task"), "done")

    def test_ask_frame_raises(self):
        ask = ScriptedAsk(["<ask>which file?</ask>"])
        loop = ToolLoop(ask, FakeExecutor())
        with self.assertRaises(AskHuman):
            loop.run("ambiguous")

    def test_unparseable_replies_exhaust(self):
        ask = ScriptedAsk(["no frame here", "still none", "and none"])
        loop = ToolLoop(ask, FakeExecutor())
        with self.assertRaises(ToolLoopError):
            loop.run("task")


if __name__ == "__main__":
    unittest.main()
