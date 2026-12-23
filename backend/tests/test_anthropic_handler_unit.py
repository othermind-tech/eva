# tests/test_anthropic_handler_unit.py
"""
TR-02: the Anthropic handler on the replay record.

The tool loop on Anthropic needs the model's thinking block, signature included, back unchanged on the assistant turn:
the handler used to drop the signature. A scripted fake of the SDK's streaming client stands in for the network, so
every test is deterministic and free. IMPORTANT: the fake follows Anthropic's DOCUMENTED behaviour; the Anthropic
account used in development had no credit on 2026-11-14, so none of this is confirmed against the live API yet.
tests/test_anthropic_handler_live.py is the live check to run once an account has credit.

Covered:
  * which models take adaptive thinking and which the budget style, checked against what the Models API reported for
    every model the development key offers (2026-11-14), including the three that were missing from the old list;
  * the request shape: adaptive = {"type": "adaptive"} plus output_config.effort, no beta header; budget style =
    enabled + budget_tokens with the interleaved-thinking beta; nothing when reasoning is off;
  * parsing a streamed and a plain response into the exact assistant content blocks (thinking text and signature split
    over several events, redacted_thinking, text, tool_use) and returning them as the replay record;
  * when no record is made (no thinking, an unsigned block, a block type the handler cannot rebuild);
  * the record is sent back verbatim by the same model, and never by another one;
  * on the budget-style models, thinking is switched off for the one request whose last tool turn has no thinking block
    (history from another provider), and left alone otherwise;
  * the round trip through the real agent loop.

Run with:
    pytest tests/test_anthropic_handler_unit.py -v
"""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from core.types import (
    AssistantRecordChunk,
    ReasoningChunk,
    TextChunk,
    ToolCallChunk,
    ToolExecutionResult,
    ToolExecutionStatus,
    UsageChunk,
)
from providers.handlers.anthropic_handler import AnthropicHandler

ADAPTIVE_MODEL = "claude-haiku-5-5"
BUDGET_MODEL = "claude-haiku-4-5-20251001"
TOOL = {"name": "read_notes", "description": "d", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}


# --------------------------------------------------------------------------------------------------------
# a scripted fake of the SDK's streaming client
# --------------------------------------------------------------------------------------------------------

def start(i, block):
    return NS(type="content_block_start", index=i, content_block=block)


def delta(i, **kw):
    return NS(type="content_block_delta", index=i, delta=NS(**kw))


def stop(i):
    return NS(type="content_block_stop", index=i)


def thinking_events(i, parts, signatures):
    ev = [start(i, NS(type="thinking", thinking="", signature=""))]
    ev += [delta(i, type="thinking_delta", thinking=p) for p in parts]
    ev += [delta(i, type="signature_delta", signature=s) for s in signatures]
    return ev + [stop(i)]


def text_events(i, parts):
    return [start(i, NS(type="text", text=""))] + [delta(i, type="text_delta", text=p) for p in parts] + [stop(i)]


def tool_events(i, call_id, name, json_parts):
    return ([start(i, NS(type="tool_use", id=call_id, name=name, input={}))]
            + [delta(i, type="input_json_delta", partial_json=p) for p in json_parts] + [stop(i)])


def framing(inner, stop_reason="tool_use"):
    head = [NS(type="message_start", message=NS(usage=NS(input_tokens=11, cache_read_input_tokens=0, cache_creation_input_tokens=0)))]
    tail = [NS(type="message_delta", delta=NS(stop_reason=stop_reason), usage=NS(output_tokens=7)), NS(type="message_stop")]
    return head + inner + tail


def tool_round(sig=("EqQB",), text=True):
    inner = thinking_events(0, ["I should ", "read the file."], list(sig))
    if text:
        inner += text_events(1, ["I'll read it."])
    inner += tool_events(2 if text else 1, "toolu_01", "read_notes", ['{"path":', ' "notes.txt"}'])
    return framing(inner)


