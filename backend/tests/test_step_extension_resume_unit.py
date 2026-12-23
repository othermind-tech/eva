# tests/test_step_extension_resume_unit.py
"""
A granted step extension must carry on with the call that hit the cap (2026-12-15).

Found in the installed app, conversation "Greeting": a plan step used its 15 tool calls, the user was asked to allow more and said yes,
and both times the next request failed with DeepSeek HTTP 400 ("insufficient tool messages following tool_calls message"). The cap
is checked per tool call, so it can land in the middle of a round the model made in parallel. The old code
  1. made a forced-answer call first (about 110,000 tokens in) and showed its text as if it were final, then asked,
  2. on "continue" skipped the call that hit the cap and went on reading the same stream, and
  3. kept "do not call any more tools" in the history.
The provider's own copy of the model's message (the replay record, sent back verbatim by DeepSeek, Moonshot and Anthropic) still named
the skipped call, so the next request had an assistant message with two tool calls and one tool reply. The approval bought nothing and
the step ended on the old summary.

Now: the user is asked first; on "continue" the cap-hitting call is run like any other (the round stays whole, nothing is said before
the answer is known); on "no" (or when no extension is left, or for a daemon) the forced answer is made as before. And the replay layer
refuses to send a wire message that names a tool call no tool reply follows.

Run with:
    pytest tests/test_step_extension_resume_unit.py -v
"""

from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.types import AssistantRecordChunk, TextChunk, ToolCallChunk, UsageChunk
from providers.replay import POLICIES, REPLAY_KEY, policy_for, prepare_outgoing

from tests.test_record_hooks_unit import _dispatcher, _scripted_handler

NOTE = "You have reached the maximum number of tool calls"


def _wire(*ids):
    return {"role": "assistant", "content": None, "reasoning_content": "thinking",
            "tool_calls": [{"id": i, "type": "function", "function": {"name": "read_file", "arguments": "{}"}} for i in ids]}


def _round_of_two():
    """One model round with two parallel calls: with max_steps=1 the second one is the call that hits the cap."""
    return [
        ToolCallChunk(tool_name="read_file", arguments={"path": "a.txt"}, call_id="c1"),
        ToolCallChunk(tool_name="read_file", arguments={"path": "b.txt"}, call_id="c2"),
        UsageChunk(prompt_tokens=10, completion_tokens=5, total_tokens=15, provider="deepseek", model="m"),
        AssistantRecordChunk(provider="deepseek", model="m", wire=_wire("c1", "c2")),
    ]


FINAL = [TextChunk(content="Report done."), UsageChunk(prompt_tokens=20, completion_tokens=3, total_tokens=23, provider="deepseek", model="m")]
FORCED = [TextChunk(content="Best effort."), UsageChunk(prompt_tokens=20, completion_tokens=3, total_tokens=23, provider="deepseek", model="m")]


def _unanswered(messages):
    """Tool call ids of assistant messages that no tool message answers (what a strict provider rejects)."""
    answered = {m.get("tool_call_id") for m in messages if m.get("role") == "tool"}
    return [tc["id"] for m in messages if m.get("role") == "assistant" for tc in (m.get("tool_calls") or []) if tc["id"] not in answered]


class Harness(unittest.IsolatedAsyncioTestCase):
    async def run_engine(self, script, *, gate=True, max_extensions=2, mode="conversational", cancel_in_gate=False, max_steps=1):
        from core.agent_engine import AgentEngine
        from core.execution.models import ExecutionStatus

        seen: list = []
        self.dispatcher = _dispatcher()
        with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script, seen)):
            agent = AgentEngine(provider="deepseek", api_key="k", model="m", dispatcher=self.dispatcher, max_steps=max_steps)
        self.execution = SimpleNamespace(execution_id="e1", conversation_id="c1", user_id="u1", status=ExecutionStatus.RUNNING,
                                         cancel_token=SimpleNamespace(cancelled=False), execution_mode=mode)
        agent.execution = self.execution
        self.gate_calls: list = []

        async def fake_gate(execution, **kw):
            self.gate_calls.append(kw)
            execution.status = ExecutionStatus.AWAITING_STEP_EXTENSION
            if cancel_in_gate:
                execution.cancel_token.cancelled = True
            return gate

        with patch("core.agent_engine.get_user_session", return_value={"max_step_extensions": max_extensions}), \
             patch("core.execution.step_extension.gate_step_extension", new=fake_gate):
            out = [c async for c in agent.call(messages=[{"role": "user", "content": "go"}], stream=True)]
        self.seen, self.agent, self.out = seen, agent, out
        return out

    def text(self):
        return "".join(c.content for c in self.out if isinstance(c, TextChunk))


