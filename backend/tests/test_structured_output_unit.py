"""
A-07 closed (2026-12-09): handoff between agents by files plus a checked, structured answer.

  * delegate_to_agent(output_schema=...): the helper is told to end with one JSON object matching the schema; EVA finds and checks it
    (core/agents/structured_output.py) and asks once more with the errors when it does not match; `structured` on success, `schema_errors`
    when it still does not match; refused with background=true or an invalid schema.
  * The handoff instruction: the scratch line every writing run gets, two data-producing default agents and two orchestrator skills.
"""
from __future__ import annotations

import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.agents import structured_output as so
from core.tools.base import ToolResult

BACKEND = pathlib.Path(__file__).resolve().parent.parent
NL, FENCE = chr(10), "`" * 3
SCHEMA = {"type": "object", "properties": {"count": {"type": "integer"}, "path": {"type": "string"}}, "required": ["count"]}


def answer(obj_text: str, before: str = "Here it is.") -> str:
    return before + NL + FENCE + "json" + NL + obj_text + NL + FENCE


class TestTheHelpers(unittest.TestCase):

    def test_finding_the_object(self):
        self.assertEqual(so.extract(answer('{"count": 3}')), ({"count": 3}, None))
        two = answer('{"count": 1}', "First:") + NL + answer('{"count": 2}', "Final:")
        self.assertEqual(so.extract(two)[0], {"count": 2})                       # the last block wins
        self.assertEqual(so.extract('{"count": 4}')[0], {"count": 4})             # bare JSON
        self.assertEqual(so.extract('Result:' + NL + '{"count": 5}')[0], {"count": 5})
        value, problem = so.extract("no JSON here")
        self.assertIsNone(value)
        self.assertIn("did not end with a JSON object", problem)

    def test_checking_it(self):
        self.assertEqual(so.check({"count": 2, "path": "a.json"}, SCHEMA), [])
        problems = so.check({"count": "two"}, SCHEMA)
        self.assertEqual(problems, ["count: 'two' is not of type 'integer'"])
        self.assertIn("(top level): 'count' is a required property", so.check({}, SCHEMA))
        self.assertLessEqual(len(so.check({}, {"type": "object", "required": [f"k{i}" for i in range(9)]})), 5)

    def test_a_schema_is_checked_before_use(self):
        self.assertIsNone(so.schema_problem(SCHEMA))
        for bad in (None, {}, "string", {"type": "nonsense"}):
            self.assertIsNotNone(so.schema_problem(bad), bad)
        with patch("config.settings.DELEGATE_OUTPUT_SCHEMA_MAX_CHARS", 10):
            self.assertIn("larger than", so.schema_problem(SCHEMA))

    def test_what_the_helper_is_told(self):
        text = so.instruction(SCHEMA)
        self.assertIn("exactly one JSON object", text)
        self.assertIn('"required"', text)
        again = so.correction("old answer " * 1000, ["count: wrong"])
        self.assertIn("- count: wrong", again)
        self.assertLess(len(again), 3400)


