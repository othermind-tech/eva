# tests/test_groq_replay_unit.py
"""
TR-04 (2026-11-18): Groq on the replay record.

Probed live against Groq's real API (raw SDK, gpt-oss-20b and qwen3.8-27b, 9 runs):
  * an assistant message takes the model's reasoning back under ``reasoning``; ``reasoning_content`` and ``thinking``
    are rejected with HTTP 400 ("property ... is unsupported");
  * a reasoning model accepts the field on a plain assistant message and on a tool-round one;
  * a model that does not reason (allam-2-7b) rejects it with HTTP 400 ("reasoning is not supported with this model"),
    and history can come from another provider that reasoned;
  * the model USES the replayed reasoning: asked to pick a code in its private reasoning and recall it after a tool
    round, the model that got its reasoning back recalled it in 5 of 5 runs where the reasoning held a code, the one
    without it in 0 of 5.
So providers/replay.py lists a "groq" policy, and the Groq handler uses it only for a model the capability registry
says reasons (an unknown model gets no reasoning: a rejected request is worse than a missing hint).

The facts above come from the live probes; these tests pin what the code does with them, with no network.

Run with:
    pytest tests/test_groq_replay_unit.py -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

from providers.replay import NONE, REASONING_KEY, REPLAY_KEY, policy_for
from test_replay_record_unit import _Capture, _build_groq, _kwargs_messages, _history, NARRATION, REASON  # noqa: E402

REASONING_MODEL = "openai/gpt-oss-20b"
QWEN_MODEL = "qwen/qwen3.8-27b"
PLAIN_MODEL = "llama-3.3-70b-versatile"          # the registry says: does not reason
UNKNOWN_MODEL = "allam-2-7b"                      # the registry has no entry


# What the capability registry answers, fixed here so the tests do not depend on whether the registry happens to be
# loaded (it is filled from LiteLLM and the providers' model lists at server start, and other tests change it).
_REGISTRY = {
    REASONING_MODEL: SimpleNamespace(supports_reasoning=True),
    QWEN_MODEL: SimpleNamespace(supports_reasoning=True),
    "openai/gpt-oss-120b": SimpleNamespace(supports_reasoning=True),
    "openai/gpt-oss-safeguard-20b": SimpleNamespace(supports_reasoning=True),
    PLAIN_MODEL: SimpleNamespace(supports_reasoning=False),
}


class _FixedRegistry(unittest.TestCase):
    """Mixin: every test in the class sees the fixed registry above."""

    def setUp(self):
        super().setUp()
        patcher = patch("core.providers.capability_registry.get_model", side_effect=lambda provider, model: _REGISTRY.get(model))
        patcher.start()
        self.addCleanup(patcher.stop)


def _groq(model):
    return _Capture("groq", lambda **cfg: _build_groq(model=model, **cfg), _kwargs_messages)


def _assistants(sent):
    return [m for m in sent if isinstance(m, dict) and m.get("role") == "assistant"]


class TestThePolicy(unittest.TestCase):
    def test_groq_takes_reasoning_back_under_the_field_called_reasoning(self):
        p = policy_for("groq")
        self.assertEqual((p.reasoning_field, p.filler, p.use_wire), ("reasoning", None, False))

    def test_no_filler_because_groq_does_not_require_the_field(self):
        self.assertIsNone(policy_for("groq").filler)


class TestWhichModelsGetIt(_FixedRegistry):
    def test_models_the_registry_says_reason_get_the_policy(self):
        from providers.handlers.groq_handler import _replay_policy_for_model
        for model in (REASONING_MODEL, QWEN_MODEL, "openai/gpt-oss-120b", "openai/gpt-oss-safeguard-20b"):
            self.assertEqual(_replay_policy_for_model(model).reasoning_field, "reasoning", model)

    def test_a_model_that_does_not_reason_gets_none(self):
        from providers.handlers.groq_handler import _replay_policy_for_model
        self.assertIs(_replay_policy_for_model(PLAIN_MODEL), NONE)

    def test_a_model_the_registry_does_not_know_gets_none(self):
        from providers.handlers.groq_handler import _replay_policy_for_model
        self.assertIs(_replay_policy_for_model(UNKNOWN_MODEL), NONE)
        self.assertIs(_replay_policy_for_model("never-heard-of-it"), NONE)

    def test_a_failing_registry_lookup_fails_closed(self):
        from providers.handlers.groq_handler import _replay_policy_for_model
        with patch("core.providers.capability_registry.get_model", side_effect=RuntimeError("boom")):
            self.assertIs(_replay_policy_for_model(REASONING_MODEL), NONE)

    def test_the_handler_decides_once_when_it_is_built(self):
        cap = _groq(REASONING_MODEL)
        handler, _patcher, _mock = cap.build()
        self.assertEqual(handler._replay_policy.reasoning_field, "reasoning")
        handler2, _p, _m = _groq(PLAIN_MODEL).build()
        self.assertIs(handler2._replay_policy, NONE)


class TestTheRequest(_FixedRegistry, unittest.IsolatedAsyncioTestCase):
    async def test_a_reasoning_model_gets_the_reasoning_back_under_reasoning(self):
        for model in (REASONING_MODEL, QWEN_MODEL):
            with self.subTest(model=model):
                (assistant,) = _assistants(await _groq(model).sent(_history()))
                self.assertEqual(assistant["reasoning"], REASON)
                self.assertEqual(assistant["content"], NARRATION)
                self.assertTrue(assistant["tool_calls"])

    async def test_the_other_field_names_groq_rejects_are_never_used(self):
        sent = json.dumps(await _groq(REASONING_MODEL).sent(_history()), default=str)
        self.assertNotIn("reasoning_content", sent)
        self.assertNotIn('"thinking"', sent)

    async def test_a_plain_assistant_message_carries_it_too(self):
        history = [{"role": "user", "content": "hi"},
                   {"role": "assistant", "content": "hello", REASONING_KEY: "The user greeted me."},
                   {"role": "user", "content": "again"}]
        (assistant,) = _assistants(await _groq(REASONING_MODEL).sent(history))
        self.assertEqual(assistant["reasoning"], "The user greeted me.")

    async def test_no_reasoning_means_no_field_and_no_filler(self):
        (assistant,) = _assistants(await _groq(REASONING_MODEL).sent(_history(reasoning="")))
        self.assertNotIn("reasoning", assistant)

    async def test_whitespace_only_reasoning_is_not_sent(self):
        (assistant,) = _assistants(await _groq(REASONING_MODEL).sent(_history(reasoning="   \n ")))
        self.assertNotIn("reasoning", assistant)

    async def test_reasoning_from_another_providers_model_is_forwarded_to_a_reasoning_groq_model(self):
        record = {"provider": "deepseek", "model": "deepseek-v4", "wire": {"role": "assistant", "reasoning_content": "wire only"}}
        (assistant,) = _assistants(await _groq(REASONING_MODEL).sent(_history(record=record)))
        self.assertEqual(assistant["reasoning"], REASON)           # the portable text, never another provider's wire message
        self.assertNotIn("wire only", json.dumps(assistant))

    async def test_a_model_that_does_not_reason_never_receives_the_field(self):
        for model in (PLAIN_MODEL, UNKNOWN_MODEL):
            with self.subTest(model=model):
                sent = await _groq(model).sent(_history())
                self.assertNotIn(REASON, json.dumps(sent, default=str))
                for assistant in _assistants(sent):
                    self.assertNotIn("reasoning", assistant)

    async def test_private_keys_are_still_removed(self):
        sent = json.dumps(await _groq(REASONING_MODEL).sent(_history()), default=str)
        self.assertNotIn(REPLAY_KEY, sent)
        self.assertNotIn("some_other", sent)

    async def test_narration_and_the_tool_call_survive(self):
        (assistant,) = _assistants(await _groq(REASONING_MODEL).sent(_history()))
        self.assertEqual(assistant["content"], NARRATION)
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")

    async def test_the_callers_history_is_not_modified(self):
        history = _history()
        before = copy.deepcopy(history)
        await _groq(REASONING_MODEL).sent(history)
        self.assertEqual(history, before)
        self.assertEqual(history[1][REASONING_KEY], REASON)         # the loop keeps it for the next step

    async def test_every_assistant_message_of_a_longer_run_keeps_its_own_reasoning(self):
        def round_(call_id, reason):
            return [{"role": "assistant", "content": None, REASONING_KEY: reason,
                     "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": call_id, "name": "read_file", "content": "{}"}]
        history = [{"role": "user", "content": "go"}, *round_("c1", "first thoughts"), *round_("c2", "second thoughts")]
        got = [a["reasoning"] for a in _assistants(await _groq(REASONING_MODEL).sent(history))]
        self.assertEqual(got, ["first thoughts", "second thoughts"])


if __name__ == "__main__":
    unittest.main()
