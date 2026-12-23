# tests/test_provider_balance_unit.py
"""
TR-11: provider account balance -- GET /providers/{provider}/balance and the service behind it (providers/balance.py).

What is covered:
  * the provider layer: Ollama Cloud's balance call parses both response shapes (dollars and legacy percent windows),
    and every provider error carries its HTTP status and Retry-After;
  * the normalised answer for Kimi, DeepSeek and Ollama Cloud (a single currency gives one number, several are never
    added together, "usable" follows each provider's own rule);
  * providers with no balance API (OpenAI, Anthropic, local Ollama, everything else) answer supported=False with a
    reason, never an error, and never call a provider;
  * the one-minute cache, a separate cache per key, a stale figure when the provider cannot be reached, and that a
    rejected key is never answered from the cache;
  * errors: a missing or rejected key is 424 (never 401, which the frontend reads as an expired EVA session), a rate
    limit is 429 with Retry-After, anything else 502;
  * the API key is never part of an answer, an error or a cache key;
  * the endpoint function: 404 for an unknown provider, no key needed for an unsupported one, 424 without a key.

Run with:
    pytest tests/test_provider_balance_unit.py -v
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from providers import balance
from providers.capability.base import ProviderAPIError, ProviderKeyError

KEY = "sk-balance-test-0123456789"


def api_error(status, retry_after=None, message="boom"):
    err = ProviderAPIError(message)
    err.status_code, err.retry_after = status, retry_after
    return err


class _Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class BalanceTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        balance.clear_cache()
        self.clock = _Clock()
        patcher = patch.object(balance, "_now", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(balance.clear_cache)


# --------------------------------------------------------------------------------------------------------
# 1. the provider layer
# --------------------------------------------------------------------------------------------------------

class TestOllamaCloudBalanceCall(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import providers.capability.ollama_cloud.provider_api as api
        self.api = api
        self.addCleanup(setattr, api, "_TRANSPORT", None)

    def _serve(self, response):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((str(request.url), request.headers.get("authorization")))
            return response

        self.api._TRANSPORT = httpx.MockTransport(handler)
        return seen

    async def test_the_dollar_shape(self):
        seen = self._serve(httpx.Response(200, json={
            "included": {"balance_usd": 12.5, "allowance_usd": 20, "period": {"from": "2026-11-01T00:00:00Z", "until": "2026-12-01T00:00:00Z"}},
            "purchased": {"balance_usd": 3.25}}))
        out = await self.api.get_balance(api_key=KEY)
        self.assertEqual(out, {"shape": "usd", "included_usd": 12.5, "allowance_usd": 20.0, "purchased_usd": 3.25,
                               "period_from": "2026-11-01T00:00:00Z", "period_until": "2026-12-01T00:00:00Z"})
        self.assertEqual(seen, [("https://ollama.com/api/balance", f"Bearer {KEY}")])

    async def test_the_legacy_percent_shape(self):
        self._serve(httpx.Response(200, json={
            "included": {"session": {"remaining_percent": 80, "resets_at": "2026-11-13T20:00:00Z"},
                         "weekly": {"remaining_percent": 35.5, "resets_at": "2026-11-17T00:00:00Z"}},
            "purchased": {"balance_usd": 0}}))
        out = await self.api.get_balance(api_key=KEY)
        self.assertEqual(out["shape"], "legacy")
        self.assertEqual(out["session"], {"remaining_percent": 80.0, "resets_at": "2026-11-13T20:00:00Z"})
        self.assertEqual(out["weekly"]["remaining_percent"], 35.5)
        self.assertEqual(out["purchased_usd"], 0.0)

    async def test_an_unrecognised_body_is_reported_as_unknown(self):
        self._serve(httpx.Response(200, json={"something": "else"}))
        self.assertEqual((await self.api.get_balance(api_key=KEY))["shape"], "unknown")

    async def test_errors_carry_the_status_and_retry_after_and_hide_the_key(self):
        self._serve(httpx.Response(429, headers={"Retry-After": "12"}, text=f"slow down {KEY}"))
        with self.assertRaises(ProviderAPIError) as ctx:
            await self.api.get_balance(api_key=KEY)
        self.assertEqual((ctx.exception.status_code, ctx.exception.retry_after), (429, 12))
        self.assertNotIn(KEY, str(ctx.exception))
        self._serve(httpx.Response(401, text="no"))
        with self.assertRaises(ProviderAPIError) as ctx:
            await self.api.get_balance(api_key=KEY)
        self.assertEqual((ctx.exception.status_code, ctx.exception.retry_after), (401, None))

    async def test_no_key_raises_provider_key_error(self):
        with patch.object(self.api._credentials, "resolve_api_key", return_value=""):
            with self.assertRaises(ProviderKeyError):
                await self.api.get_balance()


class TestKimiAndDeepSeekErrorsCarryTheStatus(unittest.IsolatedAsyncioTestCase):
    async def test_both_modules_set_status_and_retry_after(self):
        import providers.capability.deepseek.provider_api as ds
        import providers.capability.moonshot.provider_api as ms
        for api, path in ((ms, "/v1/users/me/balance"), (ds, "/user/balance")):
            self.addCleanup(setattr, api, "_TRANSPORT", None)
            api._TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(429, headers={"retry-after": "7"}, text=f"x {KEY}"))
            with self.assertRaises(ProviderAPIError) as ctx:
                await api.get_balance(api_key=KEY)
            self.assertEqual((ctx.exception.status_code, ctx.exception.retry_after), (429, 7), api.__name__)
            self.assertNotIn(KEY, str(ctx.exception))


# --------------------------------------------------------------------------------------------------------
# 2. the normalised answer
# --------------------------------------------------------------------------------------------------------

class TestKimi(BalanceTestCase):
    async def test_a_normal_answer(self):
        with patch("providers.capability.moonshot.provider_api.get_balance",
                   AsyncMock(return_value={"available": 9.95, "voucher": 4.97, "cash": 4.98})):
            out = await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual((out["provider"], out["supported"], out["available"], out["currency"], out["usable"]),
                         ("moonshot", True, 9.95, "USD", True))
        self.assertEqual(out["details"], {"voucher_usd": 4.97, "cash_usd": 4.98})
        self.assertEqual((out["source"], out["stale"], out["reason"]), ("provider_api", False, None))
        self.assertRegex(out["as_of"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    async def test_zero_or_negative_means_calls_will_fail(self):
        for value in (0.0, -1.5):
            balance.clear_cache()
            with patch("providers.capability.moonshot.provider_api.get_balance",
                       AsyncMock(return_value={"available": value, "voucher": 0.0, "cash": value})):
                self.assertIs((await balance.get_balance("moonshot", api_key=KEY))["usable"], False, value)

    async def test_a_missing_figure_is_unknown_not_false(self):
        with patch("providers.capability.moonshot.provider_api.get_balance",
                   AsyncMock(return_value={"available": None, "voucher": None, "cash": None})):
            out = await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual((out["available"], out["usable"]), (None, None))


class TestDeepSeek(BalanceTestCase):
    async def test_one_currency_gives_one_number(self):
        raw = {"is_available": True, "balances": [{"currency": "USD", "total": 4.99, "granted": 0.0, "topped_up": 4.99}]}
        with patch("providers.capability.deepseek.provider_api.get_balance", AsyncMock(return_value=raw)):
            out = await balance.get_balance("deepseek", api_key=KEY)
        self.assertEqual((out["available"], out["currency"], out["usable"]), (4.99, "USD", True))
        self.assertEqual(out["details"]["balances"], raw["balances"])

    async def test_several_currencies_are_never_added_together(self):
        raw = {"is_available": True, "balances": [{"currency": "CNY", "total": 100.0, "granted": 0.0, "topped_up": 100.0},
                                                  {"currency": "USD", "total": 5.0, "granted": 5.0, "topped_up": 0.0}]}
        with patch("providers.capability.deepseek.provider_api.get_balance", AsyncMock(return_value=raw)):
            out = await balance.get_balance("deepseek", api_key=KEY)
        self.assertEqual((out["available"], out["currency"]), (None, None))
        self.assertEqual([b["currency"] for b in out["details"]["balances"]], ["CNY", "USD"])

    async def test_usable_follows_the_providers_own_flag(self):
        raw = {"is_available": False, "balances": [{"currency": "USD", "total": 0.0, "granted": 0.0, "topped_up": 0.0}]}
        with patch("providers.capability.deepseek.provider_api.get_balance", AsyncMock(return_value=raw)):
            out = await balance.get_balance("deepseek", api_key=KEY)
        self.assertIs(out["usable"], False)


class TestOllamaCloud(BalanceTestCase):
    async def _read(self, raw):
        with patch("providers.capability.ollama_cloud.provider_api.get_balance", AsyncMock(return_value=raw)):
            return await balance.get_balance("ollama_cloud", api_key=KEY)

    async def test_dollars_are_included_plus_purchased(self):
        out = await self._read({"shape": "usd", "included_usd": 12.5, "allowance_usd": 20.0, "purchased_usd": 3.25,
                                "period_from": "a", "period_until": "b"})
        self.assertEqual((out["available"], out["currency"], out["usable"]), (15.75, "USD", True))
        self.assertEqual(out["details"]["plan"], "usd")
        self.assertEqual(out["details"]["allowance_usd"], 20.0)

    async def test_nothing_left_is_not_usable(self):
        out = await self._read({"shape": "usd", "included_usd": 0.0, "allowance_usd": 0.0, "purchased_usd": 0.0,
                                "period_from": None, "period_until": None})
        self.assertEqual((out["available"], out["usable"]), (0.0, False))

    async def test_only_one_part_reported(self):
        out = await self._read({"shape": "usd", "included_usd": 2.0, "allowance_usd": None, "purchased_usd": None,
                                "period_from": None, "period_until": None})
        self.assertEqual(out["available"], 2.0)

    async def test_the_legacy_percent_plan_has_no_dollar_figure(self):
        out = await self._read({"shape": "legacy", "session": {"remaining_percent": 80.0, "resets_at": "t1"},
                                "weekly": {"remaining_percent": 0.0, "resets_at": "t2"}, "purchased_usd": 0.0})
        self.assertEqual((out["available"], out["currency"], out["usable"]), (None, None, True))
        self.assertEqual(out["details"]["plan"], "legacy_percent")
        self.assertEqual(out["details"]["session"]["resets_at"], "t1")

    async def test_the_legacy_plan_with_every_window_empty_is_not_usable(self):
        out = await self._read({"shape": "legacy", "session": {"remaining_percent": 0.0, "resets_at": "t1"},
                                "weekly": {"remaining_percent": 0.0, "resets_at": "t2"}, "purchased_usd": 0.0})
        self.assertIs(out["usable"], False)

    async def test_purchased_credit_keeps_a_legacy_plan_usable(self):
        out = await self._read({"shape": "legacy", "session": {"remaining_percent": 0.0, "resets_at": "t1"},
                                "weekly": None, "purchased_usd": 2.5})
        self.assertIs(out["usable"], True)

    async def test_an_unknown_shape_is_unknown_not_false(self):
        out = await self._read({"shape": "unknown", "purchased_usd": None})
        self.assertEqual((out["available"], out["usable"]), (None, None))


class TestProvidersWithoutABalanceApi(BalanceTestCase):
    async def test_each_answers_supported_false_with_a_reason_and_calls_nothing(self):
        readers = {name: AsyncMock() for name in balance._READERS}
        with patch.dict(balance._READERS, readers):
            for provider in ("openai", "anthropic", "ollama", "groq", "mistral", "together", "xai"):
                out = await balance.get_balance(provider)       # no key given, none needed
                self.assertFalse(out["supported"], provider)
                self.assertTrue(out["reason"], provider)
                self.assertEqual((out["source"], out["available"], out["currency"], out["usable"], out["as_of"]),
                                 ("none", None, None, None, None), provider)
        for reader in readers.values():
            reader.assert_not_called()

    async def test_the_reasons_name_where_the_balance_can_be_seen(self):
        self.assertIn("platform.openai.com", balance.unsupported_answer("openai")["reason"])
        self.assertIn("Claude Console", balance.unsupported_answer("anthropic")["reason"])
        self.assertIn("no billing", balance.unsupported_answer("ollama")["reason"])

    async def test_has_balance_api_knows_exactly_three_providers(self):
        self.assertEqual({p for p in ("moonshot", "deepseek", "ollama_cloud", "openai", "anthropic", "groq", "ollama", "mistral")
                          if balance.has_balance_api(p)}, {"moonshot", "deepseek", "ollama_cloud"})


# --------------------------------------------------------------------------------------------------------
# 3. cache and stale figures
# --------------------------------------------------------------------------------------------------------

RAW = {"available": 9.0, "voucher": 4.0, "cash": 5.0}


class TestCache(BalanceTestCase):
    async def test_a_second_call_within_a_minute_does_not_ask_the_provider(self):
        read = AsyncMock(return_value=RAW)
        with patch("providers.capability.moonshot.provider_api.get_balance", read):
            first = await balance.get_balance("moonshot", api_key=KEY)
            self.clock.t += 59
            second = await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual(read.await_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(second["as_of"], first["as_of"])

    async def test_after_a_minute_it_asks_again(self):
        read = AsyncMock(return_value=RAW)
        with patch("providers.capability.moonshot.provider_api.get_balance", read):
            first = await balance.get_balance("moonshot", api_key=KEY)
            self.clock.t += balance.CACHE_SECONDS + 1
            second = await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual(read.await_count, 2)
        self.assertNotEqual(first["as_of"], second["as_of"])

    async def test_each_key_and_each_provider_has_its_own_entry(self):
        read = AsyncMock(return_value=RAW)
        with patch("providers.capability.moonshot.provider_api.get_balance", read):
            await balance.get_balance("moonshot", api_key=KEY)
            await balance.get_balance("moonshot", api_key=KEY + "-other")
        self.assertEqual(read.await_count, 2)

    async def test_the_cache_never_holds_the_key(self):
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            await balance.get_balance("moonshot", api_key=KEY)
        self.assertNotIn(KEY, repr(balance._CACHE))

    async def test_the_caller_cannot_change_what_is_cached(self):
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            first = await balance.get_balance("moonshot", api_key=KEY)
            first["available"] = 123456.0
            first["details"]["cash_usd"] = 0.0
            again = await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual(again["available"], 9.0)

    async def test_a_rate_limit_after_a_good_read_serves_the_old_figure_marked_stale(self):
        good = AsyncMock(return_value=RAW)
        with patch("providers.capability.moonshot.provider_api.get_balance", good):
            first = await balance.get_balance("moonshot", api_key=KEY)
        self.clock.t += 600
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(side_effect=api_error(429, 5))):
            out = await balance.get_balance("moonshot", api_key=KEY)
        self.assertTrue(out["stale"])
        self.assertEqual((out["available"], out["as_of"]), (first["available"], first["as_of"]))

    async def test_a_network_failure_after_a_good_read_is_stale_too(self):
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            await balance.get_balance("moonshot", api_key=KEY)
        self.clock.t += 600
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(side_effect=httpx.ConnectError("down"))):
            self.assertTrue((await balance.get_balance("moonshot", api_key=KEY))["stale"])

    async def test_a_rejected_key_is_never_answered_from_the_cache(self):
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            await balance.get_balance("moonshot", api_key=KEY)
        self.clock.t += 600
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(side_effect=api_error(401))):
            with self.assertRaises(balance.BalanceError) as ctx:
                await balance.get_balance("moonshot", api_key=KEY)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (424, "EVA_KEY_REJECTED"))


# --------------------------------------------------------------------------------------------------------
# 4. errors
# --------------------------------------------------------------------------------------------------------

class TestErrors(BalanceTestCase):
    async def _fail(self, exc, provider="moonshot"):
        target = {"moonshot": "providers.capability.moonshot.provider_api.get_balance",
                  "deepseek": "providers.capability.deepseek.provider_api.get_balance",
                  "ollama_cloud": "providers.capability.ollama_cloud.provider_api.get_balance"}[provider]
        with patch(target, AsyncMock(side_effect=exc)):
            with self.assertRaises(balance.BalanceError) as ctx:
                await balance.get_balance(provider, api_key=KEY)
        return ctx.exception

    async def test_a_missing_key_is_424_not_configured(self):
        with patch.object(balance.credentials, "resolve_api_key", return_value=""):
            with self.assertRaises(balance.BalanceError) as ctx:
                await balance.get_balance("moonshot")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (424, "EVA_KEY_NOT_CONFIGURED"))

    async def test_the_provider_reporting_no_key_is_the_same_error(self):
        err = await self._fail(ProviderKeyError("none"))
        self.assertEqual((err.status, err.code), (424, "EVA_KEY_NOT_CONFIGURED"))

    async def test_a_rejected_key_is_424_never_401(self):
        for status in (401, 403):
            for provider in ("moonshot", "deepseek", "ollama_cloud"):
                err = await self._fail(api_error(status), provider)
                self.assertEqual((err.status, err.code), (424, "EVA_KEY_REJECTED"), (status, provider))

    async def test_a_rate_limit_without_an_earlier_figure_is_429_with_retry_after(self):
        err = await self._fail(api_error(429, 12), "ollama_cloud")
        self.assertEqual((err.status, err.code, err.retry_after), (429, "EVA_BALANCE_RATE_LIMITED", 12))

    async def test_anything_else_is_502(self):
        for exc in (api_error(500), api_error(None), httpx.ReadTimeout("slow"), RuntimeError("odd"), ValueError("x")):
            err = await self._fail(exc)
            self.assertEqual((err.status, err.code), (502, "EVA_BALANCE_UNAVAILABLE"), repr(exc))

    async def test_the_key_never_appears_in_an_error(self):
        for exc in (api_error(401, message=f"bad key {KEY}"), api_error(500, message=f"oops {KEY}"), RuntimeError(f"x {KEY}")):
            err = await self._fail(exc)
            self.assertNotIn(KEY, err.message)
            self.assertNotIn(KEY, repr(err.__dict__))
            self.assertIsNone(err.__cause__)

    async def test_the_key_never_appears_in_an_answer(self):
        with patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            out = await balance.get_balance("moonshot", api_key=KEY)
        self.assertNotIn(KEY, json.dumps(out))


# --------------------------------------------------------------------------------------------------------
# 5. the endpoint
# --------------------------------------------------------------------------------------------------------

class TestEndpoint(BalanceTestCase):
    async def _call(self, provider, auth=None):
        from api.providers import get_provider_balance
        return await get_provider_balance(provider=provider, auth=auth if auth is not None else {"user_id": "u"})

    async def test_the_route_is_registered(self):
        from api.providers import router
        self.assertIn("/providers/{provider}/balance", [r.path for r in router.routes])

    async def test_an_unknown_provider_is_404(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._call("no-such-provider")
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_an_unsupported_provider_answers_200_without_needing_a_key(self):
        with patch("api.providers.is_provider_key_configured", return_value=False):
            for provider in ("openai", "anthropic", "ollama", "groq"):
                out = await self._call(provider)
                self.assertFalse(out.supported, provider)
                self.assertTrue(out.reason, provider)
                self.assertEqual(out.source, "none")

    async def test_a_supported_provider_without_a_key_is_424(self):
        with patch("api.providers.is_provider_key_configured", return_value=False):
            for provider in ("moonshot", "deepseek", "ollama_cloud"):
                with self.assertRaises(HTTPException) as ctx:
                    await self._call(provider)
                self.assertEqual(ctx.exception.status_code, 424, provider)
                self.assertEqual(ctx.exception.detail["code"], "EVA_KEY_NOT_CONFIGURED")
                self.assertEqual(ctx.exception.detail["provider"], provider)

    async def test_a_good_answer_passes_through(self):
        with patch("api.providers.is_provider_key_configured", return_value=True), \
                patch("providers.capability.moonshot.provider_api.get_balance", AsyncMock(return_value=RAW)):
            out = await self._call("moonshot", auth={"user_id": "u", "api_key": KEY})
        self.assertEqual((out.provider, out.supported, out.available, out.currency, out.usable), ("moonshot", True, 9.0, "USD", True))
        self.assertNotIn(KEY, out.model_dump_json())

    async def test_a_session_key_is_used_for_the_call(self):
        read = AsyncMock(return_value=RAW)
        with patch("api.providers.is_provider_key_configured", return_value=True), \
                patch("providers.capability.moonshot.provider_api.get_balance", read):
            await self._call("moonshot", auth={"user_id": "u", "api_key": KEY})
        read.assert_awaited_once_with(api_key=KEY)

    async def test_balance_errors_become_http_errors_with_a_code_and_retry_after(self):
        with patch("api.providers.is_provider_key_configured", return_value=True), \
                patch("providers.capability.ollama_cloud.provider_api.get_balance", AsyncMock(side_effect=api_error(429, 9))):
            with self.assertRaises(HTTPException) as ctx:
                await self._call("ollama_cloud", auth={"user_id": "u", "api_key": KEY})
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.detail["code"], "EVA_BALANCE_RATE_LIMITED")
        self.assertEqual(ctx.exception.headers, {"Retry-After": "9"})
        self.assertEqual(ctx.exception.detail["retry_after"], 9)      # also in the body, for a client that cannot read headers

    async def test_retry_after_is_in_the_body_only_when_the_provider_gave_one(self):
        for exc, expect in ((api_error(429, 9), 9), (api_error(429, None), None), (api_error(500), None), (api_error(401), None)):
            balance.clear_cache()
            with patch("api.providers.is_provider_key_configured", return_value=True), \
                    patch("providers.capability.deepseek.provider_api.get_balance", AsyncMock(side_effect=exc)):
                with self.assertRaises(HTTPException) as ctx:
                    await self._call("deepseek", auth={"user_id": "u", "api_key": KEY})
            self.assertEqual(ctx.exception.detail.get("retry_after"), expect, repr(exc.status_code))
            self.assertEqual("retry_after" in ctx.exception.detail, expect is not None)

    async def test_a_rejected_key_is_424_on_the_wire_never_401(self):
        with patch("api.providers.is_provider_key_configured", return_value=True), \
                patch("providers.capability.deepseek.provider_api.get_balance", AsyncMock(side_effect=api_error(401))):
            with self.assertRaises(HTTPException) as ctx:
                await self._call("deepseek", auth={"user_id": "u", "api_key": KEY})
        self.assertEqual(ctx.exception.status_code, 424)
        self.assertEqual(ctx.exception.detail["code"], "EVA_KEY_REJECTED")
        self.assertNotIn(KEY, json.dumps(ctx.exception.detail))


if __name__ == "__main__":
    unittest.main()