WIRE_TOOL_ROUND = {"role": "assistant", "content": [
    {"type": "thinking", "thinking": "I should read the file.", "signature": "EqQB"},
    {"type": "text", "text": "I'll read it."},
    {"type": "tool_use", "id": "toolu_01", "name": "read_notes", "input": {"path": "notes.txt"}}]}


class _Stream:
    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for e in self._events:
                yield e
        return gen()


class FakeClient:
    """messages.stream / messages.create and the same under .beta, recording every request."""

    def __init__(self, *scripts):
        self.scripts, self.calls = list(scripts), []
        self.messages = NS(stream=self._make("stream", False), create=self._make("create", False))
        self.beta = NS(messages=NS(stream=self._make("stream", True), create=self._make("create", True)))

    def _make(self, kind, beta):
        def call(**kw):
            betas = kw.pop("betas", None)
            self.calls.append({"beta": beta, "betas": betas, "kind": kind, "req": copy.deepcopy(kw)})
            script = self.scripts[min(len(self.calls) - 1, len(self.scripts) - 1)]
            if kind == "stream":
                return _Stream(script)

            async def done():
                return script
            return done()
        return call


def make_handler(client, model=ADAPTIVE_MODEL, **cfg):
    handler = AnthropicHandler({"api_key": "k", "model": model, "provider_tools": [TOOL], "tool_classes": {}, **cfg})
    patcher = patch.object(handler, "_get_client", return_value=client)
    patcher.start()
    return handler, patcher


async def run(handler, messages=None, *, stream=True, reasoning=None):
    messages = messages or [{"role": "user", "content": "read notes.txt"}]
    return [c async for c in handler.create_message("sys", messages, stream=stream, reasoning=reasoning)]


def of(chunks, cls):
    return [c for c in chunks if isinstance(c, cls)]


class HandlerCase(unittest.IsolatedAsyncioTestCase):
    async def go(self, script, *, model=ADAPTIVE_MODEL, messages=None, reasoning="high", stream=True):
        client = FakeClient(script)
        handler, patcher = make_handler(client, model)
        self.addCleanup(patcher.stop)
        chunks = await run(handler, messages, stream=stream, reasoning=reasoning)
        return chunks, client


# --------------------------------------------------------------------------------------------------------
# 1. which models take which thinking style
# --------------------------------------------------------------------------------------------------------

