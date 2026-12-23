"""
TR-03: the OpenAI handler on the Responses API.

No OpenAI account was available when this was built, so nothing here talks to OpenAI. What is pinned is everything EVA controls: the
request EVA builds (checked against the documented Responses API shape), the history conversion (so a private key never reaches the
provider and a reasoning item travels with the item it belongs to), the parsing of the documented stream events into EVA's chunks,
the replay record, error handling, and the switch back to chat completions. What a live run still has to confirm is listed in
the TR-03 summary note.

The fake SDK client returns the documented event shapes (response.output_text.delta, response.output_item.done,
response.completed with the output items and usage, response.failed, error).
"""
from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from core.types import (
    AssistantRecordChunk, ErrorChunk, ReasoningChunk, TextChunk, ToolCallChunk, UsageChunk,
)
from providers import openai_responses as rsp


# ---------------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------------

class _Stream:
    """What ``client.responses.create(stream=True)`` returns: an async context manager that is an async iterator of events."""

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


def _usage(inp=100, out=20, cached=64, reasoning=7):
    return NS(input_tokens=inp, output_tokens=out, total_tokens=inp + out,
              input_tokens_details=NS(cached_tokens=cached), output_tokens_details=NS(reasoning_tokens=reasoning))


def _response(output, usage=None, incomplete=None, error=None):
    return NS(output=output, usage=usage if usage is not None else _usage(), incomplete_details=incomplete, error=error)


