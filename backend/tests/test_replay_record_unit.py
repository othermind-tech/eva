# tests/test_replay_record_unit.py
"""
TR-01: provider-owned replay of assistant messages.

Before this change the agent loop rebuilt the assistant message of every tool round as
``{"role": "assistant", "content": None, "tool_calls": [...]}``: whatever the model said before calling
its tools and everything it reasoned was missing from the history it saw on the next step. Several
providers need that reasoning back (DeepSeek returns HTTP 400 for a request with tools whose assistant
message lacks ``reasoning_content``; Kimi K3 wants the complete assistant message; Anthropic's
manual-thinking models want the signed thinking block).

Four layers are tested, with no network and no real model:

  1. providers.replay        the policy table and prepare_outgoing() -- pure functions
  2. the agent loop          what an assistant tool-round message now carries (a fake handler drives the REAL
                             AgentEngine; the history the handler receives is inspected)
  3. the handler boundary    the request every real handler would send (the SDK call is mocked and its kwargs
                             captured, the same technique as tests/test_handler_params_unit.py)
  4. the conformance suite   the same properties asserted for ALL six handlers, so a new or changed handler
                             cannot silently leak a private key or lose a tool call

Run with:
    pytest tests/test_replay_record_unit.py -v
"""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.types import (
    AssistantRecordChunk,
    ReasoningChunk,
    TextChunk,
    ToolCallChunk,
    ToolExecutionResult,
    ToolExecutionStatus,
)
from providers.replay import (
    NONE,
    POLICIES,
    REASONING_KEY,
    REPLAY_KEY,
    ReplayPolicy,
    default_record,
    policy_for,
    prepare_outgoing,
)

REASON = "I should read the file before answering."
NARRATION = "Let me look at the file."


def _tool_call(call_id="call_1", name="read_file", args='{"path": "a.txt"}'):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _history(reasoning=REASON, narration=NARRATION, record=None):
    """A user turn, one tool round made by 'some other provider', and its tool result."""
    assistant = {"role": "assistant", "content": narration, "tool_calls": [_tool_call()]}
    if reasoning:
        assistant[REASONING_KEY] = reasoning
    assistant[REPLAY_KEY] = record or {"provider": "some_other", "model": "m", "wire": {"role": "assistant", "x": "y"}}
    return [
        {"role": "user", "content": "find the file"},
        assistant,
        {"role": "tool", "tool_call_id": "call_1", "name": "read_file", "content": '{"ok": true}'},
    ]


# --------------------------------------------------------------------------------------------------------
# 1. providers.replay
# --------------------------------------------------------------------------------------------------------

class TestPolicyTable(unittest.TestCase):
    def test_documented_policies(self):
        for name in ("deepseek", "moonshot"):
            p = policy_for(name)
            self.assertEqual((p.reasoning_field, p.filler), ("reasoning_content", " "), name)
        self.assertEqual(policy_for("ollama").reasoning_field, "thinking")
        groq = policy_for("groq")            # TR-04: probed live; used only for a reasoning model (see test_groq_replay_unit.py)
        self.assertEqual((groq.provider, groq.reasoning_field, groq.filler, groq.use_wire), ("groq", "reasoning", None, False))
        cloud = policy_for("ollama_cloud")   # TR-04: probed on the local server's OpenAI-compatible endpoint
        self.assertEqual((cloud.provider, cloud.reasoning_field, cloud.filler, cloud.use_wire), ("ollama_cloud", "reasoning", None, False))

    def test_providers_without_a_verified_rule_send_no_reasoning(self):
        for name in ("openai", "gemini", "mistral", "xai", "litellm", "", None, "never-heard-of-it"):
            self.assertIs(policy_for(name), NONE, name)

    def test_anthropic_replays_its_signed_blocks_and_sends_no_reasoning_text(self):
        p = policy_for("anthropic")        # TR-02
        self.assertEqual((p.provider, p.use_wire, p.reasoning_field, p.filler), ("anthropic", True, None, None))

    def test_policy_names_match_their_keys(self):
        for key, policy in POLICIES.items():
            self.assertEqual(policy.provider, key)