class TestModelClassification(unittest.TestCase):
    # What GET /v1/models reported for the development key on 2026-11-14 (capabilities.thinking.types).
    ADAPTIVE_ONLY = ["claude-fable-5-2", "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1",
                     "claude-opus-5", "claude-sonnet-5", "claude-fable-5", "claude-opus-4-8", "claude-opus-4-7"]
    BOTH = ["claude-sonnet-4-6", "claude-opus-4-6"]                                   # adaptive is the recommended one
    BUDGET_ONLY = ["claude-opus-4-5-20251101", "claude-haiku-4-5-20251001", "claude-sonnet-4-5-20250929",
                   "claude-opus-4-1-20250805", "claude-sonnet-4-20250514", "claude-3-7-sonnet-20250219", "claude-3-5-haiku-20241022"]

    def test_the_models_that_accept_only_adaptive_thinking(self):
        from core.providers.reasoning_support import _is_adaptive_thinking_model, anthropic_thinking_param
        for m in self.ADAPTIVE_ONLY + self.BOTH:
            self.assertTrue(_is_adaptive_thinking_model(m), m)
            self.assertEqual(anthropic_thinking_param("high", m), {"type": "adaptive"}, m)

    def test_the_older_models_keep_the_budget_style(self):
        from core.providers.reasoning_support import _is_adaptive_thinking_model, anthropic_thinking_param
        for m in self.BUDGET_ONLY:
            self.assertFalse(_is_adaptive_thinking_model(m), m)
            self.assertEqual(anthropic_thinking_param("high", m)["type"], "enabled", m)

    def test_the_three_models_the_old_list_missed(self):
        from core.providers.reasoning_support import anthropic_thinking_param
        for m in ("claude-haiku-5-5", "claude-opus-5", "claude-opus-5-5"):
            self.assertNotIn("budget_tokens", anthropic_thinking_param("high", m), m)

    def test_a_model_released_after_this_was_written_is_adaptive(self):
        from core.providers.reasoning_support import _is_adaptive_thinking_model
        for m in ("claude-opus-6", "claude-sonnet-6-1", "claude-haiku-6", "claude-fable-6"):
            self.assertTrue(_is_adaptive_thinking_model(m), m)

    def test_model_names_written_with_dots_or_underscores_classify_the_same(self):
        from core.providers.reasoning_support import _is_adaptive_thinking_model
        for m in ("claude-opus-4.5", "claude_sonnet_4_5", "claude-haiku-4.5-20251001", "Claude-Opus-4-5"):
            self.assertFalse(_is_adaptive_thinking_model(m), m)
        for m in ("claude-haiku-5.5", "claude_opus_5_5", "Claude-Sonnet-4.6"):
            self.assertTrue(_is_adaptive_thinking_model(m), m)

    def test_thinking_cannot_be_turned_off_on_these(self):
        from core.providers.reasoning_support import anthropic_reasoning_support
        for m in ("claude-fable-5-2", "claude-mythos-5-1", "claude-opus-5-5", "claude-sonnet-5-5"):
            self.assertFalse(anthropic_reasoning_support(m).can_disable, m)
        for m in ("claude-haiku-5-5", "claude-opus-5", "claude-sonnet-5", "claude-opus-4-8", "claude-haiku-4-5-20251001"):
            self.assertTrue(anthropic_reasoning_support(m).can_disable, m)


# --------------------------------------------------------------------------------------------------------
# 2. the request
# --------------------------------------------------------------------------------------------------------

class TestRequestShape(HandlerCase):
    async def test_adaptive_model_sends_adaptive_plus_output_config_and_no_beta(self):
        _, client = await self.go(tool_round(), reasoning="high")
        call = client.calls[0]
        self.assertFalse(call["beta"])
        self.assertEqual(call["req"]["thinking"], {"type": "adaptive"})
        self.assertEqual(call["req"]["output_config"], {"effort": "high"})
        self.assertNotIn("effort", call["req"]["thinking"])

    async def test_effort_is_snapped_to_what_adaptive_models_offer(self):
        for level, want in (("minimal", "low"), ("low", "low"), ("medium", "medium"), ("xhigh", "high")):
            _, client = await self.go(tool_round(), reasoning=level)
            self.assertEqual(client.calls[0]["req"]["output_config"], {"effort": want}, level)

    async def test_budget_model_sends_enabled_with_a_budget_and_the_interleaved_beta(self):
        _, client = await self.go(tool_round(), model=BUDGET_MODEL, reasoning="high")
        call = client.calls[0]
        self.assertTrue(call["beta"])
        self.assertEqual(call["betas"], ["interleaved-thinking-2025-05-14"])
        self.assertEqual(call["req"]["thinking"], {"type": "enabled", "budget_tokens": 4096})
        self.assertNotIn("output_config", call["req"])

    async def test_reasoning_off_sends_no_thinking_no_effort_no_beta(self):
        for model in (ADAPTIVE_MODEL, BUDGET_MODEL):
            for level in (None, "off"):
                _, client = await self.go(framing(text_events(0, ["hi"]), "end_turn"), model=model, reasoning=level)
                call = client.calls[0]
                self.assertFalse(call["beta"], (model, level))
                self.assertNotIn("thinking", call["req"])
                self.assertNotIn("output_config", call["req"])

    async def test_system_prompt_and_tools_are_unchanged(self):
        _, client = await self.go(tool_round())
        req = client.calls[0]["req"]
        self.assertEqual(req["system"][0]["text"], "sys")
        self.assertEqual(req["tools"], [TOOL])