class TestGrantedExtension(Harness):
    async def test_both_calls_of_the_capped_round_are_run_and_answered(self):
        await self.run_engine([_round_of_two(), FINAL])
        self.assertEqual(self.dispatcher.execute_tool.await_count, 2)            # the call that hit the cap is not skipped
        self.assertEqual(_unanswered(self.seen[1]), [])                          # nothing left without a tool reply
        round_msg = [m for m in self.seen[1] if m.get("role") == "assistant" and m.get("tool_calls")][0]
        self.assertEqual([tc["id"] for tc in round_msg["tool_calls"]], ["c1", "c2"])

    async def test_the_request_after_it_is_valid_for_a_provider_that_replays_the_wire_message(self):
        await self.run_engine([_round_of_two(), FINAL])
        outgoing = prepare_outgoing(self.seen[1], policy_for("deepseek"))
        self.assertEqual(_unanswered(outgoing), [])

    async def test_the_user_is_asked_before_any_forced_answer_is_made(self):
        await self.run_engine([_round_of_two(), FINAL])
        self.assertEqual(len(self.seen), 2)                                      # the round and the next step: no third, forced call
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual((self.gate_calls[0]["steps_used"], self.gate_calls[0]["max_steps"], self.gate_calls[0]["extensions_used"]), (1, 1, 0))
        self.assertNotIn("Best effort.", self.text())

    async def test_no_do_not_call_tools_note_is_left_in_the_history(self):
        await self.run_engine([_round_of_two(), FINAL])
        self.assertFalse(any(NOTE in str(m.get("content")) for m in self.seen[1]))

    async def test_the_budget_is_restarted_and_the_extension_counted(self):
        await self.run_engine([_round_of_two(), FINAL])
        self.assertEqual(self.agent._step_extensions_used, 1)
        self.assertIn("Report done.", self.text())

    async def test_the_budget_starts_again_after_the_extension_so_the_next_round_is_not_asked_about(self):
        # a limit of 2: round 1 asks for three calls (the third hits the cap), round 2 for one. With the budget restarted the
        # round-2 call is the second of the new budget and runs without a question; without it the question would come again.
        r1 = [ToolCallChunk(tool_name="read_file", arguments={"path": f"{n}.txt"}, call_id=n) for n in ("c1", "c2", "c3")] + \
             [AssistantRecordChunk(provider="deepseek", model="m", wire=_wire("c1", "c2", "c3"))]
        r2 = [ToolCallChunk(tool_name="read_file", arguments={"path": "d.txt"}, call_id="c4"),
              AssistantRecordChunk(provider="deepseek", model="m", wire=_wire("c4"))]
        await self.run_engine([r1, r2, FINAL], max_steps=2)
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(self.dispatcher.execute_tool.await_count, 4)
        self.assertEqual(_unanswered(prepare_outgoing(self.seen[-1], policy_for("deepseek"))), [])

    async def test_every_round_that_hits_the_cap_gets_asked_until_the_extensions_are_used(self):
        # a second capped round: the first extension is used, so the second asks with extensions_used=1
        r2 = [ToolCallChunk(tool_name="read_file", arguments={"path": "c.txt"}, call_id="c3"),
              AssistantRecordChunk(provider="deepseek", model="m", wire=_wire("c3"))]
        await self.run_engine([_round_of_two(), r2, FINAL], max_extensions=2)
        self.assertEqual([g["extensions_used"] for g in self.gate_calls], [0, 1])
        self.assertEqual(self.dispatcher.execute_tool.await_count, 3)
        self.assertEqual(self.agent._step_extensions_used, 2)
        self.assertEqual(_unanswered(prepare_outgoing(self.seen[-1], policy_for("deepseek"))), [])

    async def test_once_every_extension_is_used_the_next_cap_ends_the_step_with_a_forced_answer(self):
        r2 = [ToolCallChunk(tool_name="read_file", arguments={"path": "c.txt"}, call_id="c3"),
              AssistantRecordChunk(provider="deepseek", model="m", wire=_wire("c3"))]
        await self.run_engine([_round_of_two(), r2, FORCED], max_extensions=1)
        self.assertEqual(len(self.gate_calls), 1)                                # asked once; the second cap is not asked
        self.assertIn("Best effort.", self.text())
        self.assertEqual(self.dispatcher.execute_tool.await_count, 2)            # the capped round's call is not run