class TestPrepareOutgoing(unittest.TestCase):
    def test_never_mutates_its_input(self):
        history = _history()
        before = copy.deepcopy(history)
        prepare_outgoing(history, policy_for("deepseek"))
        self.assertEqual(history, before)

    def test_private_keys_are_always_removed(self):
        for policy in (NONE, policy_for("deepseek"), policy_for("ollama")):
            out = prepare_outgoing(_history(), policy)
            for m in out:
                self.assertNotIn(REPLAY_KEY, m)
                self.assertNotIn(REASONING_KEY, m)

    def test_narration_and_tool_calls_survive_every_policy(self):
        for policy in (NONE, policy_for("deepseek"), policy_for("ollama")):
            assistant = prepare_outgoing(_history(), policy)[1]
            self.assertEqual(assistant["content"], NARRATION)
            self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")

    def test_reasoning_goes_under_the_providers_own_field(self):
        deepseek = prepare_outgoing(_history(), policy_for("deepseek"))[1]
        self.assertEqual(deepseek["reasoning_content"], REASON)
        ollama = prepare_outgoing(_history(), policy_for("ollama"))[1]
        self.assertEqual(ollama["thinking"], REASON)
        self.assertNotIn("reasoning_content", ollama)

    def test_none_policy_does_not_send_the_reasoning_text_at_all(self):
        self.assertNotIn(REASON, json.dumps(prepare_outgoing(_history(), NONE)))

    def test_filler_when_a_tool_calling_message_has_no_reasoning(self):
        out = prepare_outgoing(_history(reasoning=""), policy_for("deepseek"))[1]
        self.assertEqual(out["reasoning_content"], " ")

    def test_whitespace_only_reasoning_counts_as_missing(self):
        out = prepare_outgoing(_history(reasoning="   \n"), policy_for("moonshot"))[1]
        self.assertEqual(out["reasoning_content"], " ")

    def test_no_filler_without_a_filler_in_the_policy(self):
        out = prepare_outgoing(_history(reasoning=""), policy_for("ollama"))[1]
        self.assertNotIn("thinking", out)

    def test_filler_only_for_assistant_messages_with_tool_calls(self):
        history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
                   {"role": "tool", "tool_call_id": "c", "content": "x"}]
        out = prepare_outgoing(history, policy_for("deepseek"))
        self.assertEqual(out, history)
        self.assertTrue(all("reasoning_content" not in m for m in out))

    def test_an_explicit_wire_level_value_wins_over_the_portable_text(self):
        history = _history()
        history[1]["reasoning_content"] = "already on the wire"
        out = prepare_outgoing(history, policy_for("deepseek"))[1]
        self.assertEqual(out["reasoning_content"], "already on the wire")

    def test_messages_needing_no_change_are_the_same_objects(self):
        history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "plain"}]
        out = prepare_outgoing(history, policy_for("deepseek"))
        self.assertIs(out[0], history[0])
        self.assertIs(out[1], history[1])
        self.assertIsNot(out, history)

    def test_wire_is_sent_verbatim_only_for_the_same_provider_when_the_policy_allows(self):
        wire = {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "sig"}]}
        policy = ReplayPolicy(provider="anthropic", use_wire=True)
        same = _history(record={"provider": "anthropic", "model": "m", "wire": wire})
        self.assertEqual(prepare_outgoing(same, policy)[1], wire)
        self.assertIsNot(prepare_outgoing(same, policy)[1], wire, "must be a copy")
        other = _history(record={"provider": "openai", "model": "m", "wire": wire})
        self.assertEqual(prepare_outgoing(other, policy)[1]["content"], NARRATION, "another provider's wire is never sent")
        off = ReplayPolicy(provider="anthropic", use_wire=False)
        self.assertEqual(prepare_outgoing(same, off)[1]["content"], NARRATION)

    def test_default_record_shape(self):
        self.assertEqual(default_record("p", "m"), {"provider": "p", "model": "m", "wire": None})
        self.assertEqual(default_record(None, None, {"a": 1}), {"provider": "", "model": "", "wire": {"a": 1}})


# --------------------------------------------------------------------------------------------------------
# 2. the agent loop
# --------------------------------------------------------------------------------------------------------

def _scripted_handler(script, seen):
    """A fake provider handler. `script` is a list; element n is the list of chunks of model call n."""
    handler = MagicMock()
    handler.tool_classes = {}
    state = {"n": 0}

    def create_message(*args, **kwargs):
        msgs = kwargs.get("messages") if "messages" in kwargs else args[1] if len(args) > 1 else args[0]
        seen.append(copy.deepcopy(msgs))
        chunks = script[min(state["n"], len(script) - 1)]
        state["n"] += 1

        async def gen():
            for c in chunks:
                yield c
        return gen()

    handler.create_message = create_message
    return handler


