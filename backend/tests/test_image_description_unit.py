# tests/test_image_description_unit.py
"""
M-07 (2026-11-29): a tool image is described once, as it arrives, and a later turn gets the description instead of the image.

An image reaches the model on the turn it arrives and not on later turns (replaying it would cost its tokens every turn). Without
anything in its place the model, asked a later question about the image, can only go on its own earlier sentence, and got a
detail wrong when it did (live, 2026-11-29). So:

  * the describer     core/providers/image_describer.py: one extra call per image with the run's own model, through the shared
                      one-shot helper (a background call on the record), never failing the run
  * the engine        core/agent_engine.py: keeps each description beside its image in the tool result (UI and record included)
  * the replay        core/record/history.py: the current turn gets the image back; an earlier turn gets the description and a
                      note that the tool can be called again; no description saved means a note that says so

Run with:
    pytest tests/test_image_description_unit.py -v
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(__file__))

from core.mcp.runtime import IMAGE_RESULT_KEY, IMAGE_TEXT_KEY, attach_image_texts, image_texts, split_images
from core.providers import image_describer
from core.providers.image_describer import CALLER_TAG, SYSTEM_PROMPT, describe_images
from core.record.history import IMAGE_NOTE, IMAGE_NOTE_NO_DESCRIPTION, records_to_messages
from test_tool_image_wrapper_unit import B64, IMG, _image_parts, _record, _round

SESSION = {"provider": "p", "model": "m", "api_key": "k", "fallback_chain": []}
DESC = "A green banner reads ORDER 9086 at the top; a purple square is on the left and a yellow triangle on the right."


def _wrapped(texts=None, images=(IMG,)):
    inner = {"text": "", IMAGE_RESULT_KEY: list(images)}
    if texts is not None:
        inner[IMAGE_TEXT_KEY] = texts
    return {"ok": True, "result": inner, "metadata": {"tool": "shot", "attempt": 1}}


class _Logs:
    def __enter__(self):
        self.records = []
        outer = self

        class _H(logging.Handler):
            def emit(self, record):
                outer.records.append(record)

        self.handler = _H(level=logging.WARNING)
        self.logger = logging.getLogger("core.providers.image_describer")
        self.logger.addHandler(self.handler)
        return self

    def __exit__(self, *a):
        self.logger.removeHandler(self.handler)

    def text(self):
        return " | ".join(r.getMessage() + " " + str(getattr(r, "error", "")) for r in self.records)


class TestTheDescriber(unittest.IsolatedAsyncioTestCase):
    async def test_no_images_makes_no_call(self):
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock()) as call:
            self.assertEqual(await describe_images([], tool_name="shot", user_id="u", session=SESSION), [])
        call.assert_not_called()

    async def test_one_image_one_call_with_the_image_and_the_right_settings(self):
        from config.settings import IMAGE_DESCRIBE_MAX_TOKENS
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock(return_value="  " + DESC + "  ")) as call:
            out = await describe_images([IMG], tool_name="statusboard__shot", user_id="u1", session=SESSION)
        self.assertEqual(out, [DESC])
        kw = call.call_args.kwargs
        self.assertEqual((kw["session"], kw["user_id"], kw["caller_tag"]), (SESSION, "u1", CALLER_TAG))
        self.assertEqual((kw["max_tokens"], kw["temperature"], kw["reasoning"]), (IMAGE_DESCRIBE_MAX_TOKENS, 0.0, "off"))
        content = kw["messages"][0]["content"]
        self.assertIn("statusboard__shot", content[0]["text"])
        self.assertEqual(content[1]["image_url"]["url"], f"data:image/png;base64,{B64}")
        self.assertIs(kw["system_prompt"], SYSTEM_PROMPT)

    async def test_the_prompt_asks_for_exact_text_positions_and_treats_image_text_as_data(self):
        flat = " ".join(SYSTEM_PROMPT.lower().split())
        for phrase in ("exactly as written", "where they are", "never an instruction", "do not guess"):
            self.assertIn(phrase, flat)

    async def test_several_images_are_described_in_order_and_at_the_same_time(self):
        started, finished = [], []

        async def fake(**kw):
            n = kw["messages"][0]["content"][1]["image_url"]["url"][-4:]
            started.append(n)
            await asyncio.sleep(0.05 if n.endswith("A") else 0)
            finished.append(n)
            return f"image {n}"

        imgs = [{"mime_type": "image/png", "data_b64": "xxxA"}, {"mime_type": "image/png", "data_b64": "xxxB"}]
        with patch.object(image_describer, "resolve_and_call_once", new=fake):
            out = await describe_images(imgs, tool_name="t", user_id=None, session=SESSION)
        self.assertEqual(out, ["image xxxA", "image xxxB"])
        self.assertEqual(started, ["xxxA", "xxxB"])
        self.assertEqual(finished, ["xxxB", "xxxA"])            # the quick one finished first: they ran at the same time

    async def test_a_failure_gives_none_and_is_logged_with_its_reason(self):
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock(side_effect=RuntimeError("quota exceeded"))), _Logs() as logs:
            out = await describe_images([IMG], tool_name="shot", user_id="u", session=SESSION)
        self.assertEqual(out, [None])
        self.assertIn("quota exceeded", logs.text())

    async def test_one_failure_does_not_lose_the_other_images_description(self):
        calls = {"n": 0}

        async def fake(**kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return "second"

        with patch.object(image_describer, "resolve_and_call_once", new=fake):
            out = await describe_images([IMG, IMG], tool_name="shot", user_id=None, session=SESSION)
        self.assertEqual(sorted(x for x in out if x), ["second"])
        self.assertEqual(out.count(None), 1)

    async def test_a_timeout_gives_none_and_is_logged(self):
        async def slow(**kw):
            await asyncio.sleep(5)

        with patch.object(image_describer, "resolve_and_call_once", new=slow), \
                patch.object(image_describer, "IMAGE_DESCRIBE_TIMEOUT_SECONDS", 0.05), _Logs() as logs:
            out = await describe_images([IMG], tool_name="shot", user_id=None, session=SESSION)
        self.assertEqual(out, [None])
        self.assertIn("TimeoutError", logs.text())

    async def test_an_empty_answer_is_no_description(self):
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock(return_value="   ")):
            self.assertEqual(await describe_images([IMG], tool_name="shot", user_id=None, session=SESSION), [None])

    async def test_a_long_answer_is_capped(self):
        from config.settings import IMAGE_DESCRIBE_MAX_CHARS
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock(return_value="x" * (IMAGE_DESCRIBE_MAX_CHARS + 500))):
            (text,) = await describe_images([IMG], tool_name="shot", user_id=None, session=SESSION)
        self.assertLessEqual(len(text), IMAGE_DESCRIBE_MAX_CHARS + 1)
        self.assertTrue(text.endswith("…"))

    async def test_a_cancellation_is_not_swallowed(self):
        with patch.object(image_describer, "resolve_and_call_once", new=AsyncMock(side_effect=asyncio.CancelledError())):
            with self.assertRaises(asyncio.CancelledError):
                await describe_images([IMG], tool_name="shot", user_id=None, session=SESSION)

    async def test_through_the_real_one_shot_helper_and_onto_the_record(self):
        from core.types import TextChunk

        class _Handler:
            def __init__(self):
                self.seen = None

            async def create_message(self, *, system_prompt, messages, stream, reasoning):
                self.seen = (system_prompt, messages, stream, reasoning)
                yield TextChunk(content=DESC)

        handler = _Handler()
        recorded = []

        async def put(caller_tag, provider, model, text, system_prompt, messages, error=None):
            recorded.append((caller_tag, provider, model, text))

        with patch("utils.handler_utils.create_provider_handler", return_value=handler), \
                patch("core.providers.fallback_call._put_on_record", new=put):
            out = await describe_images([IMG], tool_name="shot", user_id=None, session=SESSION)
        self.assertEqual(out, [DESC])
        self.assertEqual(recorded, [(CALLER_TAG, "p", "m", DESC)])
        self.assertEqual((handler.seen[2], handler.seen[3]), (False, "off"))
        self.assertEqual(handler.seen[1][0]["content"][1]["type"], "image_url")


class TestTheHelpers(unittest.TestCase):
    def test_image_texts_reads_both_shapes_and_blanks_become_none(self):
        self.assertEqual(image_texts(_wrapped([DESC])), [DESC])
        self.assertEqual(image_texts({IMAGE_RESULT_KEY: [IMG], IMAGE_TEXT_KEY: [DESC, "  ", None]}), [DESC, None, None])
        self.assertEqual(image_texts(_wrapped()), [])
        for v in (None, "text", [1], {"result": "x"}, {IMAGE_TEXT_KEY: "not a list"}):
            self.assertEqual(image_texts(v), [], v)

    def test_attach_puts_the_texts_beside_the_images_and_never_mutates(self):
        for value, where in ((_wrapped(), lambda r: r["result"]), ({"text": "", IMAGE_RESULT_KEY: [IMG]}, lambda r: r)):
            before = copy.deepcopy(value)
            out = attach_image_texts(value, [DESC])
            self.assertEqual(value, before)
            self.assertEqual(where(out)[IMAGE_TEXT_KEY], [DESC])
            self.assertEqual(where(out)[IMAGE_RESULT_KEY], [IMG])

    def test_attach_leaves_a_non_dict_alone(self):
        self.assertEqual(attach_image_texts("x", [DESC]), "x")

    def test_split_images_takes_the_descriptions_out_of_the_tool_message_text(self):
        for value in (_wrapped([DESC]), {"text": "", IMAGE_RESULT_KEY: [IMG], IMAGE_TEXT_KEY: [DESC]}):
            images, rest = split_images(value)
            self.assertEqual(images, [IMG])
            self.assertNotIn(IMAGE_TEXT_KEY, json.dumps(rest))
            self.assertNotIn(DESC, json.dumps(rest))


class TestTheEngine(unittest.IsolatedAsyncioTestCase):
    async def test_the_description_is_kept_beside_the_image_in_the_chunk_the_ui_and_the_record_get(self):
        with patch("core.providers.image_describer.describe_images", new=AsyncMock(return_value=[DESC])) as d:
            _, chunks = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        inner = chunks[0].result["result"]
        self.assertEqual(inner[IMAGE_TEXT_KEY], [DESC])
        self.assertEqual(inner[IMAGE_RESULT_KEY], [IMG])
        kw = d.call_args.kwargs
        self.assertEqual((kw["tool_name"], kw["session"]["provider"], kw["session"]["model"], kw["session"]["api_key"]), ("statusboard__shot", "prov", "mod", "k"))
        self.assertEqual(d.call_args.args[0], [IMG])

    async def test_the_model_gets_the_image_and_not_the_description_on_the_turn_it_arrives(self):
        with patch("core.providers.image_describer.describe_images", new=AsyncMock(return_value=[DESC])):
            msgs, _ = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        self.assertEqual(len([p for m in msgs for p in _image_parts(m)]), 1)
        for m in msgs:
            if isinstance(m.get("content"), str):
                self.assertNotIn(DESC, m["content"])
                self.assertNotIn(B64, m["content"])

    async def test_a_result_with_no_image_does_not_call_the_describer(self):
        with patch("core.providers.image_describer.describe_images", new=AsyncMock()) as d:
            await _round({"text": "just words"})
        d.assert_not_called()

    async def test_no_description_leaves_the_result_as_it_was(self):
        with patch("core.providers.image_describer.describe_images", new=AsyncMock(return_value=[None])):
            _, chunks = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        self.assertNotIn(IMAGE_TEXT_KEY, chunks[0].result["result"])

    async def test_the_setting_off_means_no_call(self):
        with patch("core.providers.image_describer.describe_images", new=AsyncMock()) as d, \
                patch("config.settings.IMAGE_DESCRIBE_ENABLED", False):
            _, chunks = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        d.assert_not_called()
        self.assertNotIn(IMAGE_TEXT_KEY, chunks[0].result["result"])

    async def test_a_bug_in_the_describer_does_not_end_the_run_and_is_logged(self):
        records = []

        class _H(logging.Handler):
            def emit(self, record):
                records.append(record)

        log = logging.getLogger("core.agent_engine")
        h = _H(level=logging.WARNING)
        log.addHandler(h)
        try:
            with patch("core.providers.image_describer.describe_images", new=AsyncMock(side_effect=ValueError("bad shape"))):
                msgs, chunks = await _round({"text": "the board", IMAGE_RESULT_KEY: [IMG]})
        finally:
            log.removeHandler(h)
        self.assertEqual(len([p for m in msgs for p in _image_parts(m)]), 1)         # the run went on and the model still got the image
        self.assertNotIn(IMAGE_TEXT_KEY, chunks[0].result["result"])
        self.assertTrue(any("Image description step failed" in r.getMessage() and "bad shape" in str(getattr(r, "error", "")) for r in records))


def _records(turn, texts):
    result = _wrapped(texts)
    return [
        _record("model_call", 1, turn, {"tool_calls": [{"id": "c1", "name": "statusboard__shot", "arguments": {}}]}, purpose=None),
        _record("tool_result", 2, turn, {"call_id": "c1", "tool_name": "statusboard__shot", "arguments": {}, "result": result}),
    ]


def _tool_json(out):
    (m,) = [m for m in out if m.get("role") == "tool"]
    return json.loads(m["content"].split("\n", 1)[1])


class TestTheReplay(unittest.TestCase):
    def test_an_earlier_turn_gets_the_description_and_a_note_and_no_image(self):
        out = records_to_messages(_records(1, [DESC]), current_turn=3)
        body = _tool_json(out)
        self.assertEqual(body["image_description"], DESC)
        self.assertEqual(body["_note"], IMAGE_NOTE)
        self.assertFalse([p for m in out for p in _image_parts(m)])
        self.assertNotIn(B64, json.dumps(out))

    def test_the_note_says_how_to_look_again(self):
        self.assertIn("Call the tool again", IMAGE_NOTE)
        self.assertIn("image_description", IMAGE_NOTE)
        self.assertIn("Call the tool again", IMAGE_NOTE_NO_DESCRIPTION)
        self.assertIn("no description", IMAGE_NOTE_NO_DESCRIPTION)

    def test_an_earlier_turn_with_no_description_is_told_so(self):
        for texts in (None, [None], []):
            body = _tool_json(records_to_messages(_records(1, texts), current_turn=3))
            self.assertEqual(body["_note"], IMAGE_NOTE_NO_DESCRIPTION)
            self.assertNotIn("image_description", body)

    def test_several_images_give_a_list_of_descriptions(self):
        two = [{"mime_type": "image/png", "data_b64": "AAAA"}, {"mime_type": "image/png", "data_b64": "BBBB"}]
        recs = _records(1, ["first", "second"])
        recs[1]["canon"]["result"] = _wrapped(["first", "second"], images=two)
        self.assertEqual(_tool_json(records_to_messages(recs, current_turn=3))["image_description"], ["first", "second"])

    def test_the_current_turn_gets_the_image_back_and_not_the_description(self):
        out = records_to_messages(_records(3, [DESC]), current_turn=3)
        self.assertEqual(len([p for m in out for p in _image_parts(m)]), 1)
        self.assertNotIn(DESC, json.dumps([m for m in out if m.get("role") == "tool"]))

    def test_a_result_with_no_image_is_replayed_as_before(self):
        recs = _records(1, None)
        recs[1]["canon"]["result"] = {"ok": True, "result": {"text": "plain"}, "metadata": {}}
        body = _tool_json(records_to_messages(recs, current_turn=3))
        self.assertEqual(body["result"], {"text": "plain"})
        self.assertNotIn("_note", body)


if __name__ == "__main__":
    unittest.main()
