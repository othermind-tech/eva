# tests/test_deepseek_handler_unit.py
"""
TR-05: the native DeepSeek handler.

A scripted fake of DeepSeek's API (httpx.MockTransport) stands in for the network, so every test is deterministic and
free. The behaviour the fake follows was checked against the live API on 2026-11-13; the real-API checks are in
tests/test_deepseek_handler_live.py (not collected by pytest: it spends tokens).

Covered:
  * the request: URL, key header, model, tools, the explicit ``thinking`` switch (on for any level, an explicit off for
    none), the ``reasoning_effort`` mapping (xhigh is sent as "max"), stream_options only when streaming, max_tokens but never temperature, and that every
    assistant message carries ``reasoning_content`` when the request has tools (the documented HTTP 400 otherwise);
  * parsing a streamed response (reasoning, text, fragmented tool calls, a final usage-only chunk with the cache-hit
    figure) and a plain JSON response, ending with the replay record;
  * the replay round trip through the REAL agent loop;
  * errors (402 = no balance is classified so retrying is not attempted), timeouts, an empty stream;
  * the registry/factory/resolver/support wiring, model listing and the balance's string figures.

Run with:
    pytest tests/test_deepseek_handler_unit.py -v
"""

from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from core.error_handling import ErrorType
from core.types import (
    AssistantRecordChunk,
    ErrorChunk,
    ReasoningChunk,
    TextChunk,
    ToolCallChunk,
    ToolExecutionResult,
    ToolExecutionStatus,
    UsageChunk,
)
from providers.handlers.deepseek_handler import DeepSeekAPIError, DeepSeekHandler, reasoning_effort, thinking_field

KEY = "sk-ds-test-0123456789"
TOOL = {"type": "function", "function": {"name": "read_notes", "description": "d",
                                         "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}


# --------------------------------------------------------------------------------------------------------
# a scripted fake of DeepSeek's API
# --------------------------------------------------------------------------------------------------------

def sse(*events, done=True) -> bytes:
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return (body + ("data: [DONE]\n\n" if done else "")).encode()


def delta(**kw):
    return {"choices": [{"index": 0, "delta": kw}]}


def finish(reason="stop"):
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def usage_only(**kw):
    """DeepSeek's final chunk when stream_options.include_usage is set: no choices, just usage."""
    return {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140,
                                     "prompt_cache_hit_tokens": 64, "prompt_cache_miss_tokens": 36,
                                     "completion_tokens_details": {"reasoning_tokens": 25}, **kw}}


def tool_round_events():
    return [
        delta(role="assistant", reasoning_content="I should "),
        delta(reasoning_content="read the file."),
        delta(content="I'll read it."),
        delta(tool_calls=[{"index": 0, "id": "call_a", "type": "function", "function": {"name": "read_notes", "arguments": ""}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": '{"path":'}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": ' "notes.txt"}'}}]),
        delta(tool_calls=[{"index": 1, "id": "call_b", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "b.txt"}'}}]),
        finish("tool_calls"),
        usage_only(),
    ]


class FakeDeepSeek:
    def __init__(self, *responses):
        self.requests, self.headers, self.urls = [], [], []
        self._responses, self._n = list(responses), 0
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content.decode()))
        self.headers.append(dict(request.headers))
        self.urls.append(str(request.url))
        resp = self._responses[min(self._n, len(self._responses) - 1)]
        self._n += 1
        if isinstance(resp, Exception):
            raise resp
        return resp


def ok_stream(*events):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(*events))


def error_json(status, message, etype="invalid_request_error"):
    return httpx.Response(status, json={"error": {"message": message, "type": etype}})


def make_handler(fake, **config):
    cfg = {"api_key": KEY, "model": "deepseek-v4-pro", "provider_tools": [TOOL], "tool_classes": {}, "_transport": fake.transport}
    cfg.update(config)
    return DeepSeekHandler(cfg)


async def collect(handler, messages=None, *, stream=True, reasoning=None, system=""):
    messages = messages if messages is not None else [{"role": "user", "content": "hi"}]
    return [c async for c in handler.create_message(system, messages, stream=stream, reasoning=reasoning)]


def of(chunks, cls):
    return [c for c in chunks if isinstance(c, cls)]


# --------------------------------------------------------------------------------------------------------
# 1. the request
# --------------------------------------------------------------------------------------------------------