async def _run_loop(script, reasoning="high", record_patch=None):
    from core.agent_engine import AgentEngine
    seen, out = [], []
    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
        status=ToolExecutionStatus.SUCCESS, output={"content": "file body"}, metadata=None))
    with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script, seen)):
        agent = AgentEngine(provider="prov", api_key="k", model="mod", reasoning=reasoning, dispatcher=dispatcher)
    async for chunk in agent.call(messages=[{"role": "user", "content": "read a.txt"}], stream=True):
        out.append(chunk)
    return seen, out


def _assistant_with_tools(messages):
    return [m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")]


class TestLoopKeepsWhatItUsedToDrop(unittest.IsolatedAsyncioTestCase):
    FINAL = [TextChunk(content="done")]

    def _round(self, reasoning=REASON, text=NARRATION, call_id="c1", extra=()):
        chunks = []
        if reasoning:
            chunks.append(ReasoningChunk(content=reasoning[:10]))
            chunks.append(ReasoningChunk(content=reasoning[10:]))
        if text:
            chunks.append(TextChunk(content=text))
        chunks.append(ToolCallChunk(tool_name="read_file", arguments={"path": "a.txt"}, call_id=call_id))
        chunks.extend(extra)
        return chunks

    async def test_second_call_sees_narration_reasoning_and_the_replay_entry(self):
        seen, _ = await _run_loop([self._round(), self.FINAL])
        self.assertEqual(len(seen), 2)
        msg = _assistant_with_tools(seen[1])[0]
        self.assertEqual(msg["content"], NARRATION)
        self.assertEqual(msg[REASONING_KEY], REASON, "reasoning chunks are joined without separators")
        self.assertEqual(msg[REPLAY_KEY], {"provider": "prov", "model": "mod", "wire": None})
        self.assertEqual(msg["tool_calls"][0]["id"], "c1")
        self.assertEqual(msg["tool_calls"][0]["function"]["name"], "read_file")

    async def test_tool_result_still_follows_the_assistant_message(self):
        seen, _ = await _run_loop([self._round(), self.FINAL])
        roles = [m["role"] for m in seen[1]]
        self.assertEqual(roles, ["user", "assistant", "tool"])
        self.assertEqual(seen[1][2]["tool_call_id"], "c1")

    async def test_reasoning_is_kept_even_when_it_is_not_shown_to_the_client(self):
        seen, out = await _run_loop([self._round(), self.FINAL], reasoning=None)
        self.assertFalse([c for c in out if isinstance(c, ReasoningChunk)], "reasoning level off: nothing streamed")
        self.assertEqual(_assistant_with_tools(seen[1])[0][REASONING_KEY], REASON)

    async def test_no_narration_and_no_reasoning_gives_the_old_shape_plus_the_replay_entry(self):
        seen, _ = await _run_loop([self._round(reasoning="", text=""), self.FINAL])
        msg = _assistant_with_tools(seen[1])[0]
        self.assertIsNone(msg["content"])
        self.assertNotIn(REASONING_KEY, msg)
        self.assertIn(REPLAY_KEY, msg)

    async def test_each_round_keeps_its_own_reasoning(self):
        seen, _ = await _run_loop([self._round(reasoning="first thoughts here", text="one", call_id="c1"),
                                   self._round(reasoning="second thoughts here", text="two", call_id="c2"),
                                   self.FINAL])
        rounds = _assistant_with_tools(seen[2])
        self.assertEqual([m[REASONING_KEY] for m in rounds], ["first thoughts here", "second thoughts here"])
        self.assertEqual([m["content"] for m in rounds], ["one", "two"])

    async def test_handler_record_is_stored_and_never_forwarded_to_the_client(self):
        wire = {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "sig"}]}
        record = AssistantRecordChunk(provider="anthropic", model="claude-x", wire=wire)
        seen, out = await _run_loop([self._round(extra=[record]), self.FINAL])
        self.assertFalse([c for c in out if isinstance(c, AssistantRecordChunk)])
        msg = _assistant_with_tools(seen[1])[0]
        self.assertEqual(msg[REPLAY_KEY], {"provider": "anthropic", "model": "claude-x", "wire": wire})

    async def test_handler_supplied_canon_wins_over_the_collected_chunks(self):
        record = AssistantRecordChunk(provider="p2", model="m2", canon={"content": "canon text", "reasoning": "canon thoughts"})
        seen, _ = await _run_loop([self._round(extra=[record]), self.FINAL])
        msg = _assistant_with_tools(seen[1])[0]
        self.assertEqual((msg["content"], msg[REASONING_KEY]), ("canon text", "canon thoughts"))

    async def test_a_failure_building_the_extras_keeps_the_tool_calls_and_is_logged(self):
        with patch("core.agent_engine.default_record", side_effect=RuntimeError("boom")):
            with self.assertLogs("core.agent_engine", level="WARNING") as captured:
                seen, _ = await _run_loop([self._round(), self.FINAL])
        msg = _assistant_with_tools(seen[1])[0]
        self.assertEqual(set(msg), {"role", "content", "tool_calls"})
        self.assertEqual(msg["tool_calls"][0]["id"], "c1")
        self.assertTrue(any("replay" in line.lower() for line in captured.output))

    async def test_a_normal_run_logs_no_replay_warning(self):
        with self.assertNoLogs("core.agent_engine", level="WARNING"):
            await _run_loop([self._round(), self.FINAL])


