"""
A command written as one string where a list of arguments is expected (2026-12-08, found in the P-30 live check: a model was refused six
times in a row for shell(cmd='bash -c "od -c sea.txt | head -3"')). core/shell/command_args.py, the shell and background_process argument
models, and the dispatcher handing the split list (never the string) to its gates.
"""
from __future__ import annotations

import sys
import unittest
from unittest.mock import AsyncMock, patch

from core.shell.command_args import split_command
from tests.restore_support import RestoreEnv


class TestSplitting(unittest.TestCase):

    def test_a_string_is_split_the_way_it_plainly_means(self):
        self.assertEqual(split_command('bash -c "od -c sea.txt | head -3"'), ["bash", "-c", "od -c sea.txt | head -3"])
        self.assertEqual(split_command("git commit -m 'two words'"), ["git", "commit", "-m", "two words"])
        self.assertEqual(split_command("npm   run  dev"), ["npm", "run", "dev"])

    def test_backslashes_are_kept(self):
        self.assertEqual(split_command(r"python C:\Users\x\a.py --n 3"), ["python", r"C:\Users\x\a.py", "--n", "3"])

    def test_what_cannot_be_split_and_what_is_not_a_string_are_left_alone(self):
        self.assertEqual(split_command('echo "unclosed'), 'echo "unclosed')
        for value in (["ls", "-l"], None, "", "   ", 3):
            self.assertEqual(split_command(value), value)

    def test_both_tools_accept_a_string_and_still_take_a_list(self):
        from pydantic import ValidationError
        from tools.default.process_tools import BackgroundProcessArgs
        from tools.default.shell_tool import ShellArgs
        self.assertEqual(ShellArgs.model_validate({"cmd": "echo hi"}).cmd, ["echo", "hi"])
        self.assertEqual(ShellArgs.model_validate({"cmd": ["echo", "hi"]}).cmd, ["echo", "hi"])
        self.assertEqual(BackgroundProcessArgs.model_validate({"action": "start", "command": "npm run dev"}).command, ["npm", "run", "dev"])
        with self.assertRaises(ValidationError):
            ShellArgs.model_validate({"cmd": 'echo "unclosed'})                  # still refused, and the model is told


class TestThroughTheDispatcher(RestoreEnv):

    async def test_a_string_command_runs_and_the_gates_judge_the_list(self):
        from core.tools import dispatcher
        seen = []
        real = dispatcher._risk_gate

        async def spy(tool_cls, tool_name, call_id, execution_obj, user_id, arguments):
            seen.append(arguments)
            return await real(tool_cls, tool_name, call_id, execution_obj, user_id, arguments)
        await self.turn()
        with patch.object(dispatcher, "_risk_gate", new=spy):
            out = await self.call("shell", {"cmd": 'python -c "print(6*7)"'})
        self.assertEqual(seen[0]["cmd"], ["python", "-c", "print(6*7)"])
        self.assertIn("42", str(out.output))


if __name__ == "__main__":
    unittest.main()