def _msg_item(text):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def _reasoning_item(summary="thinking it over", enc="ENC123"):
    item = {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": summary}]}
    if enc:
        item["encrypted_content"] = enc
    return item


def _call_item(name="read_file", args='{"path": "a.txt"}', call_id="call_abc"):
    return {"type": "function_call", "id": "fc_1", "call_id": call_id, "name": name, "arguments": args, "status": "completed"}


def _completed(output, **kw):
    return NS(type="response.completed", response=_response(output, **kw))


def _handler(**config):
    from providers.handlers.openai_handler import OpenAIHandler
    with patch("providers.handlers.openai_handler.AsyncOpenAI"):
        h = OpenAIHandler({"api_key": "fake", "model": "gpt-5", **config})
    h.client = MagicMock()
    return h


async def _collect(gen):
    return [c async for c in gen]


TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read a file",
                                           "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]


def _sent(h):
    return h.client.responses.create.await_args.kwargs


# ---------------------------------------------------------------------------------------------------------------------
# 1. the history conversion
# ---------------------------------------------------------------------------------------------------------------------

class TestConvertMessages(unittest.TestCase):

    def test_plain_turns(self):
        items = rsp.convert_messages([
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
        ])
        self.assertEqual(items, [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"},
                                 {"role": "assistant", "content": "hi there"}])

    def test_a_tool_round_in_the_portable_form(self):
        history = [
            {"role": "user", "content": "read it"},
            {"role": "assistant", "content": "on it", "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "file text"},
        ]
        items = rsp.convert_messages(history)
        self.assertEqual(items[1], {"role": "assistant", "content": "on it"})
        self.assertEqual(items[2], {"type": "function_call", "call_id": "call_1", "name": "read_file", "arguments": '{"path": "a.txt"}'})
        self.assertEqual(items[3], {"type": "function_call_output", "call_id": "call_1", "output": "file text"})
        self.assertNotIn("id", items[2])                   # no item id: nothing for the API to look up (store is off)

    def test_arguments_given_as_a_dict_become_a_json_string(self):
        items = rsp.convert_messages([{"role": "assistant", "content": None, "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "t", "arguments": {"a": 1}}}]}])
        self.assertEqual(json.loads(items[0]["arguments"]), {"a": 1})
        self.assertEqual(items[0]["type"], "function_call")

    def test_the_recorded_output_items_are_replayed_verbatim_for_the_same_provider_and_model(self):
        output = [_reasoning_item(), _call_item()]
        history = [
            {"role": "user", "content": "read it"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_abc", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}],
             "reasoning": "private text", "_replay": {"provider": "openai", "model": "gpt-5", "wire": {"output": output}}},
            {"role": "tool", "tool_call_id": "call_abc", "content": "file text"},
        ]
        items = rsp.convert_messages(history, model="gpt-5")
        self.assertEqual(items[1:3], output)                                   # the model's own items, in order
        self.assertEqual(items[3], {"type": "function_call_output", "call_id": "call_abc", "output": "file text"})
        self.assertEqual(len(items), 4)                                        # the portable tool_calls were not added a second time
        items[1]["encrypted_content"] = "changed"
        self.assertEqual(output[0]["encrypted_content"], "ENC123")             # a copy: the record is never changed

    def test_a_record_from_another_provider_or_another_model_is_not_replayed(self):
        def history(provider, model):
            return [{"role": "assistant", "content": "x", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}],
                "_replay": {"provider": provider, "model": model, "wire": {"output": [_reasoning_item(), _call_item()]}}}]
        for provider, model in (("anthropic", "gpt-5"), ("openai", "gpt-4o"), ("deepseek", "")):
            with self.subTest(provider=provider, model=model):
                items = rsp.convert_messages(history(provider, model), model="gpt-5")
                self.assertEqual([i.get("type") or i["role"] for i in items], ["assistant", "function_call"])   # the portable form
                self.assertNotIn("encrypted_content", json.dumps(items))

    def test_a_malformed_record_falls_back_to_the_portable_form(self):
        for wire in (None, {}, {"output": []}, {"output": "nope"}, "string"):
            with self.subTest(wire=wire):
                items = rsp.convert_messages([{"role": "assistant", "content": "x", "_replay": {"provider": "openai", "model": "gpt-5", "wire": wire}}],
                                             model="gpt-5")
                self.assertEqual(items, [{"role": "assistant", "content": "x"}])

    def test_private_keys_never_reach_the_provider_and_the_history_is_untouched(self):
        history = [
            {"role": "assistant", "content": "x", "reasoning": "SECRET-THOUGHTS", "_replay": {"provider": "deepseek", "model": "m", "wire": {"k": "SECRET-WIRE"}},
             "tool_calls": [{"id": "c", "type": "function", "function": {"name": "t", "arguments": "{}"}, "_replay": "SECRET-CALL"}]},
            {"role": "user", "content": "q", "_replay": "SECRET-USER"},
        ]
        before = copy.deepcopy(history)
        blob = json.dumps(rsp.convert_messages(history, model="gpt-5"))
        for secret in ("SECRET-THOUGHTS", "SECRET-WIRE", "SECRET-CALL", "SECRET-USER", "_replay"):
            self.assertNotIn(secret, blob)
        self.assertEqual(history, before)

    def test_reasoning_without_its_encrypted_form_is_dropped_with_the_ids_of_what_follows(self):
        out = rsp.replayable_items([_reasoning_item(enc=None), _call_item()])
        self.assertEqual([i["type"] for i in out], ["function_call"])
        self.assertNotIn("id", out[0])                                        # an id that points at the dropped item would be refused
        self.assertEqual(out[0]["call_id"], "call_abc")
        keep = rsp.replayable_items([_reasoning_item(), _call_item()])
        self.assertEqual([i["type"] for i in keep], ["reasoning", "function_call"])
        self.assertEqual(keep[1]["id"], "fc_1")
        # one reasoning item without it is enough to drop them all
        mixed = rsp.replayable_items([_reasoning_item(), {**_reasoning_item(enc=None), "id": "rs_2"}, _call_item()])
        self.assertEqual([i["type"] for i in mixed], ["function_call"])

    def test_without_reasoning_helper(self):
        items = [{"role": "user", "content": "q"}, _reasoning_item(), _call_item()]
        out = rsp.without_reasoning(items)
        self.assertEqual([i.get("type") or i["role"] for i in out], ["user", "function_call"])
        self.assertNotIn("id", out[1])
        self.assertIn("id", items[2])                                          # not changed in place

    def test_images_become_input_images(self):
        items = rsp.convert_messages([
            {"role": "user", "content": [{"type": "text", "text": "what is this?"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA", "detail": "high"}}]},
            {"role": "tool", "tool_call_id": "c9", "content": [{"type": "text", "text": "screenshot taken"},
                                                               {"type": "image_url", "image_url": {"url": "data:image/png;base64,BBB"}}]},
        ])
        self.assertEqual(items[0]["content"], [{"type": "input_text", "text": "what is this?"},
                                               {"type": "input_image", "image_url": "data:image/png;base64,AAA", "detail": "high"}])
        self.assertEqual(items[1], {"type": "function_call_output", "call_id": "c9", "output": "screenshot taken"})
        self.assertEqual(items[2], {"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,BBB", "detail": "auto"}]})

    def test_odd_inputs_do_not_crash(self):
        items = rsp.convert_messages([None, "x", {"role": "weird"}, {"role": "user", "content": None}, {"role": "tool", "content": {"a": 1}},
                                      {"role": "assistant", "content": None, "tool_calls": [None, {"function": {}}]}])
        self.assertEqual(items, [{"type": "function_call_output", "call_id": "", "output": '{"a": 1}'}])


class TestConvertTools(unittest.TestCase):

    def test_function_tools_are_flat_and_not_strict(self):
        out = rsp.convert_tools(TOOLS)
        self.assertEqual(out, [{"type": "function", "name": "read_file", "description": "Read a file",
                                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}, "strict": False}])

    def test_missing_pieces_get_safe_defaults_and_other_tools_pass_through(self):
        out = rsp.convert_tools([{"type": "function", "function": {"name": "t"}}, {"type": "web_search"}, None,
                                 {"type": "function", "name": "flat", "parameters": {}}])
        self.assertEqual(out[0]["parameters"], {"type": "object", "properties": {}})
        self.assertEqual(out[0]["description"], "")
        self.assertEqual(out[1], {"type": "web_search"})
        self.assertEqual(out[2], {"type": "function", "name": "flat", "parameters": {}, "strict": False})
        self.assertEqual(rsp.convert_tools([]), [])
        self.assertEqual(rsp.convert_tools(None), [])


class TestOutputHelpers(unittest.TestCase):

    def test_summarise_output(self):
        s = rsp.summarise_output([_reasoning_item("first"), _msg_item("hello "), _call_item("a", "{}", "c1"), _call_item("b", '{"x":1}', "c2"),
                                  {"type": "message", "content": [{"type": "refusal", "refusal": "I cannot"}]}])
        self.assertEqual(s["text"], "hello I cannot")
        self.assertEqual(s["reasoning"], "first")
        self.assertEqual([(c["id"], c["name"]) for c in s["calls"]], [("c1", "a"), ("c2", "b")])

    def test_output_to_wire_takes_dicts_and_sdk_objects(self):
        class Item:
            def model_dump(self, mode=None, exclude_none=None):
                return {"type": "message", "kept": True, "mode": mode, "none": exclude_none}
        wire = rsp.output_to_wire([_msg_item("x"), Item(), "ignored", None])
        self.assertEqual(len(wire), 2)
        self.assertEqual((wire[1]["mode"], wire[1]["none"]), ("json", True))
        self.assertEqual(rsp.output_to_wire(None), [])

    def test_usage_view(self):
        u = rsp.usage_view(_usage(inp=100, out=20, cached=64, reasoning=7))
        self.assertEqual((u.prompt_tokens, u.completion_tokens, u.total_tokens), (100, 20, 120))
        self.assertEqual((u.prompt_tokens_details.cached_tokens, u.completion_tokens_details.reasoning_tokens), (64, 7))
        self.assertIsNone(rsp.usage_view(None))
        d = rsp.usage_view({"input_tokens": 5, "output_tokens": 1})
        self.assertEqual((d.prompt_tokens, d.completion_tokens, d.total_tokens), (5, 1, 6))
        self.assertIsNone(d.prompt_tokens_details.cached_tokens)


# ---------------------------------------------------------------------------------------------------------------------
# 2. the request the handler builds
# ---------------------------------------------------------------------------------------------------------------------

class TestRequest(unittest.IsolatedAsyncioTestCase):

    async def _call(self, h, history=None, system="you are eva", stream=True, reasoning=None, events=None):
        h.client.responses.create = AsyncMock(return_value=_Stream(events or [_completed([_msg_item("ok")])]) if stream else _response([_msg_item("ok")]))
        out = await _collect(h.create_message(system, history or [{"role": "user", "content": "hi"}], stream=stream, reasoning=reasoning))
        return out, _sent(h)

    async def test_the_documented_shape(self):
        h = _handler(tools=None, provider_tools=TOOLS)
        out, req = await self._call(h)
        self.assertEqual(req["model"], "gpt-5")
        self.assertEqual(req["instructions"], "you are eva")
        self.assertEqual(req["input"], [{"role": "user", "content": "hi"}])
        self.assertIs(req["stream"], True)
        self.assertIs(req["store"], False)                                    # stateless: EVA keeps the conversation
        self.assertEqual(req["include"], ["reasoning.encrypted_content"])
        self.assertEqual(req["tool_choice"], "auto")
        self.assertEqual(req["tools"][0]["name"], "read_file")
        self.assertIs(req["tools"][0]["strict"], False)
        self.assertNotIn("function", req["tools"][0])                          # flat, not nested under "function"
        for chat_only in ("messages", "stream_options", "max_tokens", "max_completion_tokens"):
            self.assertNotIn(chat_only, req)
        self.assertNotIn("reasoning", req)                                     # off: not sent

    async def test_no_tools_no_system_prompt(self):
        h = _handler(provider_tools=[])
        _, req = await self._call(h, system="")
        self.assertNotIn("tools", req)
        self.assertNotIn("tool_choice", req)
        self.assertNotIn("instructions", req)

    async def test_reasoning_effort_and_summary(self):
        h = _handler()
        _, req = await self._call(h, reasoning="high")
        self.assertEqual(req["reasoning"], {"effort": "high", "summary": "auto"})
        _, req = await self._call(h, reasoning="off")
        self.assertNotIn("reasoning", req)

    async def test_token_limit_and_temperature(self):
        h = _handler(max_tokens=2000)
        _, req = await self._call(h)
        self.assertEqual(req["max_output_tokens"], 2000)
        h = _handler(max_tokens=3)
        _, req = await self._call(h)
        self.assertEqual(req["max_output_tokens"], 16)                         # the API's minimum
        h = _handler(model="gpt-4o", temperature=0.2)
        _, req = await self._call(h)
        self.assertEqual(req["temperature"], 0.2)
        self.assertNotIn("max_output_tokens", req)

    async def test_private_keys_of_the_history_never_reach_the_request(self):
        h = _handler(provider_tools=TOOLS)
        history = [{"role": "user", "content": "q"},
                   {"role": "assistant", "content": "a", "reasoning": "SECRET", "_replay": {"provider": "groq", "model": "m", "wire": {"x": "SECRET"}}}]
        _, req = await self._call(h, history)
        self.assertNotIn("SECRET", json.dumps(req, default=str))
        self.assertNotIn("_replay", json.dumps(req, default=str))

    async def test_the_default_is_the_responses_api_and_the_chat_switch_works(self):
        h = _handler()
        self.assertEqual(h._api, "responses")
        h.client.responses.create = AsyncMock(return_value=_Stream([_completed([_msg_item("x")])]))
        h.client.chat.completions.create = AsyncMock(side_effect=AssertionError("chat completions must not be used"))
        await _collect(h.create_message("", [{"role": "user", "content": "hi"}]))
        h.client.responses.create.assert_awaited_once()

        c = _handler(openai_api="chat")
        self.assertEqual(c._api, "chat")
        c.client.chat.completions.create = AsyncMock(side_effect=RuntimeError("stop"))
        c.client.responses.create = AsyncMock(side_effect=AssertionError("the Responses API must not be used"))
        out = await _collect(c.create_message("", [{"role": "user", "content": "hi"}], stream=False))
        c.client.chat.completions.create.assert_awaited_once()
        self.assertIsInstance(out[-1], ErrorChunk)

        self.assertEqual(_handler(openai_api="nonsense")._api, "responses")      # an unknown value is not a way to break the handler
        with patch("providers.handlers.openai_handler.OPENAI_API_MODE", "chat"):
            self.assertEqual(_handler()._api, "chat")                            # the EVA_OPENAI_API setting


# ---------------------------------------------------------------------------------------------------------------------
# 3. reading the stream
# ---------------------------------------------------------------------------------------------------------------------

class TestStreaming(unittest.IsolatedAsyncioTestCase):

    async def run_events(self, events, reasoning=None, **config):
        h = _handler(**config)
        h.client.responses.create = AsyncMock(return_value=_Stream(events))
        return await _collect(h.create_message("", [{"role": "user", "content": "hi"}], reasoning=reasoning)), h

    async def test_text_is_streamed_then_finished_with_usage(self):
        out, _ = await self.run_events([
            NS(type="response.created"), NS(type="response.output_text.delta", delta="Hel"), NS(type="response.output_text.delta", delta="lo"),
            NS(type="response.output_text.done"), _completed([_msg_item("Hello")]),
        ])
        texts = [c for c in out if isinstance(c, TextChunk)]
        self.assertEqual([t.content for t in texts], ["Hel", "lo", ""])
        self.assertEqual(texts[-1].finish_reason, "stop")
        usage = [c for c in out if isinstance(c, UsageChunk)]
        self.assertEqual(len(usage), 1)
        self.assertEqual((usage[0].prompt_tokens, usage[0].completion_tokens, usage[0].cached_tokens, usage[0].reasoning_tokens), (100, 20, 64, 7))
        self.assertEqual((usage[0].provider, usage[0].model), ("openai", "gpt-5"))
        self.assertFalse([c for c in out if isinstance(c, AssistantRecordChunk)])      # plain text needs no replay record

    async def test_a_tool_round_yields_the_call_usage_and_the_replay_record_in_that_order(self):
        output = [_reasoning_item(), _msg_item("let me look"), _call_item()]
        out, _ = await self.run_events([NS(type="response.output_text.delta", delta="let me look"), _completed(output)], reasoning="medium")
        kinds = [type(c).__name__ for c in out]
        self.assertEqual(kinds, ["TextChunk", "ToolCallChunk", "UsageChunk", "AssistantRecordChunk"])
        call = out[1]
        self.assertEqual((call.call_id, call.tool_name, call.arguments), ("call_abc", "read_file", {"path": "a.txt"}))
        record = out[3]
        self.assertEqual((record.provider, record.model), ("openai", "gpt-5"))
        self.assertEqual(record.wire, {"output": output})

    async def test_parallel_calls_keep_their_order_and_ids(self):
        out, _ = await self.run_events([_completed([_call_item("a", "{}", "c1"), _call_item("b", '{"n": 2}', "c2")])])
        calls = [c for c in out if isinstance(c, ToolCallChunk)]
        self.assertEqual([(c.call_id, c.tool_name, c.arguments) for c in calls], [("c1", "a", {}), ("c2", "b", {"n": 2})])

    async def test_the_record_replays_into_the_next_request(self):
        """Round trip: the record of one call, as the loop stores it, comes back as the model's own items."""
        output = [_reasoning_item(), _call_item()]
        out, h = await self.run_events([_completed(output)], reasoning="medium")
        record = next(c for c in out if isinstance(c, AssistantRecordChunk))
        call = next(c for c in out if isinstance(c, ToolCallChunk))
        history = [
            {"role": "user", "content": "read a.txt"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": call.call_id, "type": "function",
                                                                    "function": {"name": call.tool_name, "arguments": json.dumps(call.arguments)}}],
             "_replay": {"provider": record.provider, "model": record.model, "wire": record.wire}},
            {"role": "tool", "tool_call_id": call.call_id, "content": "contents"},
        ]
        h.client.responses.create = AsyncMock(return_value=_Stream([_completed([_msg_item("done")])]))
        await _collect(h.create_message("", history))
        items = _sent(h)["input"]
        self.assertEqual([i.get("type") or i["role"] for i in items], ["user", "reasoning", "function_call", "function_call_output"])
        self.assertEqual(items[1]["encrypted_content"], "ENC123")
        self.assertEqual(items[3]["call_id"], "call_abc")

    async def test_reasoning_summary_is_streamed_when_reasoning_is_on_and_not_when_off(self):
        events = [NS(type="response.reasoning_summary_part.added"), NS(type="response.reasoning_summary_text.delta", delta="first idea"),
                  NS(type="response.reasoning_summary_part.added"), NS(type="response.reasoning_summary_text.delta", delta="second idea"),
                  NS(type="response.output_text.delta", delta="answer"), _completed([_msg_item("answer")])]
        out, _ = await self.run_events(events, reasoning="high")
        self.assertEqual("".join(c.content for c in out if isinstance(c, ReasoningChunk)), "first idea\n\nsecond idea")
        out, _ = await self.run_events(events, reasoning="off")
        self.assertFalse([c for c in out if isinstance(c, ReasoningChunk)])

    async def test_a_refusal_is_shown_as_text(self):
        out, _ = await self.run_events([NS(type="response.refusal.delta", delta="I can't help with that"), _completed([_msg_item("")])])
        self.assertEqual(out[0].content, "I can't help with that")

    async def test_an_incomplete_response_says_why(self):
        out, _ = await self.run_events([NS(type="response.output_text.delta", delta="cut"),
                                        NS(type="response.incomplete", response=_response([_msg_item("cut")], incomplete=NS(reason="max_output_tokens")))])
        self.assertEqual([c for c in out if isinstance(c, TextChunk)][-1].finish_reason, "length")
        out, _ = await self.run_events([NS(type="response.incomplete", response=_response([], incomplete=NS(reason="content_filter")))])
        self.assertEqual([c for c in out if isinstance(c, TextChunk)][-1].finish_reason, "content_filter")

    async def test_unknown_events_are_ignored(self):
        out, _ = await self.run_events([NS(type="response.some_future_event"), NS(), _completed([_msg_item("ok")])])
        self.assertFalse([c for c in out if isinstance(c, ErrorChunk)])

    async def test_no_usage_in_the_response_is_not_an_error(self):
        out, _ = await self.run_events([NS(type="response.completed", response=NS(output=[_msg_item("x")], usage=None, incomplete_details=None, error=None))])
        self.assertFalse([c for c in out if isinstance(c, (ErrorChunk, UsageChunk))])


# ---------------------------------------------------------------------------------------------------------------------
# 4. the non-streaming call
# ---------------------------------------------------------------------------------------------------------------------

class TestNonStreaming(unittest.IsolatedAsyncioTestCase):

    async def test_text_reasoning_usage(self):
        h = _handler()
        h.client.responses.create = AsyncMock(return_value=_response([_reasoning_item("why"), _msg_item("the answer")]))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], stream=False, reasoning="low"))
        self.assertEqual([type(c).__name__ for c in out], ["ReasoningChunk", "TextChunk", "UsageChunk", "AssistantRecordChunk"])
        self.assertEqual(out[0].content, "why")
        self.assertEqual((out[1].content, out[1].finish_reason), ("the answer", "stop"))
        self.assertIs(_sent(h)["stream"], False)

    async def test_tool_call(self):
        h = _handler()
        h.client.responses.create = AsyncMock(return_value=_response([_call_item()]))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], stream=False))
        self.assertEqual([type(c).__name__ for c in out], ["ToolCallChunk", "UsageChunk", "AssistantRecordChunk"])
        self.assertEqual(out[0].arguments, {"path": "a.txt"})

    async def test_an_error_on_the_response_object(self):
        h = _handler()
        h.client.responses.create = AsyncMock(return_value=_response([], error=NS(code="server_error", message="boom")))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], stream=False))
        self.assertEqual(len(out), 1)
        self.assertIsInstance(out[0], ErrorChunk)
        self.assertEqual(out[0].message, "boom")


