# tests/test_tool_image_wrapper_unit.py
"""
M-07 (2026-11-29): a tool-result image really reaches the model.

The live check with a vision-capable model (DeepSeek deepseek-flash) found that an MCP tool-result image never did. The tool's
output reaches the message builders WRAPPED by core/tools/executor.py as {"ok": True, "result": <output>, "metadata": ...}, and
the images key sat one level down, under "result"; the builder looked only at the top level. So no image was found, the whole
base64 went to the model as plain text, and the model said the screenshot was "corrupted". Every earlier unit test had passed
the builder a bare dict, which is not what production hands it.

This file uses the real wrapper, the real agent loop and the real history replay:
  * split_images       the images are found at the top (bare) and under "result" (wrapped); nothing is mutated
  * build_tool_message the wrapped shape gives the tool message (no base64) and the image follow-up user message
  * the agent loop     the next model call carries the image as an image part; the base64 is not in any text
  * the history replay the current turn gets the image back from the record; an earlier turn gets a note and no base64

Run with:
    pytest tests/test_tool_image_wrapper_unit.py -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(__file__))

from core.mcp.runtime import IMAGE_RESULT_KEY, split_images
from core.record.history import _shrink_result, records_to_messages
from core.types import TextChunk, ToolCallChunk, ToolExecutionResult, ToolExecutionStatus
from test_tool_result_labels_unit import _scripted_handler
from utils.message_builder import build_tool_message

B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
IMG = {"mime_type": "image/png", "data_b64": B64}
BARE = {"text": "the board", IMAGE_RESULT_KEY: [IMG]}
WRAPPED = {"ok": True, "result": {"text": "the board", IMAGE_RESULT_KEY: [IMG]}, "metadata": {"tool": "shot", "attempt": 1}}


def _image_parts(message):
    c = message.get("content")
    return [p for p in c if isinstance(p, dict) and p.get("type") == "image_url"] if isinstance(c, list) else []


class TestSplitImages(unittest.TestCase):
    def test_a_bare_output_has_them_at_the_top(self):
        images, rest = split_images(BARE)
        self.assertEqual(images, [IMG])
        self.assertEqual(rest, {"text": "the board"})

    def test_a_wrapped_output_has_them_under_result(self):
        images, rest = split_images(WRAPPED)
        self.assertEqual(images, [IMG])
        self.assertEqual(rest, {"ok": True, "result": {"text": "the board"}, "metadata": {"tool": "shot", "attempt": 1}})

    def test_the_input_is_never_mutated(self):
        for value in (BARE, WRAPPED):
            before = copy.deepcopy(value)
            split_images(value)
            self.assertEqual(value, before)

    def test_no_images_returns_the_same_object(self):
        plain = {"ok": True, "result": {"text": "x"}}
        self.assertEqual(split_images(plain), (None, plain))
        self.assertIs(split_images(plain)[1], plain)

    def test_an_empty_list_is_not_an_image(self):
        self.assertIsNone(split_images({IMAGE_RESULT_KEY: []})[0])
        self.assertIsNone(split_images({"ok": True, "result": {IMAGE_RESULT_KEY: []}})[0])

    def test_a_failure_wrapper_and_non_dicts_pass_through(self):
        failure = {"ok": False, "error": {"message": "boom"}}
        self.assertEqual(split_images(failure), (None, failure))
        for v in (None, "text", ["a"], 7):
            self.assertEqual(split_images(v), (None, v))

    def test_a_string_result_is_not_searched(self):
        self.assertIsNone(split_images({"ok": True, "result": "plain text"})[0])


class TestBuildToolMessage(unittest.TestCase):
    def test_the_wrapped_shape_gives_a_tool_message_and_an_image_message(self):
        msgs = build_tool_message(tool_call_id="c1", tool_name="shot", result=WRAPPED)
        self.assertEqual([m["role"] for m in msgs], ["tool", "user"])
        self.assertEqual(len(_image_parts(msgs[1])), 1)
        self.assertEqual(_image_parts(msgs[1])[0]["image_url"]["url"], f"data:image/png;base64,{B64}")

    def test_the_base64_is_not_in_the_tool_message_text(self):
        tool = build_tool_message(tool_call_id="c1", tool_name="shot", result=WRAPPED)[0]
        self.assertNotIn(B64, tool["content"])
        self.assertNotIn(IMAGE_RESULT_KEY, tool["content"])
        body = json.loads(tool["content"].split("\n", 1)[1])
        self.assertEqual(body["result"], {"text": "the board"})
        self.assertEqual(body["ok"], True)

    def test_the_text_part_of_the_result_survives(self):
        tool = build_tool_message(tool_call_id="c1", tool_name="shot", result=WRAPPED)[0]
        self.assertIn("the board", tool["content"])

    def test_the_wrapper_is_not_mutated_so_the_ui_and_the_record_keep_the_image(self):
        before = copy.deepcopy(WRAPPED)
        build_tool_message(tool_call_id="c1", tool_name="shot", result=WRAPPED)
        self.assertEqual(WRAPPED, before)

    def test_the_bare_shape_still_works(self):
        msgs = build_tool_message(tool_call_id="c1", tool_name="shot", result=BARE)
        self.assertEqual([m["role"] for m in msgs], ["tool", "user"])

    def test_a_wrapped_result_with_no_image_is_one_message(self):
        msgs = build_tool_message(tool_call_id="c1", tool_name="shot", result={"ok": True, "result": {"text": "x"}, "metadata": {}})
        self.assertEqual([m["role"] for m in msgs], ["tool"])

    def test_a_failure_is_one_message(self):
        msgs = build_tool_message(tool_call_id="c1", tool_name="shot", result={"ok": False, "error": {"message": "no"}})
        self.assertEqual([m["role"] for m in msgs], ["tool"])


async def _round(output):
    """The real agent loop for one tool round; returns (the messages the second model call saw, the yielded tool-result chunks)."""
    from core.agent_engine import AgentEngine
    seen, chunks = [], []
    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output=output, metadata=None))
    script = [[ToolCallChunk(tool_name="statusboard__shot", arguments={}, call_id="c1")], [TextChunk(content="done")]]
    with patch("core.agent_engine.create_provider_handler", return_value=_scripted_handler(script, seen, {})):
        agent = AgentEngine(provider="prov", api_key="k", model="mod", dispatcher=dispatcher)
    async for chunk in agent.call(messages=[{"role": "user", "content": "go"}], stream=True):
        if type(chunk).__name__ == "ToolResultChunk":
            chunks.append(chunk)
    return seen[1], chunks


class TestTheRealAgentLoop(unittest.IsolatedAsyncioTestCase):
    async def test_the_next_model_call_carries_the_image_as_an_image_part(self):
        msgs, _ = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        parts = [p for m in msgs for p in _image_parts(m)]
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["image_url"]["url"], f"data:image/png;base64,{B64}")

    async def test_the_image_message_comes_right_after_the_tool_message(self):
        msgs, _ = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        roles = [m["role"] for m in msgs]
        i = roles.index("tool")
        self.assertEqual(roles[i + 1], "user")
        self.assertTrue(_image_parts(msgs[i + 1]))

    async def test_no_message_carries_the_base64_as_text(self):
        msgs, _ = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        for m in msgs:
            if isinstance(m.get("content"), str):
                self.assertNotIn(B64, m["content"])

    async def test_a_result_with_no_image_is_unchanged(self):
        msgs, _ = await _round({"text": "just words"})
        self.assertEqual([m["role"] for m in msgs if m["role"] in ("tool", "user")], ["user", "tool"])
        self.assertFalse([p for m in msgs for p in _image_parts(m)])

    async def test_the_chunk_the_ui_and_the_record_get_keeps_the_image(self):
        _, chunks = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        self.assertEqual(chunks[0].result["result"][IMAGE_RESULT_KEY], [IMG])


def _record(kind, seq, turn, canon, **extra):
    return {"kind": kind, "id": f"r{seq}", "seq": seq, "turn": turn, "execution_id": "e1", "canon": canon, **extra}


def _round_records(turn):
    return [
        _record("model_call", 1, turn, {"tool_calls": [{"id": "c1", "name": "statusboard__shot", "arguments": {}}]}, purpose=None),
        _record("tool_result", 2, turn, {"call_id": "c1", "tool_name": "statusboard__shot", "arguments": {}, "result": copy.deepcopy(WRAPPED)}),
    ]


class TestTheHistoryReplay(unittest.TestCase):
    def test_the_current_turn_gets_the_image_back_from_the_record(self):
        out = records_to_messages(_round_records(turn=3), current_turn=3)
        parts = [p for m in out for p in _image_parts(m)]
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["image_url"]["url"], f"data:image/png;base64,{B64}")
        for m in out:
            if isinstance(m.get("content"), str):
                self.assertNotIn(B64, m["content"])

    def test_an_earlier_turn_gets_a_note_and_no_base64_at_all(self):
        out = records_to_messages(_round_records(turn=1), current_turn=3)
        self.assertFalse([p for m in out for p in _image_parts(m)])
        blob = json.dumps(out)
        self.assertNotIn(B64, blob)
        self.assertIn("not shown again on later turns", blob)

    def test_an_earlier_turn_does_not_replay_a_long_base64_as_text_noise(self):
        big = {"ok": True, "result": {"text": "t", IMAGE_RESULT_KEY: [{"mime_type": "image/png", "data_b64": "A" * 50000}]}, "metadata": {}}
        shrunk = _shrink_result(big, 4000)
        self.assertLess(len(json.dumps(shrunk)), 1000)

    def test_shrinking_keeps_the_text_part_and_the_wrapper_fields(self):
        shrunk = _shrink_result(copy.deepcopy(WRAPPED), 4000)
        self.assertEqual(shrunk["ok"], True)
        self.assertEqual(shrunk["result"], {"text": "the board"})
        self.assertIn("_note", shrunk)

    def test_a_bare_result_is_still_shrunk_the_old_way(self):
        shrunk = _shrink_result(copy.deepcopy(BARE), 4000)
        self.assertNotIn(IMAGE_RESULT_KEY, shrunk)
        self.assertIn("_note", shrunk)


if __name__ == "__main__":
    unittest.main()