class TestRequest(unittest.IsolatedAsyncioTestCase):
    async def test_url_key_model_tools(self):
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), system="be brief")
        body = fake.requests[0]
        self.assertEqual(fake.urls[0], "https://api.deepseek.com/chat/completions")
        self.assertEqual(fake.headers[0]["authorization"], f"Bearer {KEY}")
        self.assertEqual((body["model"], body["stream"], body["tool_choice"]), ("deepseek-v4-pro", True, "auto"))
        self.assertEqual(body["tools"], [TOOL])
        self.assertEqual(body["messages"][0], {"role": "system", "content": "be brief"})

    async def test_thinking_is_switched_explicitly(self):
        self.assertEqual(thinking_field(None), {"type": "disabled"})
        self.assertEqual(thinking_field("off"), {"type": "disabled"})
        for level in ("minimal", "low", "medium", "high", "xhigh"):
            self.assertEqual(thinking_field(level), {"type": "enabled"}, level)
        for level, want in ((None, "disabled"), ("off", "disabled"), ("high", "enabled"), ("low", "enabled")):
            fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
            await collect(make_handler(fake), reasoning=level)
            self.assertEqual(fake.requests[0]["thinking"], {"type": want}, level)

    async def test_reasoning_levels_map_onto_deepseeks_three_effort_values(self):
        """DeepSeek's own mapping sends xhigh DOWN to high, so EVA's strongest level must be sent as "max"."""
        self.assertEqual([reasoning_effort(x) for x in (None, "off")], [None, None])
        self.assertEqual([reasoning_effort(x) for x in ("minimal", "low", "medium", "high", "xhigh")],
                         ["low", "low", "high", "high", "max"])
        for level, want in (("xhigh", "max"), ("low", "low"), ("high", "high")):
            fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
            await collect(make_handler(fake), reasoning=level)
            self.assertEqual(fake.requests[0].get("reasoning_effort"), want, level)
            self.assertEqual(fake.requests[0]["thinking"], {"type": "enabled"})

    async def test_no_effort_is_sent_while_thinking_is_off(self):
        for level in (None, "off"):
            fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
            await collect(make_handler(fake), reasoning=level)
            self.assertNotIn("reasoning_effort", fake.requests[0])
            self.assertEqual(fake.requests[0]["thinking"], {"type": "disabled"})

    async def test_stream_options_only_when_streaming(self):
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake))
        self.assertEqual(fake.requests[0]["stream_options"], {"include_usage": True})
        fake2 = FakeDeepSeek(httpx.Response(200, json={"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}))
        await collect(make_handler(fake2), stream=False)
        self.assertNotIn("stream_options", fake2.requests[0])
        self.assertIs(fake2.requests[0]["stream"], False)

    async def test_max_tokens_is_sent_when_configured_and_temperature_never(self):
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake, max_tokens=77, temperature=0.2))
        self.assertEqual(fake.requests[0]["max_tokens"], 77)
        self.assertNotIn("temperature", fake.requests[0])

    async def test_every_assistant_message_carries_reasoning_content_when_tools_are_present(self):
        history = [
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "a plain earlier answer"},                         # no tool calls, no reasoning
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "n", "reasoning": "real thoughts", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "body"},
        ]
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), history)
        asst = [m for m in fake.requests[0]["messages"] if m["role"] == "assistant"]
        self.assertEqual([m["reasoning_content"] for m in asst], [" ", "real thoughts"])

    async def test_nothing_is_added_when_the_request_has_no_tools(self):
        history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}, {"role": "user", "content": "q2"}]
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake, provider_tools=[]), history)
        self.assertNotIn("reasoning_content", fake.requests[0]["messages"][1])
        self.assertNotIn("tools", fake.requests[0])

    async def test_private_replay_keys_never_reach_deepseek(self):
        history = [{"role": "user", "content": "go"},
                   {"role": "assistant", "content": "n", "reasoning": "r", "tool_calls": [
                       {"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}],
                    "_replay": {"provider": "other", "model": "m", "wire": None}},
                   {"role": "tool", "tool_call_id": "c1", "content": "body"}]
        fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), history)
        sent = json.dumps(fake.requests[0])
        self.assertNotIn("_replay", sent)
        self.assertNotIn('"reasoning":', sent)

    async def test_the_callers_history_is_not_modified(self):
        history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}, {"role": "user", "content": "q2"}]
        before = copy.deepcopy(history)
        await collect(make_handler(FakeDeepSeek(ok_stream(delta(content="ok"), finish()))), history)
        self.assertEqual(history, before)