class TestContextEstimateCountsReasoning(unittest.TestCase):
    def test_reasoning_is_counted_and_the_replay_entry_is_not(self):
        from core.agent_engine import _history_text
        text = _history_text([
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "narration", REASONING_KEY: "R" * 50, REPLAY_KEY: {"wire": {"big": "W" * 500}}},
        ])
        self.assertIn("question", text)
        self.assertIn("narration", text)
        self.assertIn("R" * 50, text)
        self.assertNotIn("W", text)

    def test_messages_without_the_new_keys_count_exactly_as_before(self):
        from core.agent_engine import _history_text
        msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": None}, {"role": "tool", "content": "c"}]
        self.assertEqual(_history_text(msgs), "\n".join(str(m.get("content", "") or "") for m in msgs))

    def test_the_budget_helpers_see_reasoning(self):
        from core.agent_engine import AgentEngine
        ns = SimpleNamespace(provider="prov", model="mod")
        ns._remaining_context_budget = AgentEngine._remaining_context_budget.__get__(ns)
        plain = [{"role": "assistant", "content": "x"}]
        heavy = [{"role": "assistant", "content": "x", REASONING_KEY: "word " * 4000}]
        with patch("core.agent_engine.get_model_capability", return_value=None):
            self.assertLess(ns._remaining_context_budget(heavy), ns._remaining_context_budget(plain))


# --------------------------------------------------------------------------------------------------------
# 3 + 4. handler boundary and the conformance suite
# --------------------------------------------------------------------------------------------------------

async def _drain(agen):
    async for _ in agen:
        pass


class _Capture:
    """Builds one real handler, mocks its SDK call, and returns the `messages` it would have sent."""

    def __init__(self, name, build, messages_of, keeps_call_ids=True):
        self.name, self.build, self.messages_of = name, build, messages_of
        self.keeps_call_ids = keeps_call_ids   # native Ollama has no round-trip tool-call ids, by design

    async def sent(self, history, **config):
        handler, patcher, mock = self.build(**config)
        with patcher:
            await _drain(handler.create_message("", history, stream=False))
        return self.messages_of(mock)


def _openai_like(module, klass, sdk_name):
    def build(**config):
        import importlib
        mod = importlib.import_module(module)
        with patch(f"{module}.{sdk_name}"):
            handler = getattr(mod, klass)({"api_key": "fake", "model": "some-model", **config})
        mock = AsyncMock(side_effect=RuntimeError("stop after capturing"))
        handler.client.chat.completions.create = mock
        return handler, patch.object(handler, "__class__", handler.__class__), mock
    return build


def _build_openai(**config):
    from providers.handlers.openai_handler import OpenAIHandler
    with patch("providers.handlers.openai_handler.AsyncOpenAI"):
        handler = OpenAIHandler({"api_key": "fake", "model": "gpt-4o", "openai_api": "chat", **config})   # TR-03: this suite is about chat-shaped messages; the Responses path has its own tests
    mock = AsyncMock(side_effect=RuntimeError("stop"))
    handler.client.chat.completions.create = mock
    return handler, patch.object(handler, "model", handler.model), mock


def _build_groq(**config):
    from providers.handlers.groq_handler import GroqHandler
    with patch("providers.handlers.groq_handler.AsyncGroq"):
        handler = GroqHandler({"api_key": "fake", "model": "llama-3.3-70b-versatile", **config})
    mock = AsyncMock(side_effect=RuntimeError("stop"))
    handler.client.chat.completions.create = mock
    return handler, patch.object(handler, "model", handler.model), mock


