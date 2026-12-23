# tests/test_capability_registry_deepseek_unit.py
"""
TR-05: the capability registry did not know DeepSeek or Moonshot (Kimi).

Found live on 2026-11-26: a DeepSeek turn was compressed by the context-budget watchdog at about 7,000 tokens, because the
registry had no entry for `deepseek-flash` and the watchdog then assumes 8,192 tokens, while the model's real window is
1,048,576. LiteLLM's public data carries the real number for both providers; the registry's two provider maps simply never
listed them (the native map and the LiteLLM-tag map), so the merge skipped every entry.

Covers:
  1. the registry merge: DeepSeek and Moonshot entries are registered under their own provider with the real windows, the
     routing prefix is stripped, the LiteLLM gateway copy keeps its full key, and a provider that is still not mapped is skipped;
  2. DeepSeek's own model list (GET /models): the context window and the display name are read;
  3. the watchdog now sees the real window for such a model (no fallback, so no early compression).

No network: LiteLLM-shaped data is synthetic.

Run with:
    pytest tests/test_capability_registry_deepseek_unit.py -v
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

SAMPLE = {
    "deepseek-flash": {
        "litellm_provider": "deepseek", "mode": "chat", "max_input_tokens": 1000000, "max_output_tokens": 393216,
        "input_cost_per_token": 3e-07, "output_cost_per_token": 1.2e-06,
        "supports_function_calling": True, "supports_reasoning": True,
    },
    "deepseek/deepseek-chat": {
        "litellm_provider": "deepseek", "mode": "chat", "max_input_tokens": 131072, "max_output_tokens": 8192,
        "input_cost_per_token": 2.8e-07, "output_cost_per_token": 4.2e-07, "supports_function_calling": True,
    },
    "moonshot/kimi-k3": {
        "litellm_provider": "moonshot", "mode": "chat", "max_input_tokens": 1048576, "max_output_tokens": 1048576,
        "input_cost_per_token": 3e-06, "output_cost_per_token": 1.5e-05, "supports_function_calling": True,
        "supports_reasoning": True,
    },
    "some-other-provider-model": {
        "litellm_provider": "not_a_provider_we_map", "mode": "chat", "max_input_tokens": 1000,
    },
}


class TestMergeKnowsDeepSeekAndMoonshot(unittest.TestCase):
    def setUp(self):
        import core.providers.capability_registry as cr
        self.cr = cr
        cr._registry.clear()
        cr._provider_caps.clear()
        cr._merge_litellm(SAMPLE)

    def test_a_bare_keyed_deepseek_model_has_its_real_window(self):
        cap = self.cr.get_model("deepseek", "deepseek-flash")
        self.assertIsNotNone(cap)
        self.assertEqual((cap.max_context_tokens, cap.max_output_tokens), (1000000, 393216))
        self.assertTrue(cap.supports_tool_calls)
        self.assertTrue(cap.supports_reasoning)
        self.assertEqual((cap.cost_per_input_token, cap.cost_per_output_token), (3e-07, 1.2e-06))

    def test_the_routing_prefix_is_stripped_for_the_native_entry(self):
        self.assertEqual(self.cr.get_model("deepseek", "deepseek-chat").max_context_tokens, 131072)
        self.assertIsNone(self.cr.get_model("deepseek", "deepseek/deepseek-chat"))
        self.assertEqual(self.cr.get_model("moonshot", "kimi-k3").max_context_tokens, 1048576)
        self.assertIsNone(self.cr.get_model("moonshot", "moonshot/kimi-k3"))

    def test_the_gateway_copy_keeps_the_full_routing_key(self):
        self.assertIsNotNone(self.cr.get_model("litellm", "moonshot/kimi-k3"))
        self.assertIsNotNone(self.cr.get_model("litellm", "deepseek/deepseek-chat"))

    def test_the_two_providers_are_listed_and_a_provider_that_is_not_mapped_is_still_skipped(self):
        self.assertIn("deepseek", self.cr.get_providers())
        self.assertIn("moonshot", self.cr.get_providers())
        self.assertEqual({c.model for c in self.cr.get_by_provider("deepseek")}, {"deepseek-chat", "deepseek-flash"})
        self.assertEqual({c.model for c in self.cr.get_by_provider("moonshot")}, {"kimi-k3"})
        self.assertFalse([c for c in self.cr.get_all() if c.model == "some-other-provider-model"])

    def test_both_providers_have_a_cache_folder(self):
        self.assertEqual(self.cr._PROVIDER_FOLDER_MAP["deepseek"], "deepseek")
        self.assertEqual(self.cr._PROVIDER_FOLDER_MAP["moonshot"], "moonshot")
        self.assertEqual(self.cr._LITELLM_PROVIDER_MAP["deepseek"], "deepseek")
        self.assertEqual(self.cr._LITELLM_PROVIDER_MAP["moonshot"], "moonshot")

    def test_a_native_model_that_was_already_known_keeps_its_own_window(self):
        self.cr._registry.clear()
        self.cr._register(self.cr.ModelCapability(provider="deepseek", model="deepseek-flash", max_context_tokens=1048576))
        self.cr._merge_litellm(SAMPLE)
        cap = self.cr.get_model("deepseek", "deepseek-flash")
        self.assertEqual(cap.max_context_tokens, 1048576, "an exact value already there is not replaced by LiteLLM's rounder one")
        self.assertEqual(cap.cost_per_input_token, 3e-07, "prices are still overlaid")


class TestTheWatchdogSeesTheRealWindow(unittest.TestCase):
    def test_a_deepseek_conversation_over_the_old_fallback_is_not_compressed(self):
        import core.providers.capability_registry as cr
        from core.agent_engine import AgentEngine
        cr._registry.clear()
        cr._provider_caps.clear()
        cr._merge_litellm(SAMPLE)
        engine = SimpleNamespace(provider="deepseek", model="deepseek-flash", _COMPRESS_KEEP_RECENT=4)
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        for i in range(6):                      # about 9,000 tokens: over 85% of the old 8,192 fallback
            messages.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "http_get", "arguments": "{}"}}]})
            messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "word " * 1500})
        before = list(messages)
        AgentEngine._compress_history_if_needed(engine, messages)
        self.assertEqual(messages, before, "1,000,000 tokens of room: nothing to compress")

    def test_without_an_entry_the_old_fallback_still_applies(self):
        import core.providers.capability_registry as cr
        from core.agent_engine import AgentEngine
        cr._registry.clear()
        engine = SimpleNamespace(provider="deepseek", model="deepseek-flash", _COMPRESS_KEEP_RECENT=4)
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        for i in range(6):
            messages.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "http_get", "arguments": "{}"}}]})
            messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "word " * 1500})
        n = len(messages)
        AgentEngine._compress_history_if_needed(engine, messages)
        self.assertLess(len(messages), n)


class TestDeepSeekModelList(unittest.IsolatedAsyncioTestCase):
    """GET /models returns the context window, the output limit and a display name (DeepSeek's API reference)."""

    def setUp(self):
        import providers.capability.deepseek.provider_api as api
        self.api = api
        self.addCleanup(setattr, api, "_TRANSPORT", None)

    def _serve(self, payload):
        self.api._TRANSPORT = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))

    async def test_the_context_window_and_the_display_name_are_read(self):
        self._serve({"object": "list", "data": [
            {"id": "deepseek-flash", "object": "model", "owned_by": "deepseek", "name": "DeepSeek-V4.1-Flash",
             "context_window": 1048576, "max_output_tokens": 393216},
            {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek", "name": "DeepSeek-V4-Pro",
             "context_window": 1048576}]})
        models = await self.api.list_models(api_key="k")
        self.assertEqual([(m.model_id, m.display_name, m.context_window) for m in models],
                         [("deepseek-flash", "DeepSeek-V4.1-Flash", 1048576), ("deepseek-v4-pro", "DeepSeek-V4-Pro", 1048576)])

    async def test_a_model_without_a_window_is_unknown_not_zero(self):
        self._serve({"data": [{"id": "a"}, {"id": "b", "context_window": 0}, {"id": "c", "context_window": "big"},
                              {"id": "d", "context_window": True}]})
        models = await self.api.list_models(api_key="k")
        self.assertEqual([(m.model_id, m.context_window, m.display_name) for m in models],
                         [("a", None, "a"), ("b", None, "b"), ("c", None, "c"), ("d", None, "d")])


if __name__ == "__main__":
    unittest.main()
