"""
What a tool call is for, on its approval prompt (frontend request, 2026-12-07).

`purpose` on `approval_required` (the chat stream), `execution.awaiting_approval` (the app-wide feed), the `GET /executions/running`
row of a waiting run and the record's gate event: the model's own short reason when the tool takes one (`purpose_arg`: shell and
background_process, argument `description`), else the title of the plan step the run is on, else null. One line, cut to 200
characters. It is the model's claim: never checked, shown beside the call, which stays what the user approves; a reworded reason must
not make a repeated command look new to the duplicate-call guard. The real gate_approval is driven as in
tests/test_running_approval_fields_unit.py.
"""
from __future__ import annotations

import asyncio
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import core.execution.worker  # noqa: F401  (binds the real AgentEngine first, see test_daemon_approval_unit.py)
from core.broker import local_broker
from core.tools import approval
from core.tools.approval import MAX_PURPOSE_CHARS, purpose_for
from tests.test_running_approval_fields_unit import _execution, _hash, _rows, _uid


def _tools():
    from core.tools.loader import load_all_tools
    from core.tools.registry import DefaultToolRegistry
    load_all_tools()
    return DefaultToolRegistry.all()


class TestWhatThePurposeIs(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _tools()

    def test_the_models_own_reason_comes_first(self):
        ex = SimpleNamespace(current_step_title="Step title")
        self.assertEqual(purpose_for(ex, "shell", {"cmd": ["pytest"], "description": "Run the unit tests"}), "Run the unit tests")
        self.assertEqual(purpose_for(ex, "background_process", {"action": "start", "description": "Start the dev server"}), "Start the dev server")

    def test_without_one_the_plan_steps_title(self):
        ex = SimpleNamespace(current_step_title="Install the dependencies")
        for args in ({"cmd": ["npm", "i"]}, {"cmd": ["npm", "i"], "description": "   "}, {"cmd": ["x"], "description": 7}):
            with self.subTest(args=args):
                self.assertEqual(purpose_for(ex, "shell", args), "Install the dependencies")

    def test_without_either_nothing(self):
        self.assertIsNone(purpose_for(SimpleNamespace(), "shell", {"cmd": ["ls"]}))
        self.assertIsNone(purpose_for(None, "shell", {"cmd": ["ls"]}))
        self.assertIsNone(purpose_for(SimpleNamespace(current_step_title=None), "shell", None))

    def test_a_description_argument_of_another_tool_is_not_a_purpose(self):
        # a daemon's or an agent's `description` describes the thing being made, not why the call is made
        tools = _tools()
        named = [n for n, c in tools.items() if "description" in getattr(getattr(c, "args_schema", None), "model_fields", {})
                 and getattr(c, "purpose_arg", None) is None]
        self.assertTrue(named)                                                    # there are such tools
        for name in named[:5]:
            with self.subTest(tool=name):
                self.assertIsNone(purpose_for(SimpleNamespace(), name, {"description": "A daemon that checks mail"}))

    def test_an_unknown_tool_falls_back_too(self):
        self.assertEqual(purpose_for(SimpleNamespace(current_step_title="Step 2"), "mcp_whatever", {"description": "x"}), "Step 2")

    def test_it_is_one_short_line(self):
        ex = SimpleNamespace()
        got = purpose_for(ex, "shell", {"description": "Run\nthe\ttests\x00  now  "})
        self.assertEqual(got, "Run the tests now")
        long = purpose_for(ex, "shell", {"description": "x" * 500})
        self.assertEqual(len(long), MAX_PURPOSE_CHARS)
        self.assertTrue(long.endswith("…"))
        self.assertEqual(purpose_for(ex, "shell", {"description": "y" * MAX_PURPOSE_CHARS}), "y" * MAX_PURPOSE_CHARS)

    def test_it_never_raises(self):
        class Weird:
            @property
            def current_step_title(self):
                raise RuntimeError("boom")
        self.assertIsNone(purpose_for(Weird(), "shell", {"cmd": ["ls"]}))
        with patch("core.tools.registry.DefaultToolRegistry.all", side_effect=RuntimeError("no registry")):
            self.assertEqual(purpose_for(SimpleNamespace(current_step_title="S"), "shell", {"description": "d"}), "S")


class TestWhichToolsTakeAReason(unittest.TestCase):

    def test_shell_and_background_process_take_a_description_and_say_so(self):
        tools = _tools()
        for name in ("shell", "background_process"):
            with self.subTest(tool=name):
                cls = tools[name]
                self.assertEqual(cls.purpose_arg, "description")
                field = cls.args_schema.model_fields["description"]
                self.assertFalse(field.is_required())                            # optional: a call without it still works
                self.assertIn("approval", field.description)
        self.assertIn("description", tools["shell"].description)               # the tool text asks for it

    def test_a_purpose_arg_always_names_a_real_argument(self):
        for name, cls in _tools().items():
            arg = getattr(cls, "purpose_arg", None)
            if arg:
                with self.subTest(tool=name):
                    self.assertIn(arg, cls.args_schema.model_fields)

    def test_the_shell_still_runs_with_a_description(self):
        tools = _tools()
        args = tools["shell"].args_schema(cmd=["echo", "hi"], description="Say hi")
        self.assertEqual((args.cmd, args.description), (["echo", "hi"], "Say hi"))


class _Gate:
    def __init__(self, test, execution, arguments, tool="shell"):
        for name in ("write_gate_marker", "delete_gate_marker"):
            p = patch.object(approval, name)
            p.start()
            test.addCleanup(p.stop)
        self.execution = execution
        self.task = asyncio.ensure_future(approval.gate_approval(
            execution=execution, call_id="c1", tool_name=tool, authority="mutating", arguments=arguments, timeout_seconds=30, scope="tool"))
        test.addCleanup(self.task.cancel)

    async def token(self):
        from core.execution.redis_registry import redis_execution_registry
        client = await redis_execution_registry.connect()
        for _ in range(250):
            token = await client.hget(f"execution:{self.execution.execution_id}", "pending_approval_token")
            if token:
                return token
            await asyncio.sleep(0.02)
        raise AssertionError("the approval never became pending")


class TestWhereItIsShown(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        _tools()
        self.events = []

        async def publish(user_id, payload):
            self.events.append(payload)
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)
        self.recorded = []

        async def record(execution, canon):
            self.recorded.append(canon)
        r = patch.object(approval, "_record_gate", new=record)
        r.start()
        self.addCleanup(r.stop)

    def frame(self, ex):
        return [c for c in local_broker.get_shadow_buffer(ex.execution_id).chunks_from(0) if c.get("type") == "approval_required"][0]

    async def test_the_stream_the_feed_the_running_row_and_the_record_all_carry_it(self):
        user = _uid("u")
        ex = await _execution(user)
        gate = _Gate(self, ex, {"cmd": ["pytest", "-q"], "description": "Run the unit tests"})
        token = await gate.token()
        self.assertEqual(self.frame(ex)["purpose"], "Run the unit tests")
        waiting = [e for e in self.events if e.get("event") == "execution.awaiting_approval"][0]
        self.assertEqual(waiting["purpose"], "Run the unit tests")
        self.assertEqual((await _rows(user))[ex.execution_id].purpose, "Run the unit tests")
        self.assertEqual([c.get("purpose") for c in self.recorded if c.get("event") == "requested"], ["Run the unit tests"])
        from core.tools.approval import resolve_approval
        self.assertTrue(await resolve_approval(token, approved=True))
        self.assertTrue(await gate.task)
        self.assertNotIn("pending_approval_purpose", await _hash(ex))        # cleared with the question

    async def test_a_plan_step_title_stands_in_and_null_when_there_is_nothing(self):
        user = _uid("u")
        ex = await _execution(user)
        ex.current_step_title = "Set up the database"
        gate = _Gate(self, ex, {"cmd": ["createdb", "app"]})
        token = await gate.token()
        self.assertEqual(self.frame(ex)["purpose"], "Set up the database")
        self.assertEqual((await _rows(user))[ex.execution_id].purpose, "Set up the database")
        from core.tools.approval import resolve_approval
        await resolve_approval(token, approved=True)
        await gate.task

        ex2 = await _execution(user)
        gate2 = _Gate(self, ex2, {"path": "a.txt", "content": "x"}, tool="write_file")
        token2 = await gate2.token()
        self.assertIsNone(self.frame(ex2)["purpose"])
        self.assertIsNone((await _rows(user))[ex2.execution_id].purpose)
        await resolve_approval(token2, approved=False)
        await gate2.task

    async def test_the_plan_runner_names_the_step_on_the_run(self):
        import inspect
        from core.execution import pev_runner
        src = inspect.getsource(pev_runner)
        self.assertIn('execution.current_step_title = step.get("title")', src)


class TestTheDuplicateGuardIgnoresTheReason(unittest.IsolatedAsyncioTestCase):
    """A model that repeats one command with a reworded `description` is still repeating it."""

    async def run_calls(self, argument_list):
        from core.types import ErrorChunk, ToolExecutionResult, ToolExecutionStatus
        from tests.test_duplicate_tool_call_unit import _build_agent, _collect, _sequence_stream, _text_stream, _toolcall_stream
        agent, handler, dispatcher = _build_agent()
        handler.tool_classes["shell"] = _tools()["shell"]                           # MUTATING: 3 in a row is the limit
        handler.create_message = _sequence_stream(*[_toolcall_stream("shell", a, f"call_{i}") for i, a in enumerate(argument_list)],
                                                  _text_stream("done"))
        dispatcher.execute_tool.side_effect = [ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output={}, metadata=None)
                                               for _ in argument_list]
        chunks = await _collect(agent.call(messages=[{"role": "user", "content": "hi"}], stream=True))
        return [c for c in chunks if isinstance(c, ErrorChunk) and c.error_type == "duplicate_tool_call"], dispatcher

    async def test_the_same_command_with_new_words_still_trips_the_guard(self):
        tripped, dispatcher = await self.run_calls([{"cmd": ["ls"], "description": f"look again, attempt {i}"} for i in range(5)])
        self.assertTrue(tripped)
        self.assertEqual(dispatcher.execute_tool.call_count, 2)                    # the third identical command never runs

    async def test_different_commands_with_the_same_words_are_still_different(self):
        tripped, dispatcher = await self.run_calls([{"cmd": ["ls", str(i)], "description": "look"} for i in range(5)])
        self.assertFalse(tripped)
        self.assertEqual(dispatcher.execute_tool.call_count, 5)


if __name__ == "__main__":
    unittest.main()