# --------------------------------------------------------------------------------------------------------
# 3. what the handler returns
# --------------------------------------------------------------------------------------------------------

class TestRecord(HandlerCase):
    async def test_a_streamed_tool_round_returns_the_exact_blocks_last(self):
        chunks, _ = await self.go(tool_round(sig=("EqQB", "CkYI")))
        self.assertIsInstance(chunks[-1], AssistantRecordChunk)
        self.assertEqual(len(of(chunks, AssistantRecordChunk)), 1)
        rec = chunks[-1]
        self.assertEqual((rec.provider, rec.model), ("anthropic", ADAPTIVE_MODEL))
        blocks = rec.wire["content"]
        self.assertEqual(rec.wire["role"], "assistant")
        self.assertEqual(blocks[0], {"type": "thinking", "thinking": "I should read the file.", "signature": "EqQBCkYI"})
        self.assertEqual(blocks[1], {"type": "text", "text": "I'll read it."})
        self.assertEqual(blocks[2], {"type": "tool_use", "id": "toolu_01", "name": "read_notes", "input": {"path": "notes.txt"}})

    async def test_the_ordinary_chunks_are_unchanged(self):
        chunks, _ = await self.go(tool_round())
        self.assertEqual("".join(c.content for c in of(chunks, ReasoningChunk)), "I should read the file.")
        self.assertEqual("".join(c.content for c in of(chunks, TextChunk)), "I'll read it.")
        calls = of(chunks, ToolCallChunk)
        self.assertEqual([(c.call_id, c.tool_name, c.arguments) for c in calls], [("toolu_01", "read_notes", {"path": "notes.txt"})])
        self.assertEqual(len(of(chunks, UsageChunk)), 1)

    async def test_a_signature_split_over_events_is_joined(self):
        chunks, _ = await self.go(tool_round(sig=("A", "B", "C")))
        self.assertEqual(chunks[-1].wire["content"][0]["signature"], "ABC")

    async def test_redacted_thinking_is_kept(self):
        events = framing([start(0, NS(type="redacted_thinking", data="ENCRYPTED")), stop(0)]
                         + tool_events(1, "toolu_01", "read_notes", ['{"path": "a"}']))
        chunks, _ = await self.go(events)
        self.assertEqual(chunks[-1].wire["content"][0], {"type": "redacted_thinking", "data": "ENCRYPTED"})

    async def test_a_response_without_thinking_makes_no_record(self):
        chunks, _ = await self.go(framing(text_events(0, ["plain"]) + tool_events(1, "t", "read_notes", ["{}"])))
        self.assertEqual(of(chunks, AssistantRecordChunk), [])

    async def test_an_unsigned_thinking_block_makes_no_record(self):
        chunks, _ = await self.go(tool_round(sig=()))
        self.assertEqual(of(chunks, AssistantRecordChunk), [])

    async def test_a_block_type_the_handler_cannot_rebuild_makes_no_record(self):
        events = framing(thinking_events(0, ["t"], ["sig"]) + [start(1, NS(type="server_tool_use", id="s", name="web_search")), stop(1)])
        chunks, _ = await self.go(events)
        self.assertEqual(of(chunks, AssistantRecordChunk), [])

    async def test_an_empty_text_block_is_left_out_of_the_record(self):
        events = framing(thinking_events(0, ["t"], ["sig"]) + [start(1, NS(type="text", text="")), stop(1)]
                         + tool_events(2, "toolu_01", "read_notes", ["{}"]))
        chunks, _ = await self.go(events)
        self.assertEqual([b["type"] for b in chunks[-1].wire["content"]], ["thinking", "tool_use"])

    async def test_bad_tool_json_becomes_an_empty_input_not_a_crash(self):
        events = framing(thinking_events(0, ["t"], ["sig"]) + tool_events(1, "toolu_01", "read_notes", ['{"path": ']))
        chunks, _ = await self.go(events)
        self.assertEqual(chunks[-1].wire["content"][1]["input"], {})

    async def test_a_plain_response_returns_the_same_record(self):
        response = NS(
            content=[NS(type="thinking", thinking="why", signature="SIG"), NS(type="text", text="ok"),
                     NS(type="tool_use", id="toolu_09", name="read_notes", input={"path": "x"})],
            usage=NS(input_tokens=1, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0), stop_reason="tool_use")
        chunks, _ = await self.go(response, stream=False)
        self.assertEqual(chunks[-1].wire["content"], [
            {"type": "thinking", "thinking": "why", "signature": "SIG"}, {"type": "text", "text": "ok"},
            {"type": "tool_use", "id": "toolu_09", "name": "read_notes", "input": {"path": "x"}}])
        self.assertEqual(of(chunks, ReasoningChunk)[0].content, "why")