# ---------------------------------------------------------------------------------------------------------------------
# 5. errors
# ---------------------------------------------------------------------------------------------------------------------

class TestErrors(unittest.IsolatedAsyncioTestCase):

    async def errors_of(self, events=None, raises=None, stream=True):
        h = _handler()
        h.client.responses.create = AsyncMock(side_effect=raises) if raises else AsyncMock(return_value=_Stream(events or []))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], stream=stream))
        return out

    async def test_response_failed_is_classified_like_an_http_error(self):
        for code, expect in (("rate_limit_exceeded", "rate_limit"), ("server_error", "provider_down"), ("invalid_api_key", "auth")):
            with self.subTest(code=code):
                out = await self.errors_of([NS(type="response.failed", response=NS(error=NS(code=code, message="it failed")))])
                self.assertEqual(len(out), 1)
                self.assertIsInstance(out[0], ErrorChunk)
                self.assertEqual((out[0].message, out[0].provider, out[0].error_type), ("it failed", "openai", expect))

    async def test_an_error_event(self):
        out = await self.errors_of([NS(type="error", code="rate_limit_exceeded", message="slow down")])
        self.assertEqual((out[0].error_type, out[0].message), ("rate_limit", "slow down"))

    async def test_a_stream_that_ends_before_completing_is_a_timeout_not_a_silent_success(self):
        out = await self.errors_of([NS(type="response.output_text.delta", delta="half an ans")])
        self.assertIsInstance(out[-1], ErrorChunk)
        self.assertEqual(out[-1].error_type, "timeout")
        self.assertFalse([c for c in out if isinstance(c, UsageChunk)])

    async def test_an_sdk_status_error_is_classified_by_its_status(self):
        class StatusError(Exception):
            status_code = 429
        out = await self.errors_of(raises=StatusError("Rate limit reached"))
        self.assertEqual(out[0].error_type, "rate_limit")
        out = await self.errors_of(raises=ConnectionError("connection reset"))
        self.assertIsInstance(out[0], ErrorChunk)

    async def test_bad_tool_argument_json_is_a_flagged_call_not_an_error(self):
        out = await self.errors_of([_completed([_call_item(args="{not json")])])
        self.assertFalse([c for c in out if isinstance(c, ErrorChunk)])
        call = next(c for c in out if type(c).__name__ == "ToolCallChunk")
        self.assertIn("not valid JSON", call.argument_error)