def _build_ollama_cloud(**config):
    from providers.handlers.ollama_cloud_handler import OllamaCloudHandler
    handler = OllamaCloudHandler({"api_key": "fake", "model": "gpt-oss:20b", **config})
    client = MagicMock()
    client.chat.completions.create = AsyncMock(side_effect=RuntimeError("stop"))
    return handler, patch.object(handler, "_get_client", return_value=client), client.chat.completions.create


def _build_ollama(**config):
    from providers.handlers.ollama_handler import OllamaHandler
    handler = OllamaHandler({"api_key": "", "model": "qwen3:8b", **config})
    client = MagicMock()
    client.chat = AsyncMock(side_effect=RuntimeError("stop"))
    return handler, patch.object(handler, "_get_client", return_value=client), client.chat


def _build_anthropic(**config):
    from providers.handlers.anthropic_handler import AnthropicHandler
    handler = AnthropicHandler({"api_key": "fake", "model": "claude-3-5-sonnet-20241022", **config})
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=RuntimeError("stop"))
    return handler, patch.object(handler, "_get_client", return_value=client), client.messages.create


def _build_litellm(**config):
    from providers.handlers.litellm_handler import LiteLLMHandler
    handler = LiteLLMHandler({"api_key": "fake", "model": "deepseek/deepseek-v4-pro", **config})
    mock = AsyncMock(side_effect=RuntimeError("stop"))
    return handler, patch("litellm.acompletion", new=mock), mock


def _kwargs_messages(mock):
    return mock.call_args.kwargs["messages"]


ALL_HANDLERS = [
    _Capture("openai", _build_openai, _kwargs_messages),
    _Capture("groq", _build_groq, _kwargs_messages),
    _Capture("ollama_cloud", _build_ollama_cloud, _kwargs_messages),
    _Capture("ollama", _build_ollama, _kwargs_messages, keeps_call_ids=False),
    _Capture("anthropic", _build_anthropic, _kwargs_messages),
    _Capture("litellm", _build_litellm, _kwargs_messages),
]


class TestConformanceAllHandlers(unittest.IsolatedAsyncioTestCase):
    """Properties every handler must keep, whatever its provider (the shared conformance suite)."""

    async def test_no_private_key_and_no_unasked_reasoning_ever_reaches_a_provider(self):
        for cap in ALL_HANDLERS:
            with self.subTest(handler=cap.name):
                history = _history()
                sent = json.dumps(await cap.sent(history), default=str)
                self.assertNotIn(REPLAY_KEY, sent)
                if cap.name != "ollama_cloud":           # TR-04: its policy sends the portable text under "reasoning"
                    self.assertNotIn('"reasoning"', sent)
                self.assertNotIn("some_other", sent, "the record's provider/model must not leak")

    async def test_a_plain_assistant_message_carrying_replay_data_is_stripped_too(self):
        """Not only tool rounds: a final-answer message (no tool calls) must not leak either. Ollama passes such
        messages through unchanged in its own converter, so only the boundary call protects it."""
        history = [{"role": "user", "content": "hi"},
                   {"role": "assistant", "content": "an earlier answer", REASONING_KEY: REASON,
                    REPLAY_KEY: {"provider": "some_other", "model": "m", "wire": {"x": "y"}}},
                   {"role": "user", "content": "and again"}]
        for cap in ALL_HANDLERS:
            with self.subTest(handler=cap.name):
                sent = json.dumps(await cap.sent(history), default=str)
                self.assertNotIn(REPLAY_KEY, sent)
                self.assertNotIn("some_other", sent)
                self.assertIn("an earlier answer", sent)

    async def test_the_callers_history_is_not_modified(self):
        for cap in ALL_HANDLERS:
            with self.subTest(handler=cap.name):
                history = _history()
                before = copy.deepcopy(history)
                await cap.sent(history)
                self.assertEqual(history, before)

    async def test_narration_and_the_tool_call_survive(self):
        for cap in ALL_HANDLERS:
            with self.subTest(handler=cap.name):
                sent = json.dumps(await cap.sent(_history()), default=str)
                self.assertIn(NARRATION, sent)
                if cap.keeps_call_ids:
                    self.assertIn("call_1", sent)
                self.assertIn("read_file", sent)

    async def test_a_history_without_any_replay_data_is_sent_exactly_as_before(self):
        plain = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}, {"role": "user", "content": "again"}]
        for cap in ALL_HANDLERS:
            with self.subTest(handler=cap.name):
                sent = await cap.sent(copy.deepcopy(plain))
                texts = [m.get("content") for m in sent if isinstance(m, dict)]
                self.assertEqual([t for t in texts if isinstance(t, str)], ["hi", "hello", "again"])