class TestTheDelegation(unittest.IsolatedAsyncioTestCase):

    def tool(self):
        from tools.default.delegate_tool import DelegateToAgentTool
        t = DelegateToAgentTool()
        t.execution, t.call_id = SimpleNamespace(user_id="u", conversation_id="c", execution_id="e"), "call-7"
        return t

    async def run_with(self, outputs, **args):
        t = self.tool()
        seen = []

        async def fake_run(a):
            if a.get("output_schema") is not None:
                return await real(a)
            seen.append((t.call_id, a["task"]))
            return ToolResult(result=outputs[len(seen) - 1])
        real = t.run
        with patch.object(t, "run", side_effect=fake_run):
            out = await t.run({"agent_name": "scout", "task": "Count the files.", "output_schema": SCHEMA, **args})
        return out.result, seen, t

    async def test_a_matching_answer_comes_back_structured(self):
        result, seen, t = await self.run_with([{"agent_name": "scout", "output": answer('{"count": 12}')}])
        self.assertEqual((result["structured"], result["schema_ok"], result["schema_attempts"]), ({"count": 12}, True, 1))
        self.assertIn("Count the files.", seen[0][1])
        self.assertIn("exactly one JSON object", seen[0][1])
        self.assertEqual(t.call_id, "call-7")

    async def test_a_wrong_answer_is_asked_again_with_the_errors(self):
        result, seen, t = await self.run_with([{"agent_name": "scout", "output": answer('{"count": "twelve"}')},
                                               {"agent_name": "scout", "output": answer('{"count": 12}')}])
        self.assertEqual((result["structured"], result["schema_attempts"]), ({"count": 12}, 2))
        self.assertEqual([c for c, _t in seen], ["call-7", "call-7#retry-1"])     # the retry is a delegation of its own
        self.assertIn("count: 'twelve' is not of type 'integer'", seen[1][1])
        self.assertEqual(t.call_id, "call-7")                                      # the tool's own call id is put back

    async def test_still_wrong_after_the_retries_says_why(self):
        result, seen, _t = await self.run_with([{"agent_name": "scout", "output": "no json"}] * 2)
        self.assertEqual((result["structured"], result["schema_ok"], result["schema_attempts"]), (None, False, 2))
        self.assertIn("did not end with a JSON object", result["schema_errors"][0])
        self.assertEqual(result["output"], "no json")

    async def test_a_failed_or_stopped_helper_is_not_checked(self):
        result, seen, _t = await self.run_with([{"agent_name": "scout", "error": "boom"}])
        self.assertEqual((result["error"], result["structured"], result["schema_attempts"]), ("boom", None, 1))
        self.assertEqual(len(seen), 1)

    async def test_refusals(self):
        t = self.tool()
        out = (await t.run({"agent_name": "scout", "task": "x", "output_schema": SCHEMA, "background": True})).result
        self.assertIn("needs background=false", out["error"])
        out = (await t.run({"agent_name": "scout", "task": "x", "output_schema": {"type": "nonsense"}})).result
        self.assertIn("not a valid JSON Schema", out["error"])

    def test_the_argument_exists_and_is_described(self):
        from tools.default.delegate_tool import DelegateArgs
        self.assertEqual(DelegateArgs(agent_name="a", task="t", output_schema=SCHEMA).output_schema, SCHEMA)
        self.assertIn("structured", DelegateArgs.model_fields["output_schema"].description)


class TestHandoffByFiles(unittest.TestCase):

    def test_every_writing_run_is_told(self):
        from core.scratch import prompt_line
        line = prompt_line(".eva/scratch/chats/ab12cd34")
        self.assertIn("To hand work over", line)
        self.assertIn("give its path and format", line)

    def test_the_data_producing_agents_and_the_orchestrators_say_so(self):
        for agent in ("deep-research", "data-analyst"):
            self.assertIn("## Handing over results", (BACKEND / "defaults" / "agents" / f"{agent}.yaml").read_text(encoding="utf-8"))
        for skill in ("pr-review-orchestrator", "debug-orchestrator"):
            text = (BACKEND / "defaults" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("scratch folder and give the path", text, skill)
        from core.defaults.pack import load
        self.assertEqual(load().problems, [])                                     # the pack still loads whole


if __name__ == "__main__":
    unittest.main()


class TestPlanRunsHaveNoBlackboardTools(unittest.TestCase):
    """Found live 2026-12-09: a plan run (no blackboard) called read_agent_messages and send_agent_message, wasting calls."""

    def test_the_four_are_left_out_of_a_plan_run_and_kept_for_an_agent_run(self):
        import importlib, pkgutil
        import tools.default as td
        for m in pkgutil.iter_modules(td.__path__):
            importlib.import_module("tools.default." + m.name)
        from core.tools.user_registry import UserToolRegistry
        four = {"blackboard_read", "blackboard_write", "send_agent_message", "read_agent_messages"}

        def names(mode):
            return set(UserToolRegistry(default_tools=True, enabled_tools=[], execution_mode=mode, progressive=False,
                                        allowed_categories=None).tools)
        self.assertFalse(four & names("plan_execute"))
        self.assertIn("delegate_to_agent", names("plan_execute"))
        self.assertEqual(four & names("agent"), four)