class TestLearnedRefusals(unittest.IsolatedAsyncioTestCase):
    """A feature an account or model refuses is dropped, remembered, and the call is tried once more: the API is the source of truth."""

    def setUp(self):
        from providers.handlers import openai_handler as m
        self.m = m
        m._LEARNED_NO_SUMMARY.clear()
        m._LEARNED_NO_ENCRYPTED.clear()
        self.addCleanup(m._LEARNED_NO_SUMMARY.clear)
        self.addCleanup(m._LEARNED_NO_ENCRYPTED.clear)

    def _rejection(self, message, param=None):
        class Rejected(Exception):
            status_code = 400
        e = Rejected(message)
        e.param = param
        return e

    async def test_reasoning_summaries_refused_by_an_unverified_account(self):
        h = _handler()
        seen = []                                    # what each call carried, copied at the moment of the call
        answers = [self._rejection("Your organization must be verified to generate reasoning summaries.", "reasoning.summary"),
                   _Stream([_completed([_msg_item("ok")])])]

        async def create(**kwargs):
            seen.append(copy.deepcopy(kwargs))
            answer = answers[len(seen) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        h.client.responses.create = create
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], reasoning="high"))
        self.assertFalse([c for c in out if isinstance(c, ErrorChunk)])
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["reasoning"], {"effort": "high", "summary": "auto"})
        self.assertEqual(seen[1]["reasoning"], {"effort": "high"})                    # same effort, no summary
        self.assertIn("gpt-5", self.m._LEARNED_NO_SUMMARY)
        # remembered: the next call, even from a new handler, does not ask again
        h2 = _handler()
        h2.client.responses.create = AsyncMock(return_value=_Stream([_completed([_msg_item("ok")])]))
        await _collect(h2.create_message("", [{"role": "user", "content": "q"}], reasoning="high"))
        self.assertEqual(_sent(h2)["reasoning"], {"effort": "high"})
        self.assertEqual(h2.client.responses.create.await_count, 1)

    async def test_encrypted_reasoning_refused_drops_the_reasoning_items_and_the_include(self):
        h = _handler()
        history = [{"role": "user", "content": "q"},
                   {"role": "assistant", "content": None, "tool_calls": [{"id": "call_abc", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
                    "_replay": {"provider": "openai", "model": "gpt-5", "wire": {"output": [_reasoning_item(), _call_item()]}}},
                   {"role": "tool", "tool_call_id": "call_abc", "content": "x"}]
        h.client.responses.create = AsyncMock(side_effect=[
            self._rejection("Unsupported value: include 'reasoning.encrypted_content'", "include"), _Stream([_completed([_msg_item("ok")])])])
        out = await _collect(h.create_message("", history))
        self.assertFalse([c for c in out if isinstance(c, ErrorChunk)])
        first, second = (c.kwargs for c in h.client.responses.create.await_args_list)
        self.assertIn("include", first)
        self.assertNotIn("include", second)
        self.assertEqual([i.get("type") or i["role"] for i in second["input"]], ["user", "function_call", "function_call_output"])
        self.assertNotIn("id", second["input"][1])
        self.assertIn("gpt-5", self.m._LEARNED_NO_ENCRYPTED)

    async def test_an_unrelated_bad_request_is_not_retried(self):
        h = _handler()
        h.client.responses.create = AsyncMock(side_effect=self._rejection("Invalid schema for function 'x'", "tools[0].parameters"))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], reasoning="high"))
        self.assertEqual(h.client.responses.create.await_count, 1)
        self.assertIsInstance(out[-1], ErrorChunk)
        self.assertEqual(out[-1].error_type, "invalid_request")
        self.assertFalse(self.m._LEARNED_NO_SUMMARY or self.m._LEARNED_NO_ENCRYPTED)

    async def test_a_refusal_is_not_remembered_for_other_models(self):
        h = _handler(model="o4-mini")
        h.client.responses.create = AsyncMock(side_effect=[self._rejection("reasoning summaries are not supported", "reasoning.summary"),
                                                           _Stream([_completed([_msg_item("ok")])])])
        await _collect(h.create_message("", [{"role": "user", "content": "q"}], reasoning="low"))
        self.assertEqual(self.m._LEARNED_NO_SUMMARY, {"o4-mini"})
        other = _handler(model="gpt-5")
        other.client.responses.create = AsyncMock(return_value=_Stream([_completed([_msg_item("ok")])]))
        await _collect(other.create_message("", [{"role": "user", "content": "q"}], reasoning="low"))
        self.assertEqual(_sent(other)["reasoning"], {"effort": "low", "summary": "auto"})


