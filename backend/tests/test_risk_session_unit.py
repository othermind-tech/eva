"""
S-12: the risk gate settings through the API (api/session.py) and the database.

  - GET /session/permissions returns risk_guard and the decision analyzer (never a token, only token_set)
  - PATCH /session/permissions sets, validates (422), persists, hydrates; "none" turns the analyzer off; the token is write-only
  - POST /set-session does not reset them (they are not part of that request)
  - the token lives in the credential store (patched here: a test must never write to the real one), per user
"""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from config.settings import get_user_session, set_user_session
from core.db.models import User
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal

ENDPOINT = {"kind": "endpoint", "url": "https://decide.example.com/v1/risk", "scope": "risky", "timeout_seconds": 5, "share_task": False}
MODEL = {"kind": "model", "provider": "ollama_cloud", "model": "guard-1"}


def _uid(prefix="rs"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_user(user_id):
    async with AsyncSessionLocal() as db:
        if not await db.get(User, user_id):
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()


class _Vault:
    """A stand-in for the OS credential store."""

    def __init__(self):
        self.items = {}

    def write(self, name, value):
        if value:
            self.items[name] = value
        else:
            self.items.pop(name, None)

    def read(self, name):
        return self.items.get(name)


class SessionCase(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = _uid()
        await _make_user(self.user)
        set_user_session(self.user, provider="ollama_cloud", model="m")
        self.vault = _Vault()
        for target, fn in (("providers.credentials.write_secret", self.vault.write), ("providers.credentials.read_secret", self.vault.read)):
            p = patch(target, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)

    async def patch_permissions(self, **fields):
        from api.session import PermissionsUpdateRequest, update_permissions
        return await update_permissions(PermissionsUpdateRequest(**fields), auth={"user_id": self.user})

    async def get_permissions(self):
        from api.session import get_permissions
        return await get_permissions(auth={"user_id": self.user})

    async def stored(self):
        async with AsyncSessionLocal() as db:
            return await DBRepo.get_user_preferences(db, self.user)


class TestPermissionsEndpoints(SessionCase):

    async def test_a_new_user_has_the_default_guard_and_no_analyzer(self):
        got = await self.get_permissions()
        self.assertEqual(got["risk_guard"], "high")
        self.assertIsNone(got["decision_analyzer"])

    async def test_the_guard_is_set_returned_persisted_and_hydrated(self):
        out = await self.patch_permissions(risk_guard="medium")
        self.assertEqual(out["risk_guard"], "medium")
        self.assertEqual(out["tool_approval_mode"], "auto")                         # untouched
        self.assertEqual(get_user_session(self.user)["risk_guard"], "medium")
        self.assertEqual((await self.stored()).risk_guard, "medium")
        self.assertEqual((await self.get_permissions())["risk_guard"], "medium")

    async def test_every_guard_value_is_accepted_and_nothing_else(self):
        for value in ("off", "high", "medium"):
            self.assertEqual((await self.patch_permissions(risk_guard=value))["risk_guard"], value)
        for bad in ("low", "", "always", "HIGH"):
            with self.subTest(bad), self.assertRaises(HTTPException) as caught:
                await self.patch_permissions(risk_guard=bad)
            self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(get_user_session(self.user)["risk_guard"], "medium")       # the last good value stands

    async def test_a_model_analyzer_is_set_and_shown(self):
        out = await self.patch_permissions(decision_analyzer=MODEL)
        self.assertEqual(out["decision_analyzer"]["kind"], "model")
        self.assertEqual((out["decision_analyzer"]["provider"], out["decision_analyzer"]["model"]), ("ollama_cloud", "guard-1"))
        self.assertNotIn("token_set", out["decision_analyzer"])
        self.assertEqual((await self.stored()).decision_analyzer["model"], "guard-1")
        self.assertEqual(get_user_session(self.user)["decision_analyzer"]["scope"], "risky")      # defaults filled in

    async def test_an_endpoint_analyzer_and_its_write_only_token(self):
        out = await self.patch_permissions(decision_analyzer=ENDPOINT, decision_analyzer_token="s3cret-token")
        self.assertEqual(out["decision_analyzer"]["url"], ENDPOINT["url"])
        self.assertTrue(out["decision_analyzer"]["token_set"])
        self.assertEqual(self.vault.items, {f"decision_endpoint_token:{self.user}": "s3cret-token"})
        # the token is in no response, no session, no database row
        got = await self.get_permissions()
        self.assertTrue(got["decision_analyzer"]["token_set"])
        for blob in (str(out), str(got), str(get_user_session(self.user).get("decision_analyzer")), str((await self.stored()).decision_analyzer)):
            self.assertNotIn("s3cret-token", blob)

    async def test_an_empty_token_clears_it(self):
        await self.patch_permissions(decision_analyzer=ENDPOINT, decision_analyzer_token="t")
        out = await self.patch_permissions(decision_analyzer_token="")
        self.assertEqual(self.vault.items, {})
        self.assertFalse(out["decision_analyzer"]["token_set"])

    async def test_changing_other_fields_leaves_the_token_and_setting_alone(self):
        await self.patch_permissions(decision_analyzer=ENDPOINT, decision_analyzer_token="t")
        await self.patch_permissions(risk_guard="off")
        got = await self.get_permissions()
        self.assertTrue(got["decision_analyzer"]["token_set"])
        self.assertEqual(got["decision_analyzer"]["url"], ENDPOINT["url"])

    async def test_none_turns_the_analyzer_off(self):
        await self.patch_permissions(decision_analyzer=MODEL)
        out = await self.patch_permissions(decision_analyzer={"kind": "none"})
        self.assertIsNone(out["decision_analyzer"])
        self.assertIsNone(get_user_session(self.user)["decision_analyzer"])
        self.assertIsNone((await self.stored()).decision_analyzer)

    async def test_a_bad_analyzer_is_refused_and_changes_nothing(self):
        await self.patch_permissions(decision_analyzer=MODEL)
        for bad in ({"kind": "magic"}, {"kind": "endpoint", "url": "http://decide.example.com/r"}, {"kind": "model", "provider": "p"},
                    {"kind": "model", "provider": "p", "model": "m", "timeout_seconds": 999}):
            with self.subTest(bad), self.assertRaises(HTTPException) as caught:
                await self.patch_permissions(decision_analyzer=bad)
            self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(get_user_session(self.user)["decision_analyzer"]["model"], "guard-1")

    async def test_a_token_is_kept_per_user(self):
        other = _uid()
        await _make_user(other)
        set_user_session(other, provider="ollama_cloud", model="m")
        await self.patch_permissions(decision_analyzer=ENDPOINT, decision_analyzer_token="mine")
        from api.session import get_permissions
        set_user_session(other, provider="ollama_cloud", model="m", decision_analyzer=dict(ENDPOINT))
        self.assertFalse((await get_permissions(auth={"user_id": other}))["decision_analyzer"]["token_set"])

    async def test_without_a_provider_the_endpoint_refuses_as_for_every_permission(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        fresh = _uid()
        with self.assertRaises(HTTPException) as caught:
            await update_permissions(PermissionsUpdateRequest(risk_guard="off"), auth={"user_id": fresh})
        self.assertEqual(caught.exception.status_code, 424)


class TestSetSessionKeepsThem(SessionCase):

    async def set_session(self, **fields):
        from api.schemas.requests import SessionRequest
        from api.session import set_session
        mock_db = AsyncMock()
        local = MagicMock()
        local.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        local.return_value.__aexit__ = AsyncMock(return_value=False)
        body = SessionRequest(provider="ollama_cloud", model="gpt-oss:20b", **fields)
        with patch("api.session.is_provider_key_configured", return_value=True), patch("api.session.get_model", return_value=None), \
             patch("api.session.AsyncSessionLocal", local), patch("api.session.DBRepo.upsert_user_preferences", new=AsyncMock()) as upsert:
            await set_session(body, auth={"user_id": self.user})
        return upsert.await_args.args[2]

    async def test_choosing_a_model_does_not_reset_the_guard_or_the_analyzer(self):
        await self.patch_permissions(risk_guard="medium", decision_analyzer=MODEL)
        persisted = await self.set_session()
        self.assertEqual(persisted["risk_guard"], "medium")
        self.assertEqual(persisted["decision_analyzer"]["model"], "guard-1")
        s = get_user_session(self.user)
        self.assertEqual((s["risk_guard"], s["decision_analyzer"]["model"]), ("medium", "guard-1"))

    async def test_a_user_who_never_set_them_gets_the_defaults(self):
        persisted = await self.set_session()
        self.assertEqual((persisted["risk_guard"], persisted["decision_analyzer"]), ("high", None))


class TestHydration(SessionCase):

    async def hydrate_from_the_database(self):
        """What a login / a worker does: the stored row -> the prefs dict -> the session cache (after the cache lost the user)."""
        from config.settings import _USER_SESSIONS, hydrate_user_session_from_db
        from core.auth.hydration import build_prefs_dict
        prefs = await self.stored()
        _USER_SESSIONS.pop(self.user, None)
        hydrate_user_session_from_db(self.user, build_prefs_dict(prefs))
        return get_user_session(self.user)

    async def test_the_stored_values_come_back_into_a_fresh_session(self):
        await self.patch_permissions(risk_guard="off", decision_analyzer=MODEL)
        s = await self.hydrate_from_the_database()
        self.assertEqual(s["risk_guard"], "off")
        self.assertEqual(s["decision_analyzer"]["model"], "guard-1")

    async def test_a_user_who_changed_nothing_hydrates_to_the_defaults(self):
        await self.patch_permissions(risk_guard="high")                  # any write creates the row
        s = await self.hydrate_from_the_database()
        self.assertEqual((s["risk_guard"], s["decision_analyzer"]), ("high", None))

    async def test_a_row_with_empty_values_hydrates_to_the_defaults(self):
        from core.auth.hydration import build_prefs_dict
        await self.patch_permissions(risk_guard="medium")
        row = await self.stored()
        row.risk_guard, row.decision_analyzer = None, None               # an old row from before the columns existed
        out = build_prefs_dict(row)
        self.assertEqual((out["risk_guard"], out["decision_analyzer"]), ("high", None))


if __name__ == "__main__":
    unittest.main()
