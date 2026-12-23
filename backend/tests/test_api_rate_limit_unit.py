# tests/test_api_rate_limit_unit.py
"""
H-02a: the per-user limiter on the authenticated API.

Two tiers, both keyed by the token's user id and both in core/auth/dependencies.py:
  * every authenticated request   (get_current_auth)   600 per 60 s
  * POST /chat, which starts a run (get_chat_auth)      30 per 60 s

The checks run the real dependency on the real test database with a real token and a real auth session; only the limiter
instances are swapped for small ones so a test does not need hundreds of calls.

Run with:
    pytest tests/test_api_rate_limit_unit.py -v
"""

from __future__ import annotations

import inspect
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.auth import dependencies as deps
from core.auth.security import create_access_token
from core.db.models import AuthSession, User
from core.db.session import AsyncSessionLocal
from core.rate_limit import SlidingWindowRateLimiter


async def _login(label="rl"):
    """A user with a live auth session and a token for it."""
    user_id = f"{label}-{uuid.uuid4().hex[:8]}"
    session_id = f"s-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
        await db.commit()
        db.add(AuthSession(id=session_id, user_id=user_id, revoked=False,
                           expires_at=datetime.now(timezone.utc) + timedelta(hours=1), refresh_token=None, refresh_expires_at=None))
        await db.commit()
    return user_id, create_access_token(user_id, session_id)


class _Limited(unittest.IsolatedAsyncioTestCase):
    """api limit 3 a window, chat limit 2 a window, both fresh."""

    def setUp(self):
        self.api = SlidingWindowRateLimiter(60, 3, "api limit")
        self.chat = SlidingWindowRateLimiter(60, 2, "chat limit")
        for target, value in (("_api_rate_limiter", self.api), ("_chat_rate_limiter", self.chat),
                              ("API_RATE_LIMIT_MAX_CALLS", 3), ("CHAT_RATE_LIMIT_MAX_CALLS", 2)):
            patcher = patch.object(deps, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class TestTheGeneralLimit(_Limited):
    async def test_calls_inside_the_limit_pass_and_the_next_one_is_429_with_retry_after(self):
        user_id, token = await _login()
        for _ in range(3):
            auth = await deps.get_current_auth(token)
            self.assertEqual(auth["user_id"], user_id)
        with self.assertRaises(HTTPException) as caught:
            await deps.get_current_auth(token)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.detail, "api limit")
        self.assertGreaterEqual(int(caught.exception.headers["Retry-After"]), 1)

    async def test_the_limit_is_per_user(self):
        _, first = await _login()
        second_id, second = await _login()
        for _ in range(3):
            await deps.get_current_auth(first)
        with self.assertRaises(HTTPException):
            await deps.get_current_auth(first)
        self.assertEqual((await deps.get_current_auth(second))["user_id"], second_id)

    async def test_a_bad_token_is_refused_and_uses_nothing_up(self):
        for _ in range(5):
            with self.assertRaises(HTTPException) as caught:
                await deps.get_current_auth("not-a-token")
            self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(self.api._call_log, {})

    async def test_the_limit_is_checked_before_any_database_work(self):
        user_id, token = await _login()
        for _ in range(3):
            await deps.get_current_auth(token)
        with patch.object(deps, "AsyncSessionLocal", side_effect=AssertionError("database was used")):
            with self.assertRaises(HTTPException) as caught:
                await deps.get_current_auth(token)
        self.assertEqual(caught.exception.status_code, 429)

    async def test_zero_switches_the_tier_off(self):
        _, token = await _login()
        with patch.object(deps, "API_RATE_LIMIT_MAX_CALLS", 0):
            for _ in range(10):
                await deps.get_current_auth(token)
        self.assertEqual(self.api._call_log, {})


class TestTheChatLimit(_Limited):
    async def test_chat_is_limited_tighter_than_the_rest(self):
        user_id, token = await _login()
        auth = await deps.get_current_auth(token)
        for _ in range(2):
            self.assertEqual((await deps.get_chat_auth(auth))["user_id"], user_id)
        with self.assertRaises(HTTPException) as caught:
            await deps.get_chat_auth(auth)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.detail, "chat limit")
        self.assertIn("Retry-After", caught.exception.headers)

    async def test_other_calls_are_not_held_back_by_the_chat_limit(self):
        user_id, token = await _login()
        auth = await deps.get_current_auth(token)
        await deps.get_chat_auth(auth)
        await deps.get_chat_auth(auth)
        with self.assertRaises(HTTPException):
            await deps.get_chat_auth(auth)
        self.assertEqual((await deps.get_current_auth(token))["user_id"], user_id)          # still inside the general limit

    async def test_the_chat_limit_is_per_user(self):
        a, token_a = await _login()
        b, token_b = await _login()
        auth_a, auth_b = await deps.get_current_auth(token_a), await deps.get_current_auth(token_b)
        await deps.get_chat_auth(auth_a)
        await deps.get_chat_auth(auth_a)
        with self.assertRaises(HTTPException):
            await deps.get_chat_auth(auth_a)
        self.assertEqual((await deps.get_chat_auth(auth_b))["user_id"], b)

    async def test_zero_switches_the_chat_tier_off(self):
        _, token = await _login()
        auth = await deps.get_current_auth(token)
        with patch.object(deps, "CHAT_RATE_LIMIT_MAX_CALLS", 0):
            for _ in range(10):
                await deps.get_chat_auth(auth)
        self.assertEqual(self.chat._call_log, {})


class TestOverHttp(_Limited):
    """Through a real request: the status, the body and the Retry-After header the client sees."""

    async def test_a_client_gets_429_with_retry_after(self):
        _, token = await _login()
        app = FastAPI()

        @app.get("/ping")
        async def ping(auth=Depends(deps.get_current_auth)):
            return {"user": auth["user_id"]}

        headers = {"Authorization": f"Bearer {token}"}
        with TestClient(app) as client:
            codes = [client.get("/ping", headers=headers).status_code for _ in range(4)]
            limited = client.get("/ping", headers=headers)
        self.assertEqual(codes, [200, 200, 200, 429])
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Retry-After", limited.headers)


class TestTheWiring(unittest.TestCase):
    def test_the_defaults_are_the_documented_ones(self):
        import config.settings as settings
        self.assertEqual((settings.API_RATE_LIMIT_WINDOW_SECONDS, settings.API_RATE_LIMIT_MAX_CALLS), (60, 600))
        self.assertEqual((settings.CHAT_RATE_LIMIT_WINDOW_SECONDS, settings.CHAT_RATE_LIMIT_MAX_CALLS), (60, 30))

    def test_the_real_limiters_use_the_settings(self):
        import config.settings as settings
        self.assertEqual(deps._api_rate_limiter._max_calls, max(settings.API_RATE_LIMIT_MAX_CALLS, 1))
        self.assertEqual(deps._chat_rate_limiter._max_calls, max(settings.CHAT_RATE_LIMIT_MAX_CALLS, 1))
        self.assertEqual(deps._api_rate_limiter._window_seconds, settings.API_RATE_LIMIT_WINDOW_SECONDS)

    def test_post_chat_uses_the_chat_dependency(self):
        from api import chat
        default = inspect.signature(chat.chat_endpoint).parameters["auth"].default
        self.assertIs(default.dependency, deps.get_chat_auth)

    def test_the_cleanup_sweep_knows_both_limiters(self):
        from core import rate_limit
        self.assertIn(deps._api_rate_limiter, rate_limit._ALL_LIMITERS)
        self.assertIn(deps._chat_rate_limiter, rate_limit._ALL_LIMITERS)


if __name__ == "__main__":
    unittest.main()