class TestNotGranted(Harness):
    async def test_declined_the_forced_answer_is_made_after_the_decision_as_before(self):
        await self.run_engine([_round_of_two(), FORCED], gate=False)
        self.assertEqual(len(self.gate_calls), 1)
        self.assertEqual(len(self.seen), 2)                                      # the round, then the forced answer
        self.assertTrue(any(NOTE in str(m.get("content")) for m in self.seen[1]))
        self.assertIn("Best effort.", self.text())
        self.assertEqual(self.dispatcher.execute_tool.await_count, 0)            # as before: the round that hit the cap is dropped whole
        self.assertEqual(self.agent._step_extensions_used, 0)

    async def test_with_no_extension_left_the_user_is_not_asked(self):
        await self.run_engine([_round_of_two(), FORCED], max_extensions=0)
        self.assertEqual(self.gate_calls, [])
        self.assertIn("Best effort.", self.text())

    async def test_a_daemon_run_is_not_asked(self):
        await self.run_engine([_round_of_two(), FORCED], mode="daemon")
        self.assertEqual(self.gate_calls, [])
        self.assertIn("Best effort.", self.text())

    async def test_declined_with_no_usable_forced_answer_ends_with_the_step_limit_error(self):
        from core.types import ErrorChunk
        await self.run_engine([_round_of_two(), []], gate=False)
        errors = [c for c in self.out if isinstance(c, ErrorChunk)]
        self.assertEqual([e.error_type for e in errors], ["tool-step_limit"])

    async def test_a_stop_while_asked_says_nothing_more(self):
        await self.run_engine([_round_of_two(), FORCED], cancel_in_gate=True)
        self.assertEqual(len(self.seen), 1)                                      # no forced answer after a stop
        self.assertNotIn("Best effort.", self.text())


class TestReplayNeverNamesAnUnansweredCall(unittest.TestCase):
    """The safety net in providers/replay.py: whatever drops a call, the wire message sent back is consistent."""

    def msg(self, ids_run, wire):
        return {"role": "assistant", "content": None,
                "tool_calls": [{"id": i, "type": "function", "function": {"name": "read_file", "arguments": "{}"}} for i in ids_run],
                REPLAY_KEY: {"provider": "deepseek", "model": "m", "wire": wire}}

    def test_a_wire_call_that_was_never_run_is_left_out_and_the_rest_is_kept(self):
        out = prepare_outgoing([self.msg(["c1"], _wire("c1", "c2"))], policy_for("deepseek"))[0]
        self.assertEqual([tc["id"] for tc in out["tool_calls"]], ["c1"])
        self.assertEqual(out["reasoning_content"], "thinking")                   # the exact message is otherwise kept

    def test_it_works_whichever_call_was_dropped(self):
        out = prepare_outgoing([self.msg(["c2"], _wire("c1", "c2"))], policy_for("deepseek"))[0]
        self.assertEqual([tc["id"] for tc in out["tool_calls"]], ["c2"])

    def test_a_wire_that_matches_is_sent_as_it_is(self):
        wire = _wire("c1", "c2")
        out = prepare_outgoing([self.msg(["c1", "c2"], wire)], policy_for("deepseek"))[0]
        self.assertEqual(out, wire)

    def test_the_stored_wire_message_is_not_changed(self):
        wire = _wire("c1", "c2")
        before = copy.deepcopy(wire)
        prepare_outgoing([self.msg(["c1"], wire)], policy_for("deepseek"))
        self.assertEqual(wire, before)

    def test_moonshot_is_covered_too(self):
        m = self.msg(["c1"], _wire("c1", "c2"))
        m[REPLAY_KEY]["provider"] = "moonshot"
        out = prepare_outgoing([m], policy_for("moonshot"))[0]
        self.assertEqual([tc["id"] for tc in out["tool_calls"]], ["c1"])

    def test_an_anthropic_wire_loses_the_unanswered_tool_use_block(self):
        wire = {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "t", "signature": "s"},
            {"type": "tool_use", "id": "c1", "name": "read_file", "input": {}},
            {"type": "tool_use", "id": "c2", "name": "read_file", "input": {}},
        ]}
        m = self.msg(["c1"], wire)
        m[REPLAY_KEY]["provider"] = "anthropic"
        out = prepare_outgoing([m], policy_for("anthropic"))[0]
        self.assertEqual([b.get("id") for b in out["content"] if b["type"] == "tool_use"], ["c1"])
        self.assertTrue(any(b["type"] == "thinking" for b in out["content"]))     # the signed thinking block stays

    def test_it_never_leaves_a_message_with_an_empty_call_list(self):
        out = prepare_outgoing([self.msg(["zzz"], _wire("c1", "c2"))], policy_for("deepseek"))[0]
        self.assertTrue(out["tool_calls"])                                        # nothing matched: left alone, not emptied

    def test_a_provider_that_does_not_replay_the_wire_is_unaffected(self):
        m = self.msg(["c1"], _wire("c1", "c2"))
        m[REPLAY_KEY]["provider"] = "groq"
        out = prepare_outgoing([m], policy_for("groq"))[0]
        self.assertEqual([tc["id"] for tc in out["tool_calls"]], ["c1"])
        self.assertNotIn(REPLAY_KEY, out)

    def test_the_policies_that_replay_the_wire_are_the_ones_covered(self):
        self.assertEqual(sorted(k for k, p in POLICIES.items() if p.use_wire), ["anthropic", "deepseek", "moonshot"])


if __name__ == "__main__":
    unittest.main()
