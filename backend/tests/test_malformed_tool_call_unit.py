# tests/test_malformed_tool_call_unit.py
"""
TR-12 F2: a tool call whose arguments cannot be read does not end the run.

Seen live on 2026-12-02 (deepseek-flash, plan_execute): the model left a shell command unquoted, the handler raised,
and the raw parser message became the run's answer. Now the call is flagged, not run, and answered with a failed tool
result the model can correct, a limited number of times.

Covered:
  * the parser (utils/tool_normalizer.py);
  * every handler that reads argument strings, streamed and not: it yields a flagged call and no error, and never puts
    unreadable arguments back into the history;
  * the agent loop: recovery, a good call beside a bad one, the limits, the duplicate-call guard, the record, the log,
    and the round trip through the real DeepSeek handler.

Run with:
    pytest tests/test_malformed_tool_call_unit.py -v
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from core.types import (
    AssistantRecordChunk,
    ErrorChunk,
    TextChunk,
    ToolCallChunk,
    ToolExecutionResult,
    ToolExecutionStatus,
    ToolResultChunk,
    UsageChunk,
)
from utils.tool_normalizer import (
    QUOTED_ARGUMENT_CHARS,
    build_tool_call,
    build_tool_calls,
    history_arguments,
    parse_tool_arguments,
)

GOOD = '{"cmd": ["ls"]}'
BAD = '{"cmd": ls -la "C:/x" 2>&1}'          # the shape seen live: the command left unquoted


async def collect(gen):
    return [c async for c in gen]


def of(chunks, cls):
    return [c for c in chunks if isinstance(c, cls)]


# --------------------------------------------------------------------------------------------------------
# 1. the parser
# --------------------------------------------------------------------------------------------------------

class TestParser(unittest.TestCase):

    def test_usable_arguments(self):
        for raw, expected in ((GOOD, {"cmd": ["ls"]}), ({"a": 1}, {"a": 1}), ("{}", {}), (' {"a": null} ', {"a": None})):
            with self.subTest(raw=raw):
                self.assertEqual(parse_tool_arguments(raw), (expected, None))

    def test_no_arguments_at_all_is_a_call_without_arguments(self):
        for raw in (None, "", "   \n", "null", "[]"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_tool_arguments(raw), ({}, None))

    def test_unreadable_arguments_are_reported_not_raised_and_not_repaired(self):
        for raw in (BAD, '{"a": 1,}', '```json\n{"a": 1}\n```', '{"a": "cut', "{'a': 1}", "[" * 100_000):
            with self.subTest(raw=raw[:40]):
                arguments, error = parse_tool_arguments(raw)
                self.assertEqual(arguments, {})
                self.assertIn("not valid JSON", error)

    def test_valid_json_that_is_not_an_object_is_an_error(self):
        for raw in ('["ls"]', '"ls"', "42", "true", "0"):
            with self.subTest(raw=raw):
                arguments, error = parse_tool_arguments(raw)
                self.assertEqual(arguments, {})
                self.assertIn("not a JSON object", error)
        self.assertIn("type list", parse_tool_arguments(["ls"])[1])

    def test_a_good_call_carries_no_flag(self):
        chunk = build_tool_call("c1", "shell", GOOD, "tool_calls")
        self.assertEqual((chunk.call_id, chunk.tool_name, chunk.arguments), ("c1", "shell", {"cmd": ["ls"]}))
        self.assertIsNone(chunk.argument_error)
        self.assertIsNone(chunk.raw_arguments)

    def test_a_bad_call_is_flagged_and_what_was_sent_is_kept_clipped(self):
        raw = '{"content": ' + "x" * 5000
        chunk = build_tool_call("c1", "write_file", raw)
        self.assertEqual(chunk.arguments, {})
        self.assertIn("not valid JSON", chunk.argument_error)
        self.assertNotIn("cut off", chunk.argument_error)
        self.assertEqual(chunk.raw_arguments, raw[:QUOTED_ARGUMENT_CHARS])

    def test_a_reply_cut_off_at_the_token_limit_says_so(self):
        for reason in ("length", "max_tokens", "incomplete"):
            with self.subTest(reason=reason):
                self.assertIn("cut off", build_tool_call("c", "t", '{"a": "', reason).argument_error)
        for reason in ("tool_calls", "stop", None):
            with self.subTest(reason=reason):
                self.assertNotIn("cut off", build_tool_call("c", "t", '{"a": "', reason).argument_error)

    def test_arguments_that_never_arrived_on_a_cut_off_reply_are_not_no_arguments(self):
        """Without this the tool would run with its defaults."""
        for raw in ("", "  ", None):
            for reason in ("length", "max_tokens", "incomplete"):
                with self.subTest(raw=raw, reason=reason):
                    chunk = build_tool_call("c", "t", raw, reason)
                    self.assertIn("missing or incomplete", chunk.argument_error)
                    self.assertIn("cut off", chunk.argument_error)
                    self.assertEqual((chunk.arguments, chunk.raw_arguments), ({}, ""))
            self.assertIsNone(build_tool_call("c", "t", raw, "tool_calls").argument_error)
        self.assertIsNone(build_tool_call("c", "t", "{}", "length").argument_error)     # complete: it did arrive

    def test_only_the_last_call_of_a_reply_can_be_the_cut_one(self):
        first, second = build_tool_calls([("a", "t", ""), ("b", "t", "")], "length")
        self.assertIsNone(first.argument_error)
        self.assertIn("cut off", second.argument_error)
        self.assertEqual(build_tool_calls([], "length"), [])

    def test_what_goes_back_into_the_history(self):
        self.assertEqual(history_arguments(GOOD), GOOD)                     # verbatim
        for raw in (BAD, "", None, "null", "[]", '["ls"]', {"a": 1}):
            with self.subTest(raw=raw):
                self.assertEqual(history_arguments(raw), "{}")


# --------------------------------------------------------------------------------------------------------
# 2. the handlers
# --------------------------------------------------------------------------------------------------------

class _Stream:
    def __init__(self, events):
        self._events = list(events)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for e in self._events:
                yield e
        return gen()


def _chat_stream(*args_strings, finish="tool_calls"):
    """An OpenAI-SDK shaped stream with one tool call per argument string."""
    def chunk(finish=None, **delta):
        fields = {"content": None, "tool_calls": None, "reasoning": None, "reasoning_content": None, "role": None, **delta}
        return NS(choices=[NS(delta=NS(**fields), finish_reason=finish)], usage=None)

    events = [chunk(tool_calls=[NS(index=i, id=f"c{i}", function=NS(name="shell", arguments=a))])
              for i, a in enumerate(args_strings)]
    return _Stream(events + [chunk(finish=finish)])


def _chat_response(*args_strings, finish="tool_calls"):
    calls = [NS(id=f"c{i}", function=NS(name="shell", arguments=a)) for i, a in enumerate(args_strings)]
    message = NS(content=None, tool_calls=calls, reasoning=None, reasoning_content=None)
    return NS(choices=[NS(message=message, finish_reason=finish)], usage=None)


def _client(reply):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=reply)
    return client


async def _run(handler, stream):
    return await collect(handler.create_message("", [{"role": "user", "content": "go"}], stream=stream))


async def _groq(reply, stream):
    from providers.handlers.groq_handler import GroqHandler
    handler = GroqHandler({"api_key": "k", "model": "llama-3.3-70b-versatile"})
    handler.client = _client(reply)
    return await _run(handler, stream)


async def _openai_chat(reply, stream):
    from providers.handlers.openai_handler import OpenAIHandler
    handler = OpenAIHandler({"api_key": "k", "model": "gpt-5", "openai_api": "chat"})
    handler.client = _client(reply)
    return await _run(handler, stream)


async def _litellm(reply, stream):
    from providers.handlers.litellm_handler import LiteLLMHandler
    handler = LiteLLMHandler({"api_key": "k", "model": "some/model"})
    with patch("providers.handlers.litellm_handler.litellm.acompletion", new=AsyncMock(return_value=reply)):
        return await _run(handler, stream)


async def _ollama_cloud(reply, stream):
    from providers.handlers.ollama_cloud_handler import OllamaCloudHandler
    handler = OllamaCloudHandler({"api_key": "k", "model": "gpt-oss:120b"})
    with patch.object(handler, "_get_client", return_value=_client(reply)):
        return await _run(handler, stream)


SDK_HANDLERS = {"groq": _groq, "openai_chat": _openai_chat, "litellm": _litellm, "ollama_cloud": _ollama_cloud}


class _HandlerAssertions(unittest.IsolatedAsyncioTestCase):

    def assert_one_good_one_flagged(self, chunks):
        self.assertEqual(of(chunks, ErrorChunk), [], chunks)
        good, bad = of(chunks, ToolCallChunk)
        self.assertEqual((good.arguments, good.argument_error), ({"cmd": ["ls"]}, None))
        self.assertEqual((bad.arguments, bad.raw_arguments), ({}, BAD))
        self.assertIn("not valid JSON", bad.argument_error)


class TestSdkShapedHandlers(_HandlerAssertions):

    async def test_streamed(self):
        for name, run in SDK_HANDLERS.items():
            with self.subTest(handler=name):
                self.assert_one_good_one_flagged(await run(_chat_stream(GOOD, BAD), True))

    async def test_not_streamed(self):
        for name, run in SDK_HANDLERS.items():
            with self.subTest(handler=name):
                self.assert_one_good_one_flagged(await run(_chat_response(GOOD, BAD), False))

    async def test_a_cut_off_stream_does_not_drop_its_calls(self):
        for name, run in SDK_HANDLERS.items():
            with self.subTest(handler=name):
                chunks = await run(_chat_stream(GOOD, '{"cmd": ["py', finish="length"), True)
                self.assertEqual(of(chunks, ErrorChunk), [], chunks)      # Groq took this for a full context
                good, cut = of(chunks, ToolCallChunk)
                self.assertEqual((good.arguments, good.argument_error), ({"cmd": ["ls"]}, None))
                self.assertIn("cut off", cut.argument_error)

    async def test_cut_off_before_any_argument_arrived(self):
        for name, run in SDK_HANDLERS.items():
            for streamed, reply in ((True, _chat_stream("", finish="length")), (False, _chat_response("", finish="length"))):
                with self.subTest(handler=name, streamed=streamed):
                    call = of(await run(reply, streamed), ToolCallChunk)[0]
                    self.assertIn("missing or incomplete", call.argument_error)

    async def test_groq_says_when_it_refused_a_call_and_which_tool_was_not_loaded(self):
        from providers.handlers.groq_handler import GroqHandler
        cases = (
            ("tool call validation failed: attempted to call tool 'shell' which was not in request.tools", "shell"),
            ("{'message': \'attempted to call tool \\'git.log\\' which was not in request.tools, tool call validation failed\'}", "git.log"),
            ("Failed to call a function. Please adjust your prompt.", None),
            ("Failed to parse tool call arguments as JSON", None),
        )
        for text, tool in cases:
            with self.subTest(text=text[:40]):
                handler = GroqHandler({"api_key": "k", "model": "m", "provider_tools": [{"type": "function"}]})
                handler.client = MagicMock()
                handler.client.chat.completions.create = AsyncMock(side_effect=RuntimeError(text))
                error = of(await _run(handler, True), ErrorChunk)[0]
                self.assertEqual((error.error_type, error.details["tool_not_loaded"]), ("tool_call_failed", tool))
                self.assertIn("'m' could not make a tool call", error.message)
                self.assertNotIn("gpt-oss", error.message)

    async def test_not_streamed_and_cut_off(self):
        for name, run in SDK_HANDLERS.items():
            with self.subTest(handler=name):
                chunks = await run(_chat_response('{"cmd": ["py', finish="length"), False)
                self.assertIn("cut off", of(chunks, ToolCallChunk)[0].argument_error)

    async def test_groq_context_overflow_is_an_error_chunk_not_a_type_error(self):
        """The branch built ErrorChunk(error=...), a field that does not exist."""
        fields = dict(content="", tool_calls=None, reasoning=None, role=None)
        reply = _Stream([NS(choices=[NS(delta=NS(**fields), finish_reason="length")], usage=None)])
        error = of(await _groq(reply, True), ErrorChunk)[0]
        self.assertIn("context is too large", error.message)
        self.assertEqual((error.provider, error.error_type), ("groq", "context_length_exceeded"))


class TestOpenAIResponses(_HandlerAssertions):

    async def run_responses(self, *args_strings, incomplete=None):
        from providers.handlers.openai_handler import OpenAIHandler
        handler = OpenAIHandler({"api_key": "k", "model": "gpt-5", "openai_api": "responses"})
        items = [{"type": "function_call", "id": f"fc_{i}", "call_id": f"c{i}", "name": "shell", "arguments": a}
                 for i, a in enumerate(args_strings)]
        handler.client = MagicMock()
        handler.client.responses.create = AsyncMock(
            return_value=NS(output=items, usage=None, incomplete_details=incomplete, error=None))
        return await _run(handler, False)

    async def test_flagged_and_replayed_as_empty_arguments(self):
        chunks = await self.run_responses(GOOD, BAD)
        self.assert_one_good_one_flagged(chunks)
        wire = of(chunks, AssistantRecordChunk)[0].wire["output"]
        self.assertEqual([i["arguments"] for i in wire], [GOOD, "{}"])

    async def test_cut_off_before_any_argument_arrived(self):
        chunks = await self.run_responses("", incomplete=NS(reason="max_output_tokens"))
        self.assertIn("missing or incomplete", of(chunks, ToolCallChunk)[0].argument_error)

    async def test_cut_off(self):
        chunks = await self.run_responses('{"cmd": ["py', incomplete=NS(reason="max_output_tokens"))
        self.assertIn("cut off", of(chunks, ToolCallChunk)[0].argument_error)


def _sse(*args_strings, finish="tool_calls"):
    events = [{"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": i, "id": f"c{i}", "function": {"name": "shell", "arguments": a}}]}}]} for i, a in enumerate(args_strings)]
    events.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    events.append({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}})
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def _text_sse(text):
    events = [{"choices": [{"index": 0, "delta": {"content": text}}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def _http_handler(provider, replies, requests):
    from providers.handlers.deepseek_handler import DeepSeekHandler
    from providers.handlers.moonshot_handler import MoonshotHandler
    cls, model = {"deepseek": (DeepSeekHandler, "deepseek-flash"), "moonshot": (MoonshotHandler, "kimi-k3")}[provider]
    queue = list(replies)

    def respond(request):
        requests.append(json.loads(request.content.decode()))
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return cls({"api_key": "sk-test", "model": model, "_transport": httpx.MockTransport(respond)})


class TestPlainHttpHandlers(_HandlerAssertions):

    async def test_streamed_deepseek_and_kimi(self):
        for provider in ("deepseek", "moonshot"):
            with self.subTest(provider=provider):
                chunks = await _run(_http_handler(provider, [_sse(GOOD, BAD)], []), True)
                self.assert_one_good_one_flagged(chunks)
                self.assertEqual(len(of(chunks, UsageChunk)), 1)           # the call's usage is no longer lost
                wire = of(chunks, AssistantRecordChunk)[0].wire
                self.assertEqual([c["function"]["arguments"] for c in wire["tool_calls"]], [GOOD, "{}"])

    async def test_not_streamed_and_cut_off(self):
        body = {"choices": [{"finish_reason": "length", "message": {"content": None, "tool_calls": [
            {"id": "c0", "function": {"name": "shell", "arguments": '{"cmd": ["py'}}]}}]}
        chunks = await _run(_http_handler("deepseek", [httpx.Response(200, json=body)], []), False)
        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertIn("cut off", of(chunks, ToolCallChunk)[0].argument_error)


class TestPlainHttpCutOff(unittest.IsolatedAsyncioTestCase):

    async def test_cut_off_before_any_argument_arrived(self):
        for provider in ("deepseek", "moonshot"):
            with self.subTest(provider=provider):
                chunks = await _run(_http_handler(provider, [_sse("", finish="length")], []), True)
                self.assertIn("missing or incomplete", of(chunks, ToolCallChunk)[0].argument_error)


class TestAnthropic(unittest.IsolatedAsyncioTestCase):
    """It used to swap unreadable arguments for {} and run the tool with nothing."""

    async def stream(self, *json_parts_per_call, stop_reason="tool_use", then_text=False, finished=True):
        from providers.handlers.anthropic_handler import AnthropicHandler
        events = [NS(type="message_start", message=NS(usage=NS(
            input_tokens=11, cache_read_input_tokens=0, cache_creation_input_tokens=0)))]
        # a signed thinking block first: only then does the handler keep a replay record of the reply
        events += [NS(type="content_block_start", index=0, content_block=NS(type="thinking", thinking="", signature="")),
                   NS(type="content_block_delta", index=0, delta=NS(type="thinking_delta", thinking="list them")),
                   NS(type="content_block_delta", index=0, delta=NS(type="signature_delta", signature="sig")),
                   NS(type="content_block_stop", index=0)]
        for i, parts in enumerate(json_parts_per_call, start=1):
            events.append(NS(type="content_block_start", index=i,
                             content_block=NS(type="tool_use", id=f"toolu_{i}", name="shell", input={})))
            events += [NS(type="content_block_delta", index=i, delta=NS(type="input_json_delta", partial_json=p))
                       for p in parts]
            events.append(NS(type="content_block_stop", index=i))
        if then_text:
            events += [NS(type="content_block_start", index=9, content_block=NS(type="text", text="")),
                       NS(type="content_block_delta", index=9, delta=NS(type="text_delta", text="and then")),
                       NS(type="content_block_stop", index=9)]
        if finished:
            events += [NS(type="message_delta", delta=NS(stop_reason=stop_reason), usage=NS(output_tokens=7)),
                       NS(type="message_stop")]
        client = MagicMock()
        client.messages.stream = MagicMock(return_value=_Stream(events))
        client.beta.messages.stream = client.messages.stream
        handler = AnthropicHandler({"api_key": "k", "model": "claude-sonnet-4-6", "provider_tools": [], "tool_classes": {}})
        with patch.object(handler, "_get_client", return_value=client):
            return await _run(handler, True)

    async def test_flagged_instead_of_silently_empty(self):
        chunks = await self.stream(['{"cmd": ', '["ls"]}'], ['{"cmd": ', "ls}"], [])
        self.assertEqual(of(chunks, ErrorChunk), [], chunks)
        good, bad, none = of(chunks, ToolCallChunk)
        self.assertEqual((good.arguments, good.argument_error), ({"cmd": ["ls"]}, None))
        self.assertIn("not valid JSON", bad.argument_error)
        self.assertEqual(bad.raw_arguments, '{"cmd": ls}')
        self.assertEqual((none.arguments, none.argument_error), ({}, None))     # no input at all is not a mistake
        wire = of(chunks, AssistantRecordChunk)[0].wire
        self.assertEqual([b["input"] for b in wire["content"] if b["type"] == "tool_use"], [{"cmd": ["ls"]}, {}, {}])


    async def test_a_cut_off_stream_says_so(self):
        chunks = await self.stream(['{"cmd": ["ls"]}'], ['{"cmd": ["py'], stop_reason="max_tokens")
        good, cut = of(chunks, ToolCallChunk)
        self.assertIsNone(good.argument_error)
        self.assertIn("cut off", cut.argument_error)
        kinds = [type(c).__name__ for c in chunks]
        self.assertLess(kinds.index("ToolCallChunk"), kinds.index("TextChunk"))          # calls, then the finish marker

    async def test_cut_off_before_any_input_arrived(self):
        chunks = await self.stream([], stop_reason="max_tokens")
        self.assertIn("missing or incomplete", of(chunks, ToolCallChunk)[0].argument_error)

    async def test_a_finished_call_without_input_followed_by_cut_off_text_runs(self):
        chunks = await self.stream([], stop_reason="max_tokens", then_text=True)
        self.assertIsNone(of(chunks, ToolCallChunk)[0].argument_error)

    async def test_a_stream_without_a_stop_reason_keeps_its_calls(self):
        chunks = await self.stream(['{"cmd": ["ls"]}'], finished=False)
        self.assertEqual([c.arguments for c in of(chunks, ToolCallChunk)], [{"cmd": ["ls"]}])

    async def test_not_streamed_the_cut_block_is_not_run_nor_replayed(self):
        from providers.handlers.anthropic_handler import AnthropicHandler
        blocks = [NS(type="thinking", thinking="t", signature="s"),
                  NS(type="tool_use", id="a", name="shell", input={"cmd": ["ls"]}),
                  NS(type="tool_use", id="b", name="write_file", input={"path": "x", "content": "half of"})]
        for stop_reason, flagged in (("max_tokens", True), ("tool_use", False)):
            with self.subTest(stop_reason=stop_reason):
                client = MagicMock()
                client.messages.create = AsyncMock(return_value=NS(
                    content=blocks, stop_reason=stop_reason, usage=NS(input_tokens=1, output_tokens=1)))
                client.beta.messages.create = client.messages.create
                handler = AnthropicHandler({"api_key": "k", "model": "claude-sonnet-4-6", "provider_tools": [], "tool_classes": {}})
                with patch.object(handler, "_get_client", return_value=client), \
                     patch("providers.handlers.anthropic_handler._response_block_dict", side_effect=lambda b: dict(vars(b))):
                    chunks = await _run(handler, False)
                first, last = of(chunks, ToolCallChunk)
                self.assertIsNone(first.argument_error)
                self.assertEqual(last.argument_error is not None, flagged)
                wire = of(chunks, AssistantRecordChunk)[0].wire["content"]
                self.assertEqual(wire[-1]["input"], {} if flagged else {"path": "x", "content": "half of"})


# --------------------------------------------------------------------------------------------------------
# 3. the agent loop
# --------------------------------------------------------------------------------------------------------

def _reply(*calls):
    """One model reply holding these ``(call_id, arguments string)`` tool calls."""
    async def gen(*_a, **_kw):
        for call_id, raw in calls:
            yield build_tool_call(call_id, "shell", raw)
    return gen


def _answer(text="done"):
    async def gen(*_a, **_kw):
        yield TextChunk(content=text)
    return gen


def _script(*replies):
    state = {"n": 0, "messages": []}

    def create_message(*args, **kwargs):
        state["messages"].append([dict(m) for m in kwargs["messages"]])
        reply = replies[min(state["n"], len(replies) - 1)]
        state["n"] += 1
        return reply(*args, **kwargs)

    return create_message, state


def _agent(handler, **kwargs):
    from core.agent_engine import AgentEngine
    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
        status=ToolExecutionStatus.SUCCESS, output={"stdout": "ok"}, metadata=None))
    with patch("core.agent_engine.create_provider_handler", return_value=handler):
        agent = AgentEngine(provider="p", api_key="k", model="m", reasoning=None, dispatcher=dispatcher, **kwargs)
    return agent, dispatcher


def _scripted(*replies, authority=None, **kwargs):
    handler = MagicMock()
    handler.tool_classes = {"shell": NS(authority=authority)} if authority else {}
    handler.create_message, state = _script(*replies)
    agent, dispatcher = _agent(handler, **kwargs)
    return agent, dispatcher, state


async def _call(agent):
    return await collect(agent.call([{"role": "user", "content": "go"}]))


def _bad(n):
    return _reply((f"bad{n}", BAD))


def _good(n):
    return _reply((f"good{n}", json.dumps({"cmd": ["echo", str(n)]})))     # distinct: not a duplicate call


class TestTheLoop(unittest.IsolatedAsyncioTestCase):

    async def test_the_model_is_told_and_can_correct_its_call(self):
        agent, dispatcher, state = _scripted(_bad(1), _good(1), _answer())
        chunks = await _call(agent)

        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertEqual(of(chunks, TextChunk)[-1].content, "done")
        self.assertEqual(dispatcher.execute_tool.await_count, 1)                # only the corrected call ran
        self.assertEqual(dispatcher.execute_tool.await_args.kwargs["arguments"], {"cmd": ["echo", "1"]})

        first = of(chunks, ToolResultChunk)[0]
        self.assertEqual((first.call_id, first.result["ok"], first.result["error"]["type"]),
                         ("bad1", False, "invalid_arguments"))

        *_, assistant, tool = state["messages"][1]
        self.assertEqual(assistant["tool_calls"][0]["function"], {"name": "shell", "arguments": "{}"})
        self.assertEqual((tool["role"], tool["tool_call_id"]), ("tool", "bad1"))
        for expected in ("not run", "'shell'", "not valid JSON", "ls -la", "Send the call again"):
            self.assertIn(expected, tool["content"])

    async def test_a_good_call_beside_a_bad_one_runs_and_the_results_keep_their_order(self):
        agent, dispatcher, state = _scripted(_reply(("g", GOOD), ("b", BAD)), _answer())
        chunks = await _call(agent)
        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertEqual(dispatcher.execute_tool.await_count, 1)
        self.assertEqual([(r.call_id, r.result["ok"]) for r in of(chunks, ToolResultChunk)], [("g", True), ("b", False)])
        self.assertEqual([m["tool_call_id"] for m in state["messages"][1] if m["role"] == "tool"], ["g", "b"])

    def test_the_limits_are_settings_with_one_correction_in_a_row_by_default(self):
        from pathlib import Path
        from config import settings
        example = (Path(__file__).resolve().parent.parent / "eva.env.example").read_text(encoding="utf-8")
        for name, default in (("MALFORMED_TOOL_CALL_MAX_CONSECUTIVE", 1), ("MALFORMED_TOOL_CALL_MAX_TOTAL", 5),
                              ("PEV_MAX_CONSECUTIVE_STEP_ERRORS", 2)):
            with self.subTest(name=name):
                self.assertEqual(getattr(settings, name), default)
                self.assertIn(f"# {name}={default}", example)

    async def test_the_second_in_a_row_ends_the_loop_with_every_call_answered(self):
        sink = MagicMock(model_call=AsyncMock(), tool_results=AsyncMock())
        agent, dispatcher, state = _scripted(_bad(1), _bad(2), _answer(), record_sink=sink)
        chunks = await _call(agent)

        error = of(chunks, ErrorChunk)[0]
        self.assertEqual((error.error_type, error.details), ("invalid_tool_arguments", {"tool_name": "shell", "count": 2}))
        self.assertIs(chunks[-1], error)
        self.assertEqual(state["n"], 2)                                          # no further model call
        self.assertEqual(dispatcher.execute_tool.await_count, 0)
        self.assertEqual(len(of(chunks, ToolResultChunk)), 2)
        self.assertEqual(sink.tool_results.await_count, 2)                       # the record is complete

    async def test_the_setting_raises_the_limit(self):
        with patch("core.agent_engine.MALFORMED_TOOL_CALL_MAX_CONSECUTIVE", 2):
            agent, _, state = _scripted(_bad(1), _bad(2), _answer())
            self.assertEqual(of(await _call(agent), ErrorChunk), [])
        self.assertEqual(state["n"], 3)

    async def test_a_good_reply_resets_the_streak_but_not_the_total(self):
        replies = [r for n in range(1, 6) for r in (_bad(n), _good(n))] + [_bad(6), _answer()]
        agent, dispatcher, state = _scripted(*replies)
        chunks = await _call(agent)
        error = of(chunks, ErrorChunk)[0]
        self.assertEqual((error.error_type, error.details["count"]), ("invalid_tool_arguments", 6))
        self.assertEqual(state["n"], 11)
        self.assertEqual(dispatcher.execute_tool.await_count, 5)

    async def test_several_bad_calls_in_one_reply_count_once(self):
        agent, _, _ = _scripted(_reply(("a", BAD), ("b", BAD), ("c", BAD)), _answer())
        self.assertEqual(of(await _call(agent), ErrorChunk), [])

    async def test_each_run_of_the_loop_has_its_own_limit(self):
        agent, _, _ = _scripted(_bad(1), _answer(), _bad(2), _answer())
        self.assertEqual(of(await _call(agent), ErrorChunk), [])
        self.assertEqual(of(await _call(agent), ErrorChunk), [])

    async def test_two_bad_calls_are_not_a_duplicate_even_for_a_destructive_tool(self):
        from core.tools.base import ToolAuthority
        agent, dispatcher, _ = _scripted(_reply(("a", BAD), ("b", BAD)), _good(1), _answer(),
                                         authority=ToolAuthority.DESTRUCTIVE)
        chunks = await _call(agent)
        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertEqual(dispatcher.execute_tool.await_count, 1)

    async def test_a_bad_call_between_two_identical_calls_does_not_hide_the_repeat(self):
        from core.tools.base import ToolAuthority
        agent, dispatcher, _ = _scripted(_good(1), _bad(1), _good(1), _answer(), authority=ToolAuthority.DESTRUCTIVE)
        chunks = await _call(agent)
        self.assertEqual(of(chunks, ErrorChunk)[0].error_type, "duplicate_tool_call")
        self.assertEqual(dispatcher.execute_tool.await_count, 1)

    async def test_the_log_names_the_tool_but_never_the_arguments(self):
        agent, _, _ = _scripted(_reply(("b", '{"token": s3cr3t-value}')), _answer())
        with self.assertLogs("core.agent_engine", level="WARNING") as logs:
            await _call(agent)
        record = next(r for r in logs.records if "unreadable arguments" in r.getMessage())
        self.assertEqual((record.levelname, record.tool_name), ("WARNING", "shell"))
        self.assertNotIn("s3cr3t", str(record.__dict__))


def _refused(tool=None):
    """The provider refuses the model's tool call (Groq's HTTP 400), as the handler reports it."""
    async def gen(*_a, **_kw):
        yield ErrorChunk(message="could not make a tool call", provider="groq", error_type="tool_call_failed",
                         details={"raw_error": "Failed to call a function", "model": "m", "tool_not_loaded": tool})
    return gen


class TestRefusedByTheProvider(unittest.IsolatedAsyncioTestCase):

    async def test_it_is_retried_with_a_note_and_the_user_sees_no_error(self):
        agent, _, state = _scripted(_refused(), _answer())
        chunks = await _call(agent)
        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertEqual(of(chunks, TextChunk)[-1].content, "done")
        note = state["messages"][1][-1]
        self.assertEqual(note["role"], "user")
        for expected in ("Automatic note, not from the user", "Failed to call a function", "Send the call again"):
            self.assertIn(expected, note["content"])

    async def test_refused_every_time_stops_after_one_retry(self):
        agent, _, state = _scripted(_refused())                      # the script repeats its last reply for ever
        chunks = await _call(agent)
        self.assertEqual([c.error_type for c in of(chunks, ErrorChunk)], ["tool_call_failed"])
        self.assertEqual(state["n"], 2)

    async def test_refusals_and_bad_arguments_share_one_streak(self):
        agent, _, state = _scripted(_refused(), _bad(1), _answer())
        chunks = await _call(agent)
        self.assertEqual(of(chunks, ErrorChunk)[0].error_type, "invalid_tool_arguments")
        self.assertEqual(state["n"], 2)

    async def test_the_total_limit_holds_for_refusals(self):
        replies = [r for n in range(1, 6) for r in (_refused(), _good(n))] + [_refused(), _answer()]
        agent, _, state = _scripted(*replies)
        chunks = await _call(agent)
        self.assertEqual([c.error_type for c in of(chunks, ErrorChunk)], ["tool_call_failed"])
        self.assertEqual(state["n"], 11)

    async def test_each_retry_uses_a_tool_step_so_a_high_limit_still_cannot_loop(self):
        with patch("core.agent_engine.MALFORMED_TOOL_CALL_MAX_CONSECUTIVE", 1000), \
             patch("core.agent_engine.MALFORMED_TOOL_CALL_MAX_TOTAL", 1000):
            agent, _, state = _scripted(_refused(), max_steps=3)
            chunks = await _call(agent)
        self.assertEqual([c.error_type for c in of(chunks, ErrorChunk)], ["tool_call_failed"])
        self.assertEqual(state["n"], 4)

    async def test_other_errors_are_not_retried(self):
        async def down(*_a, **_kw):
            yield ErrorChunk(message="bad request", error_type="invalid_request")
        agent, _, state = _scripted(down, _answer())
        self.assertEqual(len(of(await _call(agent), ErrorChunk)), 1)
        self.assertEqual(state["n"], 1)

    async def test_a_tool_called_before_it_was_loaded_is_loaded(self):
        tools = MagicMock()
        tools.promote.return_value = True
        tools.get_active_tool_classes.return_value = {}
        agent, _, state = _scripted(_refused("shell"), _answer(), tools=tools, progressive=True)
        self.assertEqual(of(await _call(agent), ErrorChunk), [])
        tools.promote.assert_called_once_with("shell")
        self.assertIn("'shell' did not run because the tool was not loaded yet", state["messages"][1][-1]["content"])

    async def test_an_unknown_tool_name_gets_the_general_note(self):
        tools = MagicMock()
        tools.promote.return_value = False
        tools.get_active_tool_classes.return_value = {}
        agent, _, state = _scripted(_refused("nope"), _answer(), tools=tools, progressive=True)
        await _call(agent)
        self.assertIn("The provider refused your last tool call", state["messages"][1][-1]["content"])


class TestRoundTripThroughDeepSeek(unittest.IsolatedAsyncioTestCase):
    """The live failure, replayed against a fake of the API: the run now recovers."""

    async def test_the_run_recovers(self):
        requests = []
        handler = _http_handler("deepseek", [_sse(BAD), _sse(GOOD), _text_sse("two files")], requests)
        agent, dispatcher = _agent(handler)
        chunks = await _call(agent)

        self.assertEqual(of(chunks, ErrorChunk), [])
        self.assertEqual("".join(c.content for c in of(chunks, TextChunk)), "two files")
        self.assertEqual(dispatcher.execute_tool.await_count, 1)
        self.assertEqual(len(requests), 3)

        *_, assistant, tool = requests[1]["messages"]
        self.assertEqual(assistant["tool_calls"][0]["function"]["arguments"], "{}")
        self.assertEqual((tool["role"], tool["tool_call_id"]), ("tool", "c0"))
        self.assertIn("ls -la", tool["content"])
        for request in requests[1:]:
            for message in request["messages"]:
                for call in message.get("tool_calls") or []:
                    json.loads(call["function"]["arguments"])                   # nothing unreadable is ever sent back


if __name__ == "__main__":
    unittest.main()