# --------------------------------------------------------------------------------------------------------
# 4. what the handler sends back
# --------------------------------------------------------------------------------------------------------

def history_with(wire, model=ADAPTIVE_MODEL, provider="anthropic"):
    return [
        {"role": "user", "content": "read notes.txt"},
        {"role": "assistant", "content": "I'll read it.", "reasoning": "I should read the file.",
         "tool_calls": [{"id": "toolu_01", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}}],
         "_replay": {"provider": provider, "model": model, "wire": wire}},
        {"role": "tool", "tool_call_id": "toolu_01", "content": "The codename is OTTER-42."},
    ]


class TestReplay(HandlerCase):
    async def test_the_same_models_record_is_sent_back_verbatim(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), messages=history_with(copy.deepcopy(WIRE_TOOL_ROUND)))
        sent = client.calls[0]["req"]["messages"]
        self.assertEqual(sent[1], WIRE_TOOL_ROUND)
        self.assertEqual(sent[2], {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01", "content": "The codename is OTTER-42."}]})

    async def test_another_models_record_is_never_sent(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"),
                                  messages=history_with(copy.deepcopy(WIRE_TOOL_ROUND), model="claude-opus-4-8"))
        dump = json.dumps(client.calls[0]["req"]["messages"])
        self.assertNotIn("EqQB", dump)
        self.assertNotIn("thinking", [b.get("type") for b in client.calls[0]["req"]["messages"][1]["content"]])
        self.assertIn("toolu_01", dump)                          # the tool call itself still goes through

    async def test_history_from_another_provider_converts_as_before(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), messages=history_with(None, model="gpt-x", provider="openai"))
        assistant = client.calls[0]["req"]["messages"][1]["content"]
        self.assertEqual([b["type"] for b in assistant], ["text", "tool_use"])
        self.assertEqual(assistant[1]["input"], {"path": "notes.txt"})

    async def test_the_reasoning_text_is_never_sent_as_text(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), messages=history_with(None, model="gpt-x", provider="openai"))
        self.assertNotIn("I should read the file.", json.dumps(client.calls[0]["req"]["messages"]))

    async def test_the_callers_history_is_not_modified(self):
        history = history_with(copy.deepcopy(WIRE_TOOL_ROUND), model="claude-opus-4-8")
        before = copy.deepcopy(history)
        await self.go(framing(text_events(0, ["done"]), "end_turn"), messages=history)
        self.assertEqual(history, before)


