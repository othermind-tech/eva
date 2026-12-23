# tests/test_ollama_replay_unit.py
"""
TR-04 (2026-11-18): Ollama and Ollama Cloud on the replay record.

Probed live on a local Ollama server (qwen3:8b), raw HTTP:
  * native /api/chat (the "ollama" handler): the model's thinking comes back under ``thinking``; replaying it under
    that name made the model recall a code it had chosen only in its thinking (3 of 3 runs, once with a code only the
    thinking held); the other field name ``reasoning`` was accepted and ignored.
  * OpenAI-compatible /v1 (what the "ollama_cloud" handler uses): the model's reasoning comes back under
    ``message.reasoning``; replaying it under ``reasoning`` was used; ``reasoning_content`` and ``thinking`` were
    accepted but had no effect. Not verified against the hosted ollama.com endpoint (no API key).
These tests pin what the handlers do with those facts, with no network.

Run with:
    pytest tests/test_ollama_replay_unit.py -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from providers.replay import REASONING_KEY, REPLAY_KEY, policy_for
from test_replay_record_unit import ALL_HANDLERS, NARRATION, REASON, _history  # noqa: E402


def _cap(name):
    return [c for c in ALL_HANDLERS if c.name == name][0]


def _assistants(sent):
    return [m for m in sent if isinstance(m, dict) and m.get("role") == "assistant"]


class TestOllamaCloud(unittest.IsolatedAsyncioTestCase):
    async def test_the_reasoning_goes_back_under_reasoning(self):
        (assistant,) = _assistants(await _cap("ollama_cloud").sent(_history()))
        self.assertEqual(assistant["reasoning"], REASON)
        self.assertEqual(assistant["content"], NARRATION)
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")

    async def test_the_other_field_names_are_not_used(self):
        sent = json.dumps(await _cap("ollama_cloud").sent(_history()), default=str)
        self.assertNotIn("reasoning_content", sent)
        self.assertNotIn('"thinking"', sent)

    async def test_no_reasoning_means_no_field_and_no_filler(self):
        (assistant,) = _assistants(await _cap("ollama_cloud").sent(_history(reasoning="")))
        self.assertNotIn("reasoning", assistant)

    async def test_private_keys_never_reach_the_provider(self):
        sent = json.dumps(await _cap("ollama_cloud").sent(_history()), default=str)
        self.assertNotIn(REPLAY_KEY, sent)
        self.assertNotIn("some_other", sent)

    async def test_another_providers_wire_message_is_never_sent(self):
        record = {"provider": "deepseek", "model": "deepseek-v4", "wire": {"role": "assistant", "reasoning_content": "wire only"}}
        sent = json.dumps(await _cap("ollama_cloud").sent(_history(record=record)), default=str)
        self.assertNotIn("wire only", sent)
        self.assertIn(REASON, sent)

    async def test_the_callers_history_is_not_modified(self):
        history = _history()
        before = copy.deepcopy(history)
        await _cap("ollama_cloud").sent(history)
        self.assertEqual(history, before)
        self.assertEqual(history[1][REASONING_KEY], REASON)

    async def test_a_plain_assistant_message_carries_it_too(self):
        history = [{"role": "user", "content": "hi"},
                   {"role": "assistant", "content": "hello", REASONING_KEY: "The user greeted me."},
                   {"role": "user", "content": "again"}]
        (assistant,) = _assistants(await _cap("ollama_cloud").sent(history))
        self.assertEqual(assistant["reasoning"], "The user greeted me.")


class TestNativeOllama(unittest.IsolatedAsyncioTestCase):
    """Unchanged by TR-04; pinned because the live probe confirmed it."""

    async def test_the_thinking_goes_back_under_thinking_and_the_wrong_name_is_not_used(self):
        (assistant,) = _assistants(await _cap("ollama").sent(_history()))
        self.assertEqual(assistant["thinking"], REASON)
        self.assertNotIn("reasoning", assistant)
        self.assertNotIn("reasoning_content", assistant)

    async def test_no_thinking_means_no_field_and_no_filler(self):
        (assistant,) = _assistants(await _cap("ollama").sent(_history(reasoning="")))
        self.assertNotIn("thinking", assistant)

    def test_the_policy(self):
        p = policy_for("ollama")
        self.assertEqual((p.reasoning_field, p.filler, p.use_wire), ("thinking", None, False))


if __name__ == "__main__":
    unittest.main()