class TestProviderSpecificReplay(unittest.IsolatedAsyncioTestCase):
    async def _assistant(self, cap, history, **config):
        sent = await cap.sent(history, **config)
        return [m for m in sent if m.get("role") == "assistant"][0]

    async def test_deepseek_through_the_gateway_gets_reasoning_content(self):
        cap = ALL_HANDLERS[-1]
        m = await self._assistant(cap, _history(), provider="deepseek")
        self.assertEqual(m["reasoning_content"], REASON)

    async def test_kimi_through_the_gateway_gets_reasoning_content(self):
        cap = ALL_HANDLERS[-1]
        m = await self._assistant(cap, _history(), provider="moonshot", model="moonshot/kimi-k3")
        self.assertEqual(m["reasoning_content"], REASON)

    async def test_gateway_history_without_reasoning_gets_the_filler(self):
        """History rebuilt from the database (or from another provider) has no reasoning: DeepSeek still needs the field."""
        cap = ALL_HANDLERS[-1]
        m = await self._assistant(cap, _history(reasoning=""), provider="deepseek")
        self.assertEqual(m["reasoning_content"], " ")

    async def test_other_gateway_providers_get_no_reasoning_field(self):
        cap = ALL_HANDLERS[-1]
        for provider in ("gemini", "mistral", "xai", "zai", "litellm", None):
            with self.subTest(provider=provider):
                config = {"provider": provider} if provider else {}
                m = await self._assistant(cap, _history(), model="gemini/gemini-3-pro", **config)
                self.assertNotIn("reasoning_content", m)
                self.assertNotIn(REASON, json.dumps(m))

    async def test_native_ollama_carries_thinking_back(self):
        cap = [c for c in ALL_HANDLERS if c.name == "ollama"][0]
        m = await self._assistant(cap, _history())
        self.assertEqual(m["thinking"], REASON)
        self.assertEqual(m["content"], NARRATION)

    async def test_native_ollama_without_reasoning_sends_no_thinking_field(self):
        cap = [c for c in ALL_HANDLERS if c.name == "ollama"][0]
        m = await self._assistant(cap, _history(reasoning=""))
        self.assertNotIn("thinking", m)

    async def test_providers_without_a_verified_rule_do_not_receive_the_reasoning_text(self):
        for name in ("openai", "groq", "anthropic"):         # groq: the harness builds it with a model that does not reason
            cap = [c for c in ALL_HANDLERS if c.name == name][0]
            with self.subTest(handler=name):
                self.assertNotIn(REASON, json.dumps(await cap.sent(_history()), default=str))

    async def test_anthropic_replays_the_signed_thinking_block(self):
        """TR-02: a record the Anthropic handler made for the SAME model is sent back verbatim, signature included."""
        cap = [c for c in ALL_HANDLERS if c.name == "anthropic"][0]
        wire = {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "sig-123"},
                                                  {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {}}]}
        history = _history(record={"provider": "anthropic", "model": "claude-3-5-sonnet-20241022", "wire": wire})
        self.assertIn("sig-123", json.dumps(await cap.sent(history), default=str))

    async def test_anthropic_does_not_replay_another_models_signed_block(self):
        cap = [c for c in ALL_HANDLERS if c.name == "anthropic"][0]
        wire = {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "sig-123"},
                                                  {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {}}]}
        history = _history(record={"provider": "anthropic", "model": "claude-opus-4-8", "wire": wire})
        self.assertNotIn("sig-123", json.dumps(await cap.sent(history), default=str))


class TestFactoryTellsTheGatewayHandlerItsProvider(unittest.TestCase):
    def test_gateway_handler_gets_the_provider_name(self):
        from core.factory import HandlerFactory
        from core.tools.user_registry import UserToolRegistry
        registry = UserToolRegistry(default_tools=False, enabled_tools=[])
        handler = HandlerFactory.create_handler("mistral", {"api_key": "fake", "model": "mistral-small-latest", "tools": registry})
        self.assertEqual(type(handler).__name__, "LiteLLMHandler")
        self.assertEqual(handler._replay_provider, "mistral")


if __name__ == "__main__":
    unittest.main()