class TestTheLoopAndTheFactory(unittest.TestCase):

    def test_the_factory_builds_the_handler_with_the_tools_in_chat_shape(self):
        """core.tools.builder gives chat-shaped tools; the handler converts them, so the factory needs no change."""
        import inspect
        from core.factory import HandlerFactory
        self.assertIn("OpenAIHandler", inspect.getsource(HandlerFactory))

    def test_a_record_chunk_of_this_provider_is_not_mistaken_for_another(self):
        """providers.replay hands wire only to the SAME provider; for openai the handler itself reads the record, so the policy stays empty."""
        from providers.replay import policy_for, prepare_outgoing
        self.assertFalse(policy_for("openai").use_wire)
        msgs = [{"role": "assistant", "content": "x", "_replay": {"provider": "openai", "model": "gpt-5", "wire": {"output": [_call_item()]}}}]
        cleaned = prepare_outgoing(msgs, policy_for("groq"))                      # another provider after a fallback
        self.assertNotIn("_replay", cleaned[0])
        self.assertEqual(cleaned[0]["content"], "x")


# ---------------------------------------------------------------------------------------------------------------------
# 6. the contract with the installed OpenAI SDK (no network: the SDK's own typed definitions)
# ---------------------------------------------------------------------------------------------------------------------

class TestAgainstTheSdkDefinitions(unittest.IsolatedAsyncioTestCase):
    """The names the handler sends and reads are checked against the SDK's definitions of the Responses API, so a typo or a renamed
    field fails here instead of at the first live call."""

    def test_every_request_parameter_exists_in_the_sdk(self):
        from openai.types.responses import response_create_params as P
        allowed = set(P.ResponseCreateParamsBase.__annotations__) | {"stream"}
        h = _handler(model="gpt-4o", provider_tools=TOOLS, max_tokens=500, temperature=0.3)      # gpt-4o takes a temperature
        req = h._build_responses_request("sys", [{"role": "user", "content": "q"}], True, "high")
        self.assertEqual(set(req) - allowed, set(), "the handler sends a parameter the SDK does not know")
        self.assertTrue({"model", "input", "instructions", "tools", "tool_choice", "reasoning", "include", "store", "max_output_tokens",
                         "temperature", "stream"} <= set(req))                      # the test builds the fullest request

    def test_the_include_value_is_one_the_sdk_lists(self):
        import typing
        from openai.types.responses import ResponseIncludable
        self.assertIn("reasoning.encrypted_content", typing.get_args(ResponseIncludable))

    def test_function_tools_and_items_use_the_sdks_field_names(self):
        from openai.types import responses as R
        tool = rsp.convert_tools(TOOLS)[0]
        self.assertEqual(set(tool) - set(R.FunctionToolParam.__annotations__), set())
        items = rsp.convert_messages([
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c", "content": "x"}])
        self.assertEqual(set(items[0]) - set(R.ResponseFunctionToolCallParam.__annotations__), set())
        self.assertEqual(set(items[1]) - set(R.response_input_param.FunctionCallOutput.__annotations__), set())

    def test_every_event_type_the_handler_reads_is_a_real_sdk_event(self):
        import inspect
        import re
        import typing
        from openai.types import responses as R
        from providers.handlers import openai_handler
        real = {"error"}
        for name in dir(R):
            cls = getattr(R, name)
            field = getattr(cls, "model_fields", {}).get("type") if isinstance(cls, type) else None
            if field is not None:
                real.update(a for a in typing.get_args(field.annotation) if isinstance(a, str))
        source = inspect.getsource(openai_handler.OpenAIHandler._create_message_responses)
        used = set(re.findall(r'"(response\.[a-z_\.]+|error)"', source))
        self.assertGreaterEqual(len(used), 8)
        self.assertEqual(used - real, set(), "the handler reads an event the SDK does not define")

    async def test_a_real_sdk_response_flows_through_the_handler(self):
        """Real ``Response`` and event objects (built from the documented JSON), not stand-ins."""
        from openai.types.responses import Response, ResponseCompletedEvent
        from openai.types.responses import ResponseTextDeltaEvent
        payload = {
            "id": "resp_1", "created_at": 1.0, "model": "gpt-5", "object": "response", "parallel_tool_calls": True,
            "tool_choice": "auto", "tools": [], "status": "completed",
            "output": [
                {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "thinking"}], "encrypted_content": "ENC"},
                {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "read_file", "arguments": "{\"path\": \"a\"}", "status": "completed"},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                      "input_tokens_details": {"cached_tokens": 4, "cache_write_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 2}},
        }
        done = ResponseCompletedEvent.model_validate({"type": "response.completed", "sequence_number": 3,
                                                      "response": Response.model_validate(payload).model_dump()})
        delta = ResponseTextDeltaEvent.model_construct(type="response.output_text.delta", delta="working on it")
        h = _handler(provider_tools=TOOLS)
        h.client.responses.create = AsyncMock(return_value=_Stream([delta, done]))
        out = await _collect(h.create_message("", [{"role": "user", "content": "q"}], reasoning="medium"))
        self.assertEqual([type(c).__name__ for c in out], ["TextChunk", "ToolCallChunk", "UsageChunk", "AssistantRecordChunk"])
        self.assertEqual((out[1].call_id, out[1].tool_name, out[1].arguments), ("call_1", "read_file", {"path": "a"}))
        self.assertEqual((out[2].prompt_tokens, out[2].cached_tokens, out[2].reasoning_tokens), (10, 4, 2))
        wire = out[3].wire["output"]
        self.assertEqual([i["type"] for i in wire], ["reasoning", "function_call"])
        self.assertEqual(wire[0]["encrypted_content"], "ENC")
        json.dumps(wire)                                                          # the record is plain JSON (it is stored on disk)


if __name__ == "__main__":
    unittest.main()
