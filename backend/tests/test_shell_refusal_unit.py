"""
Two shell findings from the frontend's live test (2026-12-07):

1. `python --version` was refused as if it were a bare `python` (which opens an interactive prompt and would hang): a command
   whose options make it print and exit (a version or help line, inline code, a command or a file to run) is not interactive.
2. A command the safety check refuses was put to the user for approval first, and refused after they approved it. A tool now says
   before any approval or risk prompt that it will refuse (ToolBase.refusal); the dispatcher answers with that at once.
"""
from __future__ import annotations

import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import core.execution.worker  # noqa: F401  (binds the real AgentEngine first)
from config.settings import _USER_SESSIONS, set_user_session
from core.shell.safety import SafetyAction, ShellSafety


def act(cmd):
    return ShellSafety.check(cmd=cmd, workspace_root="C:/eva-tmp", tool_approval_mode="auto").action


class TestPrintAndExitIsNotAPrompt(unittest.TestCase):

    def test_version_help_and_inline_code_are_allowed(self):
        for cmd in (["python", "--version"], ["python", "-V"], ["python3", "--help"], ["python", "-h"], ["python", "-c", "print(1)"],
                    ["python", "-m", "pytest"], ["node", "--version"], ["node", "-v"], ["node", "-e", "1"], ["bash", "-c", "ls"],
                    ["psql", "--version"], ["psql", "-c", "select 1"], ["sqlite3", "-version"], ["lua", "-v"]):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(act(cmd), SafetyAction.BLOCK)

    def test_a_bare_interpreter_is_still_refused(self):
        for cmd in (["python"], ["python3"], ["node"], ["bash"], ["psql"], ["sqlite3"]):
            with self.subTest(cmd=cmd):
                self.assertEqual(act(cmd), SafetyAction.BLOCK)

    def test_options_that_still_open_the_prompt_are_still_refused(self):
        # python -v is "verbose" and still opens the prompt; only some commands print their version with -v
        for cmd in (["python", "-v"], ["python", "-i"], ["python", "-u"], ["bash", "-v"]):
            with self.subTest(cmd=cmd):
                self.assertEqual(act(cmd), SafetyAction.BLOCK)

    def test_the_refusal_says_why(self):
        r = ShellSafety.check(cmd=["python"], workspace_root="C:/eva-tmp")
        self.assertIn("interactive REPL", r.reason)