# --------------------------------------------------------------------------------------------------------
# 2. parsing
# --------------------------------------------------------------------------------------------------------

class TestParsing(unittest.IsolatedAsyncioTestCase):
    async def test_a_streamed_tool_round(self):
        chunks = await collect(make_handler(FakeDeepSeek(ok_stream(*tool_round_events()))), reasoning="high")
        self.assertEqual("".join(c.content for c in of(chunks, ReasoningChunk)), "I should read the file.")
        self.assertEqual("".join(c.content for c in of(chunks, TextChunk)), "I'll read it.")
        calls = of(chunks, ToolCallChunk)
        self.assertEqual([(c.call_id, c.arguments) for c in calls], [("call_a", {"path": "notes.txt"}), ("call_b", {"path": "b.txt"})])

    async def test_usage_from_the_final_usage_only_chunk_with_the_cache_hit_figure(self):
        chunks = await collect(make_handler(FakeDeepSeek(ok_stream(*tool_round_events()))), reasoning="high")
        usage = of(chunks, UsageChunk)
        self.assertEqual(len(usage), 1)
        u = usage[0]
        self.assertEqual((u.prompt_tokens, u.completion_tokens, u.total_tokens, u.cached_tokens, u.reasoning_tokens), (100, 40, 140, 64, 25))
        self.assertEqual((u.provider, u.model), ("deepseek", "deepseek-v4-pro"))

    async def test_the_replay_record_is_last_and_exact(self):
        chunks = await collect(make_handler(FakeDeepSeek(ok_stream(*tool_round_events()))), reasoning="high")
        self.assertIsInstance(chunks[-1], AssistantRecordChunk)
        self.assertEqual(len(of(chunks, AssistantRecordChunk)), 1)
        self.assertEqual(chunks[-1].wire, {
            "role": "assistant", "content": "I'll read it.", "reasoning_content": "I should read the file.",
            "tool_calls": [
                {"id": "call_a", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}},
                {"id": "call_b", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "b.txt"}'}}]})
        self.assertEqual((chunks[-1].provider, chunks[-1].model), ("deepseek", "deepseek-v4-pro"))

    async def test_a_plain_answer_with_thinking_off_has_no_record(self):
        fake = FakeDeepSeek(ok_stream(delta(content="Hel"), delta(content="lo"), finish("stop"), usage_only()))
        chunks = await collect(make_handler(fake), reasoning="off")
        texts = of(chunks, TextChunk)
        self.assertEqual("".join(t.content for t in texts), "Hello")
        self.assertEqual(texts[-1].finish_reason, "stop")
        self.assertEqual(of(chunks, AssistantRecordChunk), [])
        self.assertEqual(of(chunks, ReasoningChunk), [])

    async def test_keepalive_comments_are_skipped(self):
        body = b": keep-alive\n\n" + sse(delta(content="ok"), finish())
        fake = FakeDeepSeek(httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
        self.assertEqual("".join(t.content for t in of(await collect(make_handler(fake)), TextChunk)), "ok")

    async def test_non_streaming_response(self):
        fake = FakeDeepSeek(httpx.Response(200, json={
            "choices": [{"message": {"content": "narr", "reasoning_content": "why", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "a"}'}}]},
                "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12, "prompt_cache_hit_tokens": 4}}))
        chunks = await collect(make_handler(fake), stream=False, reasoning="high")
        self.assertEqual(of(chunks, ReasoningChunk)[0].content, "why")
        self.assertEqual([(c.call_id, c.arguments) for c in of(chunks, ToolCallChunk)], [("t1", {"path": "a"})])
        self.assertEqual(of(chunks, UsageChunk)[0].cached_tokens, 4)
        self.assertEqual(chunks[-1].wire["reasoning_content"], "why")


# --------------------------------------------------------------------------------------------------------
# 3. the replay round trip through the real agent loop
# --------------------------------------------------------------------------------------------------------

class TestReplayThroughTheLoop(unittest.IsolatedAsyncioTestCase):
    async def _run(self, handler):
        from core.agent_engine import AgentEngine
        dispatcher = MagicMock()
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
            status=ToolExecutionStatus.SUCCESS, output={"content": "The codename is OTTER-42."}, metadata=None))
        with patch("core.agent_engine.create_provider_handler", return_value=handler):
            agent = AgentEngine(provider="deepseek", api_key=KEY, model="deepseek-v4-pro", reasoning="high", dispatcher=dispatcher)
        return [c async for c in agent.call(messages=[{"role": "user", "content": "find the codename"}], stream=True)]

    async def test_the_second_request_carries_the_exact_assistant_message(self):
        first = [delta(reasoning_content="Need the notes."), delta(content="I'll read the notes."),
                 delta(tool_calls=[{"index": 0, "id": "call_x", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}}]),
                 finish("tool_calls"), usage_only()]
        second = [delta(reasoning_content="Got it."), delta(content="It is OTTER-42."), finish("stop"), usage_only()]
        fake = FakeDeepSeek(ok_stream(*first), ok_stream(*second))
        out = await self._run(make_handler(fake))
        self.assertEqual(len(fake.requests), 2)
        self.assertIn("OTTER-42", "".join(c.content for c in of(out, TextChunk)))
        asst = [m for m in fake.requests[1]["messages"] if m.get("role") == "assistant"]
        self.assertEqual(asst, [{
            "role": "assistant", "content": "I'll read the notes.", "reasoning_content": "Need the notes.",
            "tool_calls": [{"id": "call_x", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}}]}])
        dump = json.dumps(fake.requests)
        self.assertNotIn("_replay", dump)
        self.assertNotIn('"reasoning":', dump)
        self.assertTrue(all(r["thinking"] == {"type": "enabled"} for r in fake.requests))

    async def test_with_thinking_off_the_tool_round_still_carries_the_field(self):
        """The model streamed no reasoning (thinking off): the wire message has none, the handler still fills the field."""
        first = [delta(content="reading"),
                 delta(tool_calls=[{"index": 0, "id": "call_x", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}]),
                 finish("tool_calls")]
        fake = FakeDeepSeek(ok_stream(*first), ok_stream(delta(content="done"), finish("stop")))
        from core.agent_engine import AgentEngine
        dispatcher = MagicMock()
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output={"content": "x"}, metadata=None))
        with patch("core.agent_engine.create_provider_handler", return_value=make_handler(fake)):
            agent = AgentEngine(provider="deepseek", api_key=KEY, model="deepseek-v4-pro", reasoning=None, dispatcher=dispatcher)
        _ = [c async for c in agent.call(messages=[{"role": "user", "content": "go"}], stream=True)]
        asst = [m for m in fake.requests[1]["messages"] if m.get("role") == "assistant"]
        self.assertEqual([m["reasoning_content"] for m in asst], [" "])
        self.assertEqual(fake.requests[1]["thinking"], {"type": "disabled"})


class TestHistoryFromAnotherProvider(unittest.IsolatedAsyncioTestCase):
    async def test_deepseeks_own_wire_is_sent_verbatim_and_another_providers_is_not(self):
        wire = {"role": "assistant", "content": "n", "reasoning_content": "r", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": '{"a":   1}'}}]}
        call = [{"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}]
        for provider, expect_wire in (("deepseek", True), ("openai", False)):
            history = [{"role": "user", "content": "go"},
                       {"role": "assistant", "content": "DIFFERENT", "tool_calls": call,
                        "_replay": {"provider": provider, "model": "m", "wire": copy.deepcopy(wire)}},
                       {"role": "tool", "tool_call_id": "c1", "content": "body"}]
            fake = FakeDeepSeek(ok_stream(delta(content="ok"), finish()))
            await collect(make_handler(fake), history)
            sent = fake.requests[0]["messages"][1]
            self.assertEqual(sent == wire, expect_wire, provider)
            self.assertEqual(sent["reasoning_content"] if not expect_wire else "r", "r" if expect_wire else " ")


# --------------------------------------------------------------------------------------------------------
# 4. errors
# --------------------------------------------------------------------------------------------------------

class TestErrors(unittest.IsolatedAsyncioTestCase):
    async def _one_error(self, response, stream=True):
        chunks = await collect(make_handler(FakeDeepSeek(response)), stream=stream)
        errors = of(chunks, ErrorChunk)
        self.assertEqual(len(errors), 1, chunks)
        return errors[0]

    async def test_status_codes_are_classified_for_the_fallback_chain(self):
        cases = [(429, ErrorType.RATE_LIMIT), (401, ErrorType.AUTH), (402, ErrorType.AUTH), (403, ErrorType.AUTH),
                 (404, ErrorType.INVALID_MODEL), (400, ErrorType.INVALID_REQUEST), (422, ErrorType.INVALID_REQUEST),
                 (500, ErrorType.PROVIDER_DOWN), (503, ErrorType.PROVIDER_DOWN)]
        for status, want in cases:
            for stream in (True, False):
                err = await self._one_error(error_json(status, "boom"), stream=stream)
                self.assertEqual((err.provider, err.error_type), ("deepseek", want.value), (status, stream))

    async def test_insufficient_balance_message_is_kept(self):
        err = await self._one_error(error_json(402, "Insufficient Balance", "unknown_error"))
        self.assertIn("Insufficient Balance", err.message)

    async def test_the_key_is_never_echoed(self):
        err = await self._one_error(error_json(401, f"Authentication Fails: {KEY}"))
        self.assertNotIn(KEY, err.message)

    async def test_an_error_inside_the_stream(self):
        fake = FakeDeepSeek(ok_stream(delta(content="partial"), {"error": {"message": "overloaded", "type": "server_error"}}))
        errors = of(await collect(make_handler(fake)), ErrorChunk)
        self.assertEqual(len(errors), 1)
        self.assertIn("overloaded", errors[0].message)

    async def test_an_empty_stream_is_an_error_not_silence(self):
        err = await self._one_error(httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: [DONE]\n\n"))
        self.assertEqual(err.error_type, "provider_down")

    async def test_timeouts_and_connection_failures(self):
        req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        self.assertEqual((await self._one_error(httpx.ReadTimeout("slow", request=req))).error_type, "timeout")
        self.assertEqual((await self._one_error(httpx.ConnectError("no route", request=req))).error_type, "provider_down")

    async def test_error_class_carries_what_the_classifier_reads(self):
        from core.error_handling import classify_error
        e = DeepSeekAPIError("x", status_code=402, type="t", code="c")
        self.assertEqual((e.status_code, e.type, e.code), (402, "t", "c"))
        self.assertEqual(classify_error(e), ErrorType.AUTH)


# --------------------------------------------------------------------------------------------------------
# 5. wiring and supporting modules
# --------------------------------------------------------------------------------------------------------

class TestWiring(unittest.TestCase):
    def test_deepseek_is_a_native_chat_ready_provider(self):
        from providers import registry
        spec = registry.get_spec("deepseek")
        self.assertTrue(spec.is_native and spec.chat_ready and not spec.via_litellm)
        self.assertEqual(spec.env_key, "DEEPSEEK_API_KEY")
        self.assertIn("deepseek", registry.native_names())
        self.assertNotIn("deepseek", registry.alias_prefixes())

    def test_the_resolver_routes_it_natively_and_keeps_the_model_name(self):
        from core.providers.resolver import resolver
        r = resolver.resolve("deepseek", "deepseek-v4-pro")
        self.assertTrue(r.is_native and not r.via_litellm and r.supported and r.chat_ready)
        self.assertEqual(r.prefixed_model, "deepseek-v4-pro")

    def test_the_factory_builds_the_native_handler(self):
        from core.factory import HandlerFactory
        from core.tools.user_registry import UserToolRegistry
        registry = UserToolRegistry(default_tools=False, enabled_tools=[])
        handler = HandlerFactory.create_handler("deepseek", {"api_key": "fake", "model": "deepseek-v4-pro", "tools": registry})
        self.assertIsInstance(handler, DeepSeekHandler)
        self.assertEqual((handler.model, handler.api_key), ("deepseek-v4-pro", "fake"))

    def test_reasoning_offers_deepseeks_three_depths_and_can_be_switched_off(self):
        from core.providers.reasoning_support import get_reasoning_support
        s = get_reasoning_support("deepseek", "deepseek-v4-pro")
        self.assertEqual((s.levels, s.can_disable), (("low", "high", "xhigh"), True))

    def test_parameter_support_is_max_tokens_only(self):
        from core.providers.param_support import get_param_support
        p = get_param_support("deepseek", "deepseek-v4-pro")
        self.assertEqual((p.supports_temperature, p.token_limit_param), (False, "max_tokens"))

    def test_the_replay_policy_sends_reasoning_content_and_the_wire(self):
        from providers.replay import policy_for
        p = policy_for("deepseek")
        self.assertEqual((p.reasoning_field, p.filler, p.use_wire), ("reasoning_content", " ", True))


class TestProviderApi(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import providers.capability.deepseek.provider_api as api
        self.api = api
        self.addCleanup(setattr, api, "_TRANSPORT", None)

    def _serve(self, routes):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, request.headers.get("authorization")))
            return routes[request.url.path](request) if request.url.path in routes else httpx.Response(404)

        self.api._TRANSPORT = httpx.MockTransport(handler)
        return seen

    async def test_list_models_is_sorted_and_uses_the_key(self):
        seen = self._serve({"/models": lambda r: httpx.Response(200, json={"object": "list", "data": [
            {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek"}, {"id": "deepseek-flash", "object": "model"}]})})
        models = await self.api.list_models(api_key=KEY)
        self.assertEqual([m.model_id for m in models], ["deepseek-flash", "deepseek-v4-pro"])
        self.assertEqual(seen, [("/models", f"Bearer {KEY}")])

    async def test_list_models_carries_the_context_window_the_api_reports(self):
        self._serve({"/models": lambda r: httpx.Response(200, json={"object": "list", "data": [
            {"id": "deepseek-flash", "object": "model", "owned_by": "deepseek", "name": "DeepSeek-V4.1-Flash",
             "context_window": 1048576, "max_output_tokens": 393216}]})})
        (model,) = await self.api.list_models(api_key=KEY)
        self.assertEqual((model.context_window, model.display_name), (1048576, "DeepSeek-V4.1-Flash"))

    async def test_balance_figures_arrive_as_strings(self):
        self._serve({"/user/balance": lambda r: httpx.Response(200, json={"is_available": True, "balance_infos": [
            {"currency": "CNY", "total_balance": "110.00", "granted_balance": "10.00", "topped_up_balance": "100.00"}]})})
        self.assertEqual(await self.api.get_balance(api_key=KEY), {
            "is_available": True, "balances": [{"currency": "CNY", "total": 110.0, "granted": 10.0, "topped_up": 100.0}]})

    async def test_balance_tolerates_missing_fields(self):
        self._serve({"/user/balance": lambda r: httpx.Response(200, json={"balance_infos": [{"currency": "USD", "total_balance": "5"}]})})
        self.assertEqual(await self.api.get_balance(api_key=KEY), {
            "is_available": None, "balances": [{"currency": "USD", "total": 5.0, "granted": None, "topped_up": None}]})

    async def test_a_rejected_key_is_not_valid_and_the_error_hides_it(self):
        self._serve({"/models": lambda r: httpx.Response(401, json={"error": {"message": f"bad key {KEY}"}})})
        self.assertFalse(await self.api.validate_api_key(api_key=KEY))
        with self.assertRaises(self.api.ProviderAPIError) as ctx:
            await self.api.list_models(api_key=KEY)
        self.assertNotIn(KEY, str(ctx.exception))

    async def test_no_key_raises_provider_key_error_and_status_says_unconfigured(self):
        with patch.object(self.api._credentials, "resolve_api_key", return_value=""), \
                patch.object(self.api._credentials, "is_configured", return_value=False):
            with self.assertRaises(self.api.ProviderKeyError):
                await self.api.list_models()
            status = await self.api.get_status()
        self.assertFalse(status.api_key_configured)

    async def test_the_resolver_lists_models_through_this_module(self):
        from core.providers.resolver import resolver
        self._serve({"/models": lambda r: httpx.Response(200, json={"data": [{"id": "deepseek-v4-pro"}]})})
        resolver.invalidate_cache("deepseek")
        models = await resolver.list_models("deepseek", api_key=KEY, live=True)
        resolver.invalidate_cache("deepseek")
        self.assertEqual([m.model_id for m in models], ["deepseek-v4-pro"])


if __name__ == "__main__":
    unittest.main()