class TestThinkingOffForOneTurn(HandlerCase):
    """Budget-style models reject a request that enables thinking over a tool turn that carries no thinking block."""

    async def test_budget_model_with_history_from_another_provider_runs_that_turn_without_thinking(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), model=BUDGET_MODEL,
                                  messages=history_with(None, model="gpt-x", provider="openai"), reasoning="high")
        call = client.calls[0]
        self.assertNotIn("thinking", call["req"])
        self.assertFalse(call["beta"])

    async def test_budget_model_with_its_own_record_keeps_thinking_on(self):
        wire = copy.deepcopy(WIRE_TOOL_ROUND)
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), model=BUDGET_MODEL,
                                  messages=history_with(wire, model=BUDGET_MODEL), reasoning="high")
        self.assertEqual(client.calls[0]["req"]["thinking"]["type"], "enabled")
        self.assertEqual(client.calls[0]["req"]["messages"][1], wire)

    async def test_a_tool_turn_with_only_redacted_thinking_counts_as_having_thinking(self):
        wire = {"role": "assistant", "content": [{"type": "redacted_thinking", "data": "ENCRYPTED"},
                                                  {"type": "tool_use", "id": "toolu_01", "name": "read_notes", "input": {"path": "notes.txt"}}]}
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), model=BUDGET_MODEL,
                                  messages=history_with(wire, model=BUDGET_MODEL), reasoning="high")
        self.assertEqual(client.calls[0]["req"]["thinking"]["type"], "enabled")

    async def test_budget_model_on_a_fresh_question_keeps_thinking_on(self):
        _, client = await self.go(tool_round(), model=BUDGET_MODEL, reasoning="high")
        self.assertEqual(client.calls[0]["req"]["thinking"]["type"], "enabled")

    async def test_budget_model_after_a_finished_tool_loop_keeps_thinking_on(self):
        history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a plain earlier answer"}, {"role": "user", "content": "q2"}]
        _, client = await self.go(tool_round(), model=BUDGET_MODEL, messages=history, reasoning="high")
        self.assertEqual(client.calls[0]["req"]["thinking"]["type"], "enabled")

    async def test_adaptive_models_keep_thinking_on_because_a_turn_without_a_block_is_normal_for_them(self):
        _, client = await self.go(framing(text_events(0, ["done"]), "end_turn"), model=ADAPTIVE_MODEL,
                                  messages=history_with(None, model="gpt-x", provider="openai"), reasoning="high")
        self.assertEqual(client.calls[0]["req"]["thinking"], {"type": "adaptive"})


# --------------------------------------------------------------------------------------------------------
# 5. the round trip through the real agent loop
# --------------------------------------------------------------------------------------------------------

class TestRoundTripThroughTheLoop(unittest.IsolatedAsyncioTestCase):
    async def test_the_second_request_carries_the_signed_blocks(self):
        from core.agent_engine import AgentEngine
        second = framing(text_events(0, ["It is OTTER-42."]), "end_turn")
        client = FakeClient(tool_round(sig=("EqQB",)), second)
        handler, patcher = make_handler(client)
        self.addCleanup(patcher.stop)
        dispatcher = MagicMock()
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
            status=ToolExecutionStatus.SUCCESS, output={"content": "The codename is OTTER-42."}, metadata=None))
        with patch("core.agent_engine.create_provider_handler", return_value=handler):
            agent = AgentEngine(provider="anthropic", api_key="k", model=ADAPTIVE_MODEL, reasoning="high", dispatcher=dispatcher)
        out = [c async for c in agent.call(messages=[{"role": "user", "content": "find the codename"}], stream=True)]

        self.assertEqual(len(client.calls), 2)
        self.assertIn("OTTER-42", "".join(c.content for c in of(out, TextChunk)))
        sent = client.calls[1]["req"]["messages"]
        self.assertEqual(sent[1], WIRE_TOOL_ROUND)
        self.assertEqual(sent[2]["content"][0]["tool_use_id"], "toolu_01")
        dump = json.dumps(client.calls)
        self.assertNotIn("_replay", dump)
        self.assertEqual(client.calls[1]["req"]["thinking"], {"type": "adaptive"})
        self.assertEqual(client.calls[1]["req"]["output_config"], {"effort": "high"})


class TestWiring(unittest.TestCase):
    def test_the_factory_builds_the_handler_with_a_replay_policy(self):
        from providers.replay import policy_for
        p = policy_for("anthropic")
        self.assertEqual((p.use_wire, p.reasoning_field), (True, None))


if __name__ == "__main__":
    unittest.main()
