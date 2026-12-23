# tests/test_moonshot_handler_unit.py
"""
TR-06: the native Moonshot (Kimi) handler.

A scripted fake of Kimi's API (httpx.MockTransport) stands in for the network, so every test is deterministic and
free. What is covered:

  * the request: URL, key header, model, tools, the reasoning level mapping, optional max_tokens, no temperature,
    and that private replay keys never reach the provider;
  * parsing a streamed response (reasoning, text, tool calls fragmented across events, usage in either place) and a
    plain JSON response into EVA's chunks, ending with the replay record (the exact assistant message);
  * the replay round trip through the REAL agent loop: the next request carries the model's narration, its
    ``reasoning_content`` and the tool call (id and argument string untouched), and nothing private;
  * history that came from another provider gets the filler, not a crash;
  * errors: every kind is classified the way the fallback chain expects, and the key is never echoed;
  * the supporting pieces: registry/factory/resolver wiring, reasoning and parameter support, model listing,
    balance and key validation.

The live checks against the real API are in tests/test_replay_record_live.py and
tests/test_moonshot_handler_live.py (not collected by pytest: they spend tokens).

Run with:
    pytest tests/test_moonshot_handler_unit.py -v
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
from providers.handlers.moonshot_handler import MoonshotAPIError, MoonshotHandler, reasoning_effort

KEY = "sk-test-key-0123456789"
TOOL = {"type": "function", "function": {"name": "read_notes", "description": "d",
                                         "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}


# --------------------------------------------------------------------------------------------------------
# a scripted fake of Kimi's API
# --------------------------------------------------------------------------------------------------------

def sse(*events, done=True) -> bytes:
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return (body + ("data: [DONE]\n\n" if done else "")).encode()


def delta(**kw):
    return {"choices": [{"index": 0, "delta": kw}]}


def finish(reason="stop", usage=None, where="choice"):
    ev = {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}
    if usage and where == "choice":
        ev["choices"][0]["usage"] = usage
    elif usage:
        ev["usage"] = usage
    return ev


def tool_round_events(usage_where="choice"):
    """What Kimi streams for 'narration + reasoning + two tool calls, arguments split over several events'."""
    return [
        delta(role="assistant", reasoning_content="I should "),
        delta(reasoning_content="read the file."),
        delta(content="I'll read it."),
        delta(tool_calls=[{"index": 0, "id": "read_notes:0", "type": "function", "function": {"name": "read_notes", "arguments": ""}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": '{"path":'}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": ' "notes.txt"}'}}]),
        delta(tool_calls=[{"index": 1, "id": "read_notes:1", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "b.txt"}'}}]),
        finish("tool_calls", {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140, "cached_tokens": 64}, usage_where),
    ]


class FakeKimi:
    """An httpx transport that records requests and answers from a list of responders (one per request)."""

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
        return resp(request) if callable(resp) else resp


def ok_stream(*events, **kw):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(*events, **kw))


def error_json(status, message, etype="invalid_request_error"):
    return httpx.Response(status, json={"error": {"message": message, "type": etype}})


def make_handler(fake, **config):
    cfg = {"api_key": KEY, "model": "kimi-k3", "provider_tools": [TOOL], "tool_classes": {}, "_transport": fake.transport}
    cfg.update(config)
    return MoonshotHandler(cfg)


async def collect(handler, messages=None, *, stream=True, reasoning=None, system=""):
    messages = messages if messages is not None else [{"role": "user", "content": "hi"}]
    return [c async for c in handler.create_message(system, messages, stream=stream, reasoning=reasoning)]


def of(chunks, cls):
    return [c for c in chunks if isinstance(c, cls)]


# --------------------------------------------------------------------------------------------------------
# 1. the request
# --------------------------------------------------------------------------------------------------------

class TestRequest(unittest.IsolatedAsyncioTestCase):
    async def test_url_key_model_tools_and_stream_flag(self):
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), system="be brief")
        body = fake.requests[0]
        self.assertEqual(fake.urls[0], "https://api.moonshot.ai/v1/chat/completions")
        self.assertEqual(fake.headers[0]["authorization"], f"Bearer {KEY}")
        self.assertEqual((body["model"], body["stream"], body["tool_choice"]), ("kimi-k3", True, "auto"))
        self.assertEqual(body["tools"], [TOOL])
        self.assertEqual(body["messages"][0], {"role": "system", "content": "be brief"})

    async def test_a_model_saved_with_the_old_gateway_prefix_still_works(self):
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        handler = make_handler(fake, model="moonshot/kimi-k3")
        await collect(handler)
        self.assertEqual((handler.model, fake.requests[0]["model"]), ("kimi-k3", "kimi-k3"))

    async def test_no_tools_means_no_tool_fields(self):
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake, provider_tools=[]))
        self.assertNotIn("tools", fake.requests[0])
        self.assertNotIn("tool_choice", fake.requests[0])

    async def test_reasoning_levels_map_onto_kimis_three(self):
        self.assertEqual([reasoning_effort(x) for x in (None, "off")], [None, None])
        self.assertEqual([reasoning_effort(x) for x in ("minimal", "low", "medium", "high", "xhigh")],
                         ["low", "low", "high", "high", "max"])
        for level, want in (("xhigh", "max"), ("low", "low"), (None, None)):
            fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
            await collect(make_handler(fake), reasoning=level)
            self.assertEqual(fake.requests[0].get("reasoning_effort"), want, level)

    async def test_max_tokens_is_sent_when_configured_and_temperature_never(self):
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake, max_tokens=77, temperature=0.2))
        self.assertEqual(fake.requests[0]["max_tokens"], 77)
        self.assertNotIn("temperature", fake.requests[0])
        fake2 = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake2))
        self.assertNotIn("max_tokens", fake2.requests[0])

    async def test_non_streaming_flag(self):
        fake = FakeKimi(httpx.Response(200, json={"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}))
        await collect(make_handler(fake), stream=False)
        self.assertIs(fake.requests[0]["stream"], False)

    async def test_private_replay_keys_never_reach_kimi(self):
        history = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "narration", "reasoning": "my thoughts", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}],
             "_replay": {"provider": "other", "model": "m", "wire": None}},
            {"role": "tool", "tool_call_id": "c1", "content": "body"},
        ]
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), history)
        sent = json.dumps(fake.requests[0])
        self.assertNotIn("_replay", sent)
        self.assertNotIn('"reasoning":', sent)
        asst = fake.requests[0]["messages"][1]
        self.assertEqual((asst["content"], asst["reasoning_content"]), ("narration", "my thoughts"))


# --------------------------------------------------------------------------------------------------------
# 2. parsing
# --------------------------------------------------------------------------------------------------------

class TestStreamParsing(unittest.IsolatedAsyncioTestCase):
    async def test_a_streamed_tool_round(self):
        fake = FakeKimi(ok_stream(*tool_round_events()))
        chunks = await collect(make_handler(fake))
        self.assertEqual("".join(c.content for c in of(chunks, ReasoningChunk)), "I should read the file.")
        self.assertEqual("".join(c.content for c in of(chunks, TextChunk)), "I'll read it.")
        calls = of(chunks, ToolCallChunk)
        self.assertEqual([(c.call_id, c.tool_name) for c in calls], [("read_notes:0", "read_notes"), ("read_notes:1", "read_notes")])
        self.assertEqual([c.arguments for c in calls], [{"path": "notes.txt"}, {"path": "b.txt"}])
        usage = of(chunks, UsageChunk)
        self.assertEqual(len(usage), 1)
        self.assertEqual((usage[0].prompt_tokens, usage[0].completion_tokens, usage[0].total_tokens, usage[0].cached_tokens),
                         (100, 40, 140, 64))
        self.assertEqual((usage[0].provider, usage[0].model), ("moonshot", "kimi-k3"))

    async def test_usage_at_the_top_level_is_read_too(self):
        fake = FakeKimi(ok_stream(delta(content="x"), finish("stop", {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}, "top")))
        usage = of(await collect(make_handler(fake)), UsageChunk)
        self.assertEqual([(u.prompt_tokens, u.completion_tokens) for u in usage], [(5, 2)])

    async def test_the_replay_record_is_the_last_chunk_and_holds_the_exact_message(self):
        chunks = await collect(make_handler(FakeKimi(ok_stream(*tool_round_events()))))
        self.assertIsInstance(chunks[-1], AssistantRecordChunk)
        self.assertEqual(len(of(chunks, AssistantRecordChunk)), 1)
        rec = chunks[-1]
        self.assertEqual((rec.provider, rec.model), ("moonshot", "kimi-k3"))
        self.assertEqual(rec.wire, {
            "role": "assistant", "content": "I'll read it.", "reasoning_content": "I should read the file.",
            "tool_calls": [
                {"id": "read_notes:0", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}},
                {"id": "read_notes:1", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "b.txt"}'}},
            ]})

    async def test_a_plain_answer_ends_with_a_finish_marker_and_has_no_record_without_reasoning(self):
        fake = FakeKimi(ok_stream(delta(content="Hel"), delta(content="lo"), finish("stop")))
        chunks = await collect(make_handler(fake))
        texts = of(chunks, TextChunk)
        self.assertEqual("".join(t.content for t in texts), "Hello")
        self.assertEqual(texts[-1].finish_reason, "stop")
        self.assertEqual(of(chunks, AssistantRecordChunk), [])

    async def test_an_answer_with_reasoning_keeps_a_record(self):
        fake = FakeKimi(ok_stream(delta(reasoning_content="think"), delta(content="done"), finish("stop")))
        rec = of(await collect(make_handler(fake)), AssistantRecordChunk)[0]
        self.assertEqual(rec.wire, {"role": "assistant", "content": "done", "reasoning_content": "think"})

    async def test_keepalives_comments_and_garbage_lines_are_skipped(self):
        body = (b": keep-alive\n\n" + b"data: not json\n\n" + sse(delta(content="ok"), finish()))
        fake = FakeKimi(httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
        self.assertEqual("".join(t.content for t in of(await collect(make_handler(fake)), TextChunk)), "ok")

    async def test_non_streaming_response(self):
        fake = FakeKimi(httpx.Response(200, json={
            "choices": [{"message": {"content": "narr", "reasoning_content": "why", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "a"}'}}]},
                "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}}))
        chunks = await collect(make_handler(fake), stream=False)
        self.assertEqual(of(chunks, ReasoningChunk)[0].content, "why")
        self.assertEqual([(c.call_id, c.arguments) for c in of(chunks, ToolCallChunk)], [("t1", {"path": "a"})])
        self.assertEqual(of(chunks, UsageChunk)[0].total_tokens, 12)
        self.assertEqual(chunks[-1].wire["reasoning_content"], "why")

    async def test_non_streaming_plain_answer(self):
        fake = FakeKimi(httpx.Response(200, json={"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}))
        chunks = await collect(make_handler(fake), stream=False)
        self.assertEqual([(t.content, t.finish_reason) for t in of(chunks, TextChunk)], [("hi", "stop")])


# --------------------------------------------------------------------------------------------------------
# 3. the replay round trip through the real agent loop
# --------------------------------------------------------------------------------------------------------

class TestReplayThroughTheLoop(unittest.IsolatedAsyncioTestCase):
    async def _run(self, fake, handler):
        from core.agent_engine import AgentEngine
        dispatcher = MagicMock()
        dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
            status=ToolExecutionStatus.SUCCESS, output={"content": "The codename is OTTER-42."}, metadata=None))
        with patch("core.agent_engine.create_provider_handler", return_value=handler):
            agent = AgentEngine(provider="moonshot", api_key=KEY, model="kimi-k3", reasoning="high", dispatcher=dispatcher)
        return [c async for c in agent.call(messages=[{"role": "user", "content": "find the codename"}], stream=True)]

    async def test_the_second_request_carries_the_exact_assistant_message(self):
        first = [
            delta(reasoning_content="Need the notes."),
            delta(content="I'll read the notes."),
            delta(tool_calls=[{"index": 0, "id": "read_notes:0", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}}]),
            finish("tool_calls", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
        ]
        second = [delta(reasoning_content="Got it."), delta(content="It is OTTER-42."), finish("stop")]
        fake = FakeKimi(ok_stream(*first), ok_stream(*second))
        out = await self._run(fake, make_handler(fake))
        self.assertEqual(len(fake.requests), 2)
        self.assertIn("OTTER-42", "".join(c.content for c in of(out, TextChunk)))

        asst = [m for m in fake.requests[1]["messages"] if m.get("role") == "assistant"]
        self.assertEqual(len(asst), 1)
        self.assertEqual(asst[0], {
            "role": "assistant", "content": "I'll read the notes.", "reasoning_content": "Need the notes.",
            "tool_calls": [{"id": "read_notes:0", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "notes.txt"}'}}]})
        tool_msgs = [m for m in fake.requests[1]["messages"] if m.get("role") == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tool_msgs], ["read_notes:0"])
        dump = json.dumps(fake.requests)
        self.assertNotIn("_replay", dump)
        self.assertNotIn('"reasoning":', dump)

    async def test_two_tool_rounds_replay_both(self):
        r1 = [delta(reasoning_content="r1"), delta(content="n1"),
              delta(tool_calls=[{"index": 0, "id": "a:0", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "1"}'}}]),
              finish("tool_calls")]
        r2 = [delta(reasoning_content="r2"), delta(content="n2"),
              delta(tool_calls=[{"index": 0, "id": "b:0", "type": "function", "function": {"name": "read_notes", "arguments": '{"path": "2"}'}}]),
              finish("tool_calls")]
        r3 = [delta(content="final"), finish("stop")]
        fake = FakeKimi(ok_stream(*r1), ok_stream(*r2), ok_stream(*r3))
        await self._run(fake, make_handler(fake))
        asst = [m for m in fake.requests[2]["messages"] if m.get("role") == "assistant"]
        self.assertEqual([(m["content"], m["reasoning_content"], m["tool_calls"][0]["id"]) for m in asst],
                         [("n1", "r1", "a:0"), ("n2", "r2", "b:0")])


class TestHistoryFromAnotherProvider(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_round_with_no_reasoning_gets_the_filler(self):
        history = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}],
             "_replay": {"provider": "openai", "model": "gpt", "wire": {"role": "assistant", "content": "NOT KIMI'S"}}},
            {"role": "tool", "tool_call_id": "c1", "content": "body"},
        ]
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), history)
        asst = fake.requests[0]["messages"][1]
        self.assertEqual(asst["reasoning_content"], " ")
        self.assertNotIn("NOT KIMI'S", json.dumps(fake.requests[0]), "another provider's wire is never sent")

    async def test_kimis_own_wire_is_sent_verbatim(self):
        wire = {"role": "assistant", "content": "n", "reasoning_content": "r", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": '{"a":   1}'}}]}
        history = [{"role": "user", "content": "go"},
                   {"role": "assistant", "content": "DIFFERENT", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_notes", "arguments": "{}"}}],
                    "_replay": {"provider": "moonshot", "model": "kimi-k3", "wire": copy.deepcopy(wire)}},
                   {"role": "tool", "tool_call_id": "c1", "content": "body"}]
        fake = FakeKimi(ok_stream(delta(content="ok"), finish()))
        await collect(make_handler(fake), history)
        self.assertEqual(fake.requests[0]["messages"][1], wire)


# --------------------------------------------------------------------------------------------------------
# 4. errors
# --------------------------------------------------------------------------------------------------------

class TestErrors(unittest.IsolatedAsyncioTestCase):
    async def _one_error(self, response, stream=True):
        fake = FakeKimi(response)
        chunks = await collect(make_handler(fake), stream=stream)
        errors = of(chunks, ErrorChunk)
        self.assertEqual(len(errors), 1, chunks)
        return errors[0]

    async def test_status_codes_are_classified_for_the_fallback_chain(self):
        cases = [
            (429, ErrorType.RATE_LIMIT), (401, ErrorType.AUTH), (403, ErrorType.AUTH), (402, ErrorType.AUTH),
            (404, ErrorType.INVALID_MODEL), (400, ErrorType.INVALID_REQUEST), (500, ErrorType.PROVIDER_DOWN),
            (503, ErrorType.PROVIDER_DOWN),
        ]
        for status, want in cases:
            for stream in (True, False):
                err = await self._one_error(error_json(status, "boom"), stream=stream)
                self.assertEqual((err.provider, err.error_type), ("moonshot", want.value), (status, stream))

    async def test_the_rate_limit_message_is_kept(self):
        err = await self._one_error(error_json(429, "request reached organization max RPM: 3, please try again after 1 seconds", "rate_limit_reached_error"))
        self.assertIn("max RPM: 3", err.message)

    async def test_the_key_is_never_echoed(self):
        err = await self._one_error(error_json(401, f"Invalid Authentication {KEY}"))
        self.assertNotIn(KEY, err.message)

    async def test_non_json_error_body(self):
        err = await self._one_error(httpx.Response(502, text="<html>bad gateway</html>"))
        self.assertEqual(err.error_type, ErrorType.PROVIDER_DOWN.value)

    async def test_an_error_inside_the_stream(self):
        fake = FakeKimi(ok_stream(delta(content="partial"), {"error": {"message": "overloaded", "type": "engine_overloaded_error"}}))
        errors = of(await collect(make_handler(fake)), ErrorChunk)
        self.assertEqual(len(errors), 1)
        self.assertIn("overloaded", errors[0].message)

    async def test_an_empty_stream_is_an_error_not_silence(self):
        err = await self._one_error(httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: [DONE]\n\n"))
        self.assertEqual(err.error_type, "provider_down")

    async def test_timeouts_and_connection_failures(self):
        req = httpx.Request("POST", "https://api.moonshot.ai/v1/chat/completions")
        err = await self._one_error(httpx.ReadTimeout("slow", request=req))
        self.assertEqual(err.error_type, "timeout")
        err = await self._one_error(httpx.ConnectError("no route", request=req))
        self.assertEqual(err.error_type, "provider_down")

    async def test_moonshot_api_error_carries_what_the_classifier_reads(self):
        e = MoonshotAPIError("x", status_code=429, type="t", code="c")
        self.assertEqual((e.status_code, e.type, e.code), (429, "t", "c"))
        from core.error_handling import classify_error
        self.assertEqual(classify_error(e), ErrorType.RATE_LIMIT)


# --------------------------------------------------------------------------------------------------------
# 5. wiring and supporting modules
# --------------------------------------------------------------------------------------------------------

class TestWiring(unittest.TestCase):
    def test_moonshot_is_a_native_chat_ready_provider(self):
        from providers import registry
        spec = registry.get_spec("moonshot")
        self.assertTrue(spec.is_native)
        self.assertFalse(spec.via_litellm)
        self.assertTrue(spec.chat_ready)
        self.assertEqual(spec.env_key, "MOONSHOT_API_KEY")
        self.assertIn("moonshot", registry.native_names())
        self.assertNotIn("moonshot", registry.alias_prefixes())

    def test_the_resolver_routes_it_natively_and_keeps_the_bare_model_name(self):
        from core.providers.resolver import resolver
        r = resolver.resolve("moonshot", "kimi-k3")
        self.assertTrue(r.is_native and not r.via_litellm and r.supported and r.chat_ready)
        self.assertEqual(r.prefixed_model, "kimi-k3")

    def test_the_factory_builds_the_native_handler_and_hands_it_the_tools(self):
        from core.factory import HandlerFactory
        from core.tools.user_registry import UserToolRegistry
        registry = UserToolRegistry(default_tools=False, enabled_tools=[])
        handler = HandlerFactory.create_handler("moonshot", {"api_key": "fake", "model": "kimi-k3", "tools": registry})
        self.assertIsInstance(handler, MoonshotHandler)
        self.assertEqual((handler.model, handler.api_key), ("kimi-k3", "fake"))

    def test_cost_still_resolves_through_litellms_price_table(self):
        from core.providers.resolver import resolver
        key = resolver.litellm_key("moonshot", "kimi-k3")
        self.assertEqual(key, "moonshot/kimi-k3")

    def test_reasoning_cannot_be_turned_off_and_offers_kimis_three_levels(self):
        from core.providers.reasoning_support import get_reasoning_support
        s = get_reasoning_support("moonshot", "kimi-k3")
        self.assertEqual((s.levels, s.can_disable), (("low", "high", "xhigh"), False))

    def test_parameter_support_is_max_tokens_only(self):
        from core.providers.param_support import get_param_support
        p = get_param_support("moonshot", "kimi-k3")
        self.assertEqual((p.supports_temperature, p.token_limit_param), (False, "max_tokens"))

    def test_the_replay_policy_sends_reasoning_content_and_the_wire(self):
        from providers.replay import policy_for
        p = policy_for("moonshot")
        self.assertEqual((p.reasoning_field, p.filler, p.use_wire), ("reasoning_content", " ", True))


class TestProviderApi(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import providers.capability.moonshot.provider_api as api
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
        seen = self._serve({"/v1/models": lambda r: httpx.Response(200, json={"data": [
            {"id": "kimi-k3.1-pro", "owned_by": "moonshot", "created": 1700000001},
            {"id": "kimi-k3", "context_length": 1048576}]})})
        models = await self.api.list_models(api_key=KEY)
        self.assertEqual([m.model_id for m in models], ["kimi-k3", "kimi-k3.1-pro"])
        self.assertEqual((models[0].context_window, models[1].created_at), (1048576, "1700000001"))
        self.assertEqual(seen, [("/v1/models", f"Bearer {KEY}")])

    async def test_balance_is_read_from_moonshots_wrapper(self):
        self._serve({"/v1/users/me/balance": lambda r: httpx.Response(200, json={
            "code": 0, "data": {"available_balance": 49.5, "voucher_balance": 46.5, "cash_balance": 3}, "status": True})})
        self.assertEqual(await self.api.get_balance(api_key=KEY), {"available": 49.5, "voucher": 46.5, "cash": 3.0})

    async def test_balance_tolerates_missing_fields(self):
        self._serve({"/v1/users/me/balance": lambda r: httpx.Response(200, json={"data": {"available_balance": 1}})})
        self.assertEqual(await self.api.get_balance(api_key=KEY), {"available": 1.0, "voucher": None, "cash": None})

    async def test_a_rejected_key_is_not_valid_and_the_error_hides_it(self):
        self._serve({"/v1/models": lambda r: httpx.Response(401, json={"error": {"message": f"bad key {KEY}"}})})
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
        self._serve({"/v1/models": lambda r: httpx.Response(200, json={"data": [{"id": "kimi-k3"}]})})
        resolver.invalidate_cache("moonshot")
        models = await resolver.list_models("moonshot", api_key=KEY, live=True)
        resolver.invalidate_cache("moonshot")
        self.assertEqual([m.model_id for m in models], ["kimi-k3"])


if __name__ == "__main__":
    unittest.main()