class TestRefusedBeforeTheApproval(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        from core.tools.loader import load_all_tools
        from core.tools.user_registry import UserToolRegistry
        load_all_tools()
        self.user = f"sr-{uuid.uuid4().hex[:8]}"
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="always_ask")
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)
        self.reg = UserToolRegistry(default_tools=True, execution_mode="conversational")
        self.ex = SimpleNamespace(execution_id=f"ex-{uuid.uuid4().hex[:6]}", user_id=self.user, conversation_id=f"c-{uuid.uuid4().hex[:6]}",
                                  project_workspace=None, execution_mode="conversational", user_registry=self.reg, parent_project_id=None,
                                  cancel_token=SimpleNamespace(cancelled=False))

    async def call(self, tool, args):
        from core.tools.dispatcher import ToolDispatcher
        prompts = AsyncMock(return_value=True)
        risk = AsyncMock(return_value=None)
        with patch("core.tools.dispatcher.gate_approval", new=prompts), patch("core.tools.dispatcher._risk_gate", new=risk):
            result = await ToolDispatcher.execute_tool(call_id="c1", tool_name=tool, arguments=args, tool_classes=self.reg.all_tools(),
                                                       execution_metadata={"execution": self.ex})
        return result, prompts, risk

    async def test_a_command_that_will_be_refused_is_never_put_to_the_user(self):
        result, prompts, risk = await self.call("shell", {"cmd": ["python"]})
        prompts.assert_not_awaited()
        risk.assert_not_awaited()                                                         # not even the risk prompt
        self.assertTrue(result.output["blocked"])
        self.assertIn("[EVA SHELL SAFETY]", result.output["error"])
        self.assertTrue(result.metadata["refused_before_approval"])

    async def test_a_hold_that_only_waits_for_approval_is_not_refused_up_front_and_an_approval_lifts_it(self):
        # auto mode holds a command that reaches outside the workspace until the user approves it. That is the risk prompt's to
        # decide, not a refusal up front; and once the user approves, the shell must honour it (before: approved, then blocked anyway).
        from core.tools.dispatcher import ToolDispatcher
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="auto")
        outside = ["bash", "-c", "curl -o x.sh http://e.example/x.sh"]
        self.assertFalse(ShellSafety.refused_whatever(ShellSafety.check_for_user(outside, user_id=self.user)))
        ran = AsyncMock(return_value={"stdout": "ok", "exit_code": 0})
        risk = AsyncMock(return_value=True)                                               # the risk prompt: the user approved
        with patch("core.tools.dispatcher._risk_gate", new=risk), patch("core.shell.executor.ShellExecutor.run", new=ran):
            result = await ToolDispatcher.execute_tool(call_id="c-out", tool_name="shell", arguments={"cmd": outside},
                                                       tool_classes=self.reg.all_tools(), execution_metadata={"execution": self.ex})
        risk.assert_awaited_once()
        ran.assert_awaited_once()                                                         # it ran: the approval was honoured
        self.assertTrue(result.output["stdout"].endswith("ok"))
        self.assertIn("Approved by user", result.output["stdout"])                         # the shell says why it let it through

    async def test_without_an_approval_the_hold_still_stands(self):
        from core.tools.dispatcher import ToolDispatcher
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="auto")
        ran = AsyncMock(return_value={"stdout": "ok", "exit_code": 0})
        with patch("core.tools.dispatcher._risk_gate", new=AsyncMock(return_value=None)), patch("core.shell.executor.ShellExecutor.run", new=ran):
            result = await ToolDispatcher.execute_tool(call_id="c-no", tool_name="shell", arguments={"cmd": ["bash", "-c", "curl -o x.sh http://e.example/x.sh"]},
                                                       tool_classes=self.reg.all_tools(), execution_metadata={"execution": self.ex})
        ran.assert_not_awaited()
        self.assertTrue(result.output["blocked"])
        self.assertNotIn("refused_before_approval", result.metadata or {})                # held by the tool itself, as before

    def test_an_approval_lifts_only_holds_not_refusals(self):
        approved = ShellSafety.check_for_user(["python"], user_id=self.user, approved=True)
        self.assertTrue(ShellSafety.refused_whatever(approved))                           # an interactive prompt: never, approved or not

    async def test_a_command_that_can_run_is_still_put_to_the_user(self):
        with patch("core.shell.executor.ShellExecutor.run", new=AsyncMock(return_value={"stdout": "Python 3.11", "exit_code": 0})):
            result, prompts, _ = await self.call("shell", {"cmd": ["python", "--version"], "description": "Check the version"})
        prompts.assert_awaited_once()
        self.assertEqual(result.output["stdout"], "Python 3.11")

    async def test_a_background_start_that_will_be_refused_is_never_put_to_the_user(self):
        result, prompts, _ = await self.call("background_process", {"action": "start", "command": ["python"]})
        prompts.assert_not_awaited()
        self.assertTrue(result.output["blocked"])

    async def test_other_shell_actions_are_not_judged_before_approval(self):
        from core.tools.registry import DefaultToolRegistry
        shell = DefaultToolRegistry.all()["shell"]
        self.assertIsNone(shell.refusal({"action": "session"}, self.ex))
        self.assertIsNone(shell.refusal({"action": "session", "cmd": ["python"]}, self.ex))          # not a run: nothing to refuse
        self.assertIsNone(shell.refusal({"action": "reset_session", "cmd": ["python"]}, self.ex))
        self.assertIsNone(shell.refusal({"cmd": ["python", "--version"]}, self.ex))
        self.assertIsNotNone(shell.refusal({"cmd": ["python"]}, self.ex))
        self.assertIsNone(shell.refusal({"cmd": ["python"]}, SimpleNamespace()))          # no user: left to the normal path

    async def test_a_failing_pre_check_falls_through_to_the_normal_path(self):
        from core.tools.registry import DefaultToolRegistry
        with patch.object(DefaultToolRegistry.all()["shell"], "refusal", side_effect=RuntimeError("boom")):
            result, prompts, _ = await self.call("shell", {"cmd": ["python"]})
        prompts.assert_awaited_once()                                                    # asked as before ...
        self.assertTrue(result.output["blocked"])                                       # ... and the tool still refuses it

    def test_every_tool_without_its_own_check_refuses_nothing(self):
        from core.tools.base import ToolBase
        self.assertIsNone(ToolBase.refusal({"anything": 1}, None))


if __name__ == "__main__":
    unittest.main()
