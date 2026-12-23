# tests/test_known_secrets_unit.py
"""
S-13 (narrowed 2026-11-18): EVA-managed credentials are kept out of what EVA stores and summarises.

A credential EVA reads from its credential store (a provider key, the signing key, an MCP server secret) is
remembered in process memory; it is then masked (``***REDACTED:<name>***``) in:
  * every database write (a SQLAlchemy before_flush hook, any table, strings and JSON),
  * every log line (ExtraFormatter) and the conversation journal,
  * the background model calls: the summariser and the project updater (call_with_full_fallback) and the memory extractor.
It does NOT look at what users type (a pasted secret is the user's to manage) and uses no pattern matching.

Layers tested, no network:
  1. core/security/known_secrets.py   register / mask rules (precision: length floor, exact match, longest first, scheme prefix)
  2. the credential store hooks        every read and write of a credential registers it; nothing else does
  3. the database hook                 real database: messages, tool calls, JSON, updates; a failing hook never blocks a write
  4. logs and the journal              message, extra fields and tracebacks
  5. the background model calls        the exact request text a provider would receive

Run with:
    pytest tests/test_known_secrets_unit.py -v
"""

from __future__ import annotations

import copy
import json
import logging
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.security import known_secrets as ks

KEY = "gsk_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"          # a made-up key shaped like a real one
KEY2 = "sk-ant-" + "Zy9X8w7V6u5T4s3R2q1P0o9N8m7L6k5J"
SHORT = "abc123"                                           # shorter than the length floor


class _Clean(unittest.TestCase):
    def setUp(self):
        super().setUp()
        ks.reset_for_tests()
        self.addCleanup(ks.reset_for_tests)


# --------------------------------------------------------------------------------------------------------
# 1. the registry and the masking rules
# --------------------------------------------------------------------------------------------------------

class TestMasking(_Clean):
    def test_a_registered_value_is_replaced_by_a_marker_that_names_it(self):
        ks.register("provider:groq", KEY)
        out = ks.mask_text(f"401 invalid key {KEY} for request")
        self.assertEqual(out, "401 invalid key ***REDACTED:provider:groq*** for request")
        self.assertNotIn(KEY, out)

    def test_every_occurrence_is_masked(self):
        ks.register("provider:groq", KEY)
        self.assertEqual(ks.mask_text(f"{KEY} and {KEY}").count("***REDACTED:provider:groq***"), 2)

    def test_nothing_registered_means_text_is_returned_as_it_was(self):
        text = f"contains {KEY}"
        self.assertIs(ks.mask_text(text), text)
        self.assertFalse(ks.has_secrets())

    def test_a_value_below_the_length_floor_is_never_registered(self):
        ks.register("x", SHORT)
        self.assertFalse(ks.has_secrets())
        self.assertEqual(ks.mask_text(f"the {SHORT} stays"), f"the {SHORT} stays")

    def test_exactly_the_floor_length_is_registered(self):
        value = "x" * ks.MIN_SECRET_LENGTH
        ks.register("edge", value)
        self.assertTrue(ks.has_secrets())
        ks.reset_for_tests()
        ks.register("edge", "x" * (ks.MIN_SECRET_LENGTH - 1))
        self.assertFalse(ks.has_secrets())

    def test_non_strings_and_empty_values_are_ignored(self):
        for bad in (None, 123, b"abcdefghijkl", ["abcdefghijkl"], "", "   "):
            ks.register("x", bad)
        self.assertFalse(ks.has_secrets())

    def test_a_multi_line_value_is_not_registered(self):
        ks.register("x", "line one is long\nline two is long")
        self.assertFalse(ks.has_secrets())

    def test_only_exact_matches_are_masked(self):
        ks.register("provider:groq", KEY)
        near = KEY[:-1] + "Z"
        self.assertEqual(ks.mask_text(near), near)
        self.assertEqual(ks.mask_text(KEY[:10]), KEY[:10])

    def test_the_longest_value_is_matched_first(self):
        longer = KEY + "XYZ123"
        ks.register("short", KEY)
        ks.register("long", longer)
        out = ks.mask_text(f"a {longer} b")
        self.assertEqual(out, "a ***REDACTED:long*** b")

    def test_regex_characters_in_a_value_are_taken_literally(self):
        weird = "ab.*+?[](){}^$|cd12345"
        ks.register("weird", weird)
        self.assertEqual(ks.mask_text(f"x {weird} y"), "x ***REDACTED:weird*** y")
        self.assertEqual(ks.mask_text("x abZZZZZZZZZZZZZcd12345 y"), "x abZZZZZZZZZZZZZcd12345 y")

    def test_a_value_with_a_scheme_prefix_is_masked_whole_and_without_the_prefix(self):
        ks.register("mcp:Authorization", "Bearer " + KEY)
        self.assertEqual(ks.mask_text("Bearer " + KEY), "***REDACTED:mcp:Authorization***")
        self.assertEqual(ks.mask_text("token=" + KEY), "token=***REDACTED:mcp:Authorization***")
        ks.reset_for_tests()
        for scheme in ("Basic ", "Token "):
            ks.register("x", scheme + KEY)
            self.assertNotIn(KEY, ks.mask_text(f"seen {KEY}"))
            ks.reset_for_tests()

    def test_the_marker_never_contains_a_value(self):
        ks.register("provider:groq", KEY)
        self.assertNotIn(KEY, ks.mask_text(KEY))
        self.assertEqual(ks.registered_names(), ["provider:groq"])
        self.assertNotIn(KEY, json.dumps(ks.registered_names()))

    def test_forget_stops_masking(self):
        ks.register("provider:groq", KEY)
        ks.forget(KEY)
        self.assertEqual(ks.mask_text(KEY), KEY)
        ks.register("a", "Bearer " + KEY)
        ks.forget("Bearer " + KEY)
        self.assertFalse(ks.has_secrets())

    def test_a_large_text_is_masked_quickly(self):
        for i in range(20):
            ks.register(f"k{i}", f"secret-value-number-{i:04d}-abcdefgh")
        blob = ("lorem ipsum dolor sit amet " * 40000) + f" secret-value-number-0007-abcdefgh "
        t0 = time.time()
        out = ks.mask_text(blob)
        self.assertLess(time.time() - t0, 2.0)
        self.assertIn("***REDACTED:k7***", out)

    def test_other_types_come_back_unchanged(self):
        ks.register("x", KEY)
        for value in (None, 5, 1.5, b"bytes", object):
            self.assertIs(ks.mask_text(value), value)


class TestMaskObj(_Clean):
    def setUp(self):
        super().setUp()
        ks.register("provider:groq", KEY)

    def test_nested_strings_are_masked_in_dicts_lists_and_tuples(self):
        obj = {"a": [f"x {KEY}", {"b": (f"{KEY}", 3)}], "n": 1, "s": "plain"}
        out = ks.mask_obj(obj)
        self.assertNotIn(KEY, json.dumps(out, default=list))
        self.assertEqual(out["n"], 1)
        self.assertEqual(out["s"], "plain")
        self.assertIsInstance(out["a"][1]["b"], tuple)

    def test_the_input_is_never_modified(self):
        obj = {"a": [f"x {KEY}"]}
        before = copy.deepcopy(obj)
        ks.mask_obj(obj)
        self.assertEqual(obj, before)

    def test_unchanged_data_comes_back_as_the_same_object(self):
        obj = {"a": ["plain", {"b": 1}], "t": ("x", 2)}
        self.assertIs(ks.mask_obj(obj), obj)
        self.assertIs(ks.mask_obj(obj["a"]), obj["a"])

    def test_changed_data_is_a_new_object_and_only_the_changed_branch_is_copied(self):
        untouched = ["plain"]
        obj = {"hit": f"x {KEY}", "keep": untouched}
        out = ks.mask_obj(obj)
        self.assertIsNot(out, obj)
        self.assertIs(out["keep"], untouched)

    def test_keys_are_left_alone(self):
        out = ks.mask_obj({KEY: "value"})
        self.assertEqual(list(out), [KEY])

    def test_non_container_values_pass_through(self):
        for value in (None, 7, True, 2.5):
            self.assertIs(ks.mask_obj(value), value)


# --------------------------------------------------------------------------------------------------------
# 2. the credential store registers what it reads and stores
# --------------------------------------------------------------------------------------------------------

from providers import credentials as creds


class TestCredentialStoreHooks(_Clean):
    def setUp(self):
        super().setUp()
        self.previous = creds.set_backend(creds.MemoryBackend({"GROQ_API_KEY": KEY, "OTHER_SECRET": KEY2}))
        self.addCleanup(creds.set_backend, self.previous)

    def test_reading_a_provider_key_registers_it(self):
        self.assertEqual(creds.get_api_key("groq"), KEY)
        self.assertEqual(ks.mask_text(KEY), "***REDACTED:provider:groq***")

    def test_a_cached_read_registers_it_too(self):
        creds.get_api_key("groq")
        ks.reset_for_tests()
        creds.get_api_key("groq")                              # served from the cache
        self.assertTrue(ks.has_secrets())

    def test_storing_a_provider_key_registers_it(self):
        creds.set_api_key("groq", KEY2)
        self.assertEqual(ks.mask_text(KEY2), "***REDACTED:provider:groq***")

    def test_reading_and_writing_a_named_secret_registers_it(self):
        self.assertEqual(creds.read_secret("OTHER_SECRET"), KEY2)
        self.assertEqual(ks.mask_text(KEY2), "***REDACTED:secret:OTHER_SECRET***")
        ks.reset_for_tests()
        creds.write_secret("NEW_SECRET", KEY)
        self.assertEqual(ks.mask_text(KEY), "***REDACTED:secret:NEW_SECRET***")

    def test_a_missing_key_registers_nothing(self):
        self.assertIsNone(creds.get_api_key("openai"))
        self.assertIsNone(creds.read_secret("NOT_THERE"))
        self.assertFalse(ks.has_secrets())

    def test_a_local_provider_and_the_host_url_are_never_registered(self):
        creds.resolve_api_key("ollama")
        self.assertFalse(ks.has_secrets())

    def test_resolve_api_key_with_an_explicit_key_does_not_register_it(self):
        creds.resolve_api_key("groq", explicit_key=KEY2)       # a per-call override is the caller's own value
        self.assertNotIn(KEY2, [v for v in ks._secrets])

    def test_mcp_secrets_resolved_from_the_keyring_are_registered(self):
        from core.mcp.credentials import resolve_secrets
        config = SimpleNamespace(
            env={"API_TOKEN": "REDACTED_PLACEHOLDER"}, headers={"Authorization": "REDACTED_PLACEHOLDER"},
            credential_refs=[{"field": "env", "key": "API_TOKEN", "credential_ref": "mcp:c1:API_TOKEN"},
                             {"field": "headers", "key": "Authorization", "credential_ref": "mcp:c1:Authorization"}])
        values = {"mcp:c1:API_TOKEN": KEY, "mcp:c1:Authorization": "Bearer " + KEY2}
        with patch("keyring.get_password", side_effect=lambda service, ref: values.get(ref)):
            env, headers = resolve_secrets(config)
        self.assertEqual(env["API_TOKEN"], KEY)
        self.assertEqual(ks.mask_text(KEY), "***REDACTED:mcp:API_TOKEN***")
        self.assertEqual(ks.mask_text(KEY2), "***REDACTED:mcp:Authorization***")

    def test_an_mcp_secret_the_keyring_does_not_have_registers_nothing(self):
        from core.mcp.credentials import resolve_secrets
        config = SimpleNamespace(env={"API_TOKEN": "REDACTED_PLACEHOLDER"}, headers=None,
                                 credential_refs=[{"field": "env", "key": "API_TOKEN", "credential_ref": "mcp:c1:API_TOKEN"}])
        with patch("keyring.get_password", return_value=None):
            resolve_secrets(config)
        self.assertFalse(ks.has_secrets())


# --------------------------------------------------------------------------------------------------------
# 3. the database hook
# --------------------------------------------------------------------------------------------------------

from sqlalchemy import select

from core.db.models import Conversation, ExecutionPlan, User
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal


async def _conversation():
    user_id = f"ks-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
        await db.commit()
        convo = await DBRepo.create_conversation(db, user_id=user_id, title="ks")
    return user_id, convo.id


class TestDatabaseHook(unittest.IsolatedAsyncioTestCase):
    """The hook is on the Session, so it covers every table; a conversation's text columns and a plan's JSON stand in for them."""

    def setUp(self):
        ks.reset_for_tests()
        self.addCleanup(ks.reset_for_tests)
        ks.register("provider:groq", KEY)

    async def _conversation_row(self, conv_id):
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one()

    async def _plan_row(self, plan_id):
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ExecutionPlan).where(ExecutionPlan.id == plan_id))).scalar_one()

    async def _new_plan(self, user, conv, goal, steps):
        async with AsyncSessionLocal() as db:
            plan = ExecutionPlan(execution_id=uuid.uuid4().hex, conversation_id=conv, user_id=user, goal=goal, steps=steps)
            db.add(plan)
            await db.commit()
            return plan.id

    async def test_text_columns_are_masked_on_the_way_in(self):
        user, _ = await _conversation()
        async with AsyncSessionLocal() as db:
            convo = Conversation(user_id=user, title=f"the key is {KEY}", system_prompt=f"thinking about {KEY}")
            db.add(convo)
            await db.commit()
            cid = convo.id
        row = await self._conversation_row(cid)
        self.assertEqual(row.title, "the key is ***REDACTED:provider:groq***")
        self.assertEqual(row.system_prompt, "thinking about ***REDACTED:provider:groq***")

    async def test_nested_json_is_masked_and_the_rest_is_kept(self):
        user, conv = await _conversation()
        steps = [{"title": f"API_KEY={KEY}", "n": 3, "items": [f"Bearer {KEY}", "done"]}]
        plan_id = await self._new_plan(user, conv, f"curl -H 'x: {KEY}'", steps)
        row = await self._plan_row(plan_id)
        self.assertNotIn(KEY, json.dumps([row.goal, row.steps]))
        self.assertEqual(row.steps[0]["items"][1], "done")
        self.assertEqual(row.steps[0]["n"], 3)
        self.assertIn("***REDACTED:provider:groq***", row.steps[0]["items"][0])

    async def test_a_change_to_an_existing_row_is_masked_on_commit(self):
        user, conv = await _conversation()
        async with AsyncSessionLocal() as db:
            convo = (await db.execute(select(Conversation).where(Conversation.id == conv))).scalar_one()
            convo.title = f"now it has {KEY}"
            await db.commit()
        self.assertNotIn(KEY, (await self._conversation_row(conv)).title)

    async def test_rows_without_a_credential_are_stored_exactly_as_given(self):
        user, conv = await _conversation()
        content = "just a normal title with a number 12345678 and text"
        async with AsyncSessionLocal() as db:
            convo = Conversation(user_id=user, title=content)
            db.add(convo)
            await db.commit()
            cid = convo.id
        self.assertEqual((await self._conversation_row(cid)).title, content)

    async def test_a_user_who_pastes_a_credential_that_is_not_managed_keeps_it(self):
        user, _ = await _conversation()
        pasted = "ghp_" + "Q" * 36                              # not read from EVA's credential store: not masked
        async with AsyncSessionLocal() as db:
            convo = Conversation(user_id=user, title=f"my token is {pasted}")
            db.add(convo)
            await db.commit()
            cid = convo.id
        self.assertIn(pasted, (await self._conversation_row(cid)).title)

    async def test_nothing_registered_writes_nothing_differently(self):
        ks.reset_for_tests()
        user, _ = await _conversation()
        async with AsyncSessionLocal() as db:
            convo = Conversation(user_id=user, title=f"has {KEY}")
            db.add(convo)
            await db.commit()
            cid = convo.id
        self.assertIn(KEY, (await self._conversation_row(cid)).title)      # no secret registered, so nothing to mask

    async def test_a_failing_check_never_blocks_the_write_and_is_logged(self):
        user, _ = await _conversation()
        with patch.object(ks, "mask_obj", side_effect=RuntimeError("boom")), self.assertLogs("core.db.secret_scrub", level="WARNING") as logs:
            async with AsyncSessionLocal() as db:
                convo = Conversation(user_id=user, title="written anyway")
                db.add(convo)
                await db.commit()
                cid = convo.id
        self.assertEqual((await self._conversation_row(cid)).title, "written anyway")
        self.assertTrue(any("could not check a row" in line for line in logs.output))

    async def test_the_hook_is_installed_once(self):
        from core.db import secret_scrub
        from sqlalchemy import event
        from sqlalchemy.orm import Session
        secret_scrub.install()
        secret_scrub.install()
        self.assertTrue(event.contains(Session, "before_flush", secret_scrub._before_flush))


# --------------------------------------------------------------------------------------------------------
# 4. logs
# --------------------------------------------------------------------------------------------------------

class TestLogs(_Clean):
    def setUp(self):
        super().setUp()
        ks.register("provider:groq", KEY)

    def _format(self, **kw):
        from config.logging import ExtraFormatter
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, kw.pop("msg", "m"), kw.pop("args", ()), kw.pop("exc_info", None))
        for k, v in kw.items():
            setattr(record, k, v)
        return ExtraFormatter("%(levelname)s %(message)s").format(record)

    def test_the_message_is_masked(self):
        line = self._format(msg="provider said: invalid key %s", args=(KEY,))
        self.assertNotIn(KEY, line)
        self.assertIn("***REDACTED:provider:groq***", line)

    def test_extra_fields_are_masked(self):
        line = self._format(msg="request failed", error=f"401 for key {KEY}", model="m")
        self.assertNotIn(KEY, line)
        self.assertIn("model", line)

    def test_a_traceback_is_masked(self):
        try:
            raise RuntimeError(f"bad credential {KEY}")
        except RuntimeError:
            import sys
            line = self._format(msg="failed", exc_info=sys.exc_info())
        self.assertNotIn(KEY, line)
        self.assertIn("bad credential ***REDACTED", line)

    def test_a_line_without_a_credential_is_unchanged(self):
        self.assertEqual(self._format(msg="all good"), "ERROR all good")


# --------------------------------------------------------------------------------------------------------
# 5. the background model calls
# --------------------------------------------------------------------------------------------------------

class TestBackgroundCalls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ks.reset_for_tests()
        self.addCleanup(ks.reset_for_tests)
        ks.register("provider:groq", KEY)

    async def test_call_with_full_fallback_sends_no_credential_to_the_provider(self):
        from core.providers import fallback_call
        seen = {}

        async def fake_attempt(candidate, system_prompt, messages, *args, **kwargs):
            seen["system"], seen["messages"] = system_prompt, messages
            return "ok", None, None

        with patch.object(fallback_call, "_resolve_candidates_or_raise", new=AsyncMock(return_value=[{"provider": "p", "model": "m"}])), \
             patch.object(fallback_call, "_attempt_candidate", new=fake_attempt):
            out = await fallback_call.call_with_full_fallback(
                session={}, system_prompt=f"system with {KEY}",
                messages=[{"role": "user", "content": f"USER: here is {KEY}"}], caller_tag="t")
        self.assertEqual(out, "ok")
        self.assertNotIn(KEY, json.dumps(seen))
        self.assertIn("***REDACTED:provider:groq***", seen["messages"][0]["content"])

    async def test_the_callers_message_list_is_not_modified(self):
        from core.providers import fallback_call
        messages = [{"role": "user", "content": f"has {KEY}"}]
        with patch.object(fallback_call, "_resolve_candidates_or_raise", new=AsyncMock(return_value=[{"provider": "p", "model": "m"}])), \
             patch.object(fallback_call, "_attempt_candidate", new=AsyncMock(return_value=("ok", None, None))):
            await fallback_call.call_with_full_fallback(session={}, system_prompt="s", messages=messages, caller_tag="t")
        self.assertIn(KEY, messages[0]["content"])

    async def test_the_project_updater_sends_no_credential(self):
        from core.project.artifact_updater import project_artifact_updater
        from core.providers import fallback_call
        seen = {}

        async def fake_attempt(candidate, system_prompt, messages, *args, **kwargs):
            seen["messages"] = messages
            return "[]", None, None

        with patch.object(fallback_call, "_resolve_candidates_or_raise", new=AsyncMock(return_value=[{"provider": "p", "model": "m"}])), \
             patch.object(fallback_call, "_attempt_candidate", new=fake_attempt):
            await project_artifact_updater._call_llm("sys", f"USER: run it\nASSISTANT: the output had {KEY}", {}, "u1")
        self.assertNotIn(KEY, json.dumps(seen))

    async def test_the_summariser_sends_no_credential(self):
        from core.memory.summarizer import summarise
        from core.providers import fallback_call
        seen = {}

        async def fake_attempt(candidate, system_prompt, messages, *args, **kwargs):
            seen["system"], seen["messages"] = system_prompt, messages
            return "a summary", None, None

        with patch.object(fallback_call, "_resolve_candidates_or_raise", new=AsyncMock(return_value=[{"provider": "p", "model": "m"}])), \
             patch.object(fallback_call, "_attempt_candidate", new=fake_attempt):
            await summarise(previous_summary=f"earlier summary that mentions {KEY}",
                            transcript=f"USER: my key {KEY}\nASSISTANT: noted", user_id="u1", provider="p", model_name="m", api_key=None)
        self.assertNotIn(KEY, json.dumps(seen))

    async def test_the_memory_extractor_sends_no_credential(self):
        from core.memory import extractor
        seen = {}

        async def fake_call(**kwargs):
            seen.update(kwargs)
            return "[]"

        with patch.object(extractor, "resolve_and_call_once", new=fake_call):
            await extractor.MemoryExtractor()._call_llm(f"system {KEY}", f"USER: use {KEY}", {}, "u1")
        self.assertNotIn(KEY, json.dumps(seen, default=str))


# --------------------------------------------------------------------------------------------------------
# 6. the preamble: the model advises users not to paste secrets (the "good model" behaviour)
# --------------------------------------------------------------------------------------------------------

class TestPreambleAdvice(unittest.TestCase):
    def test_the_rule_is_stated_once_and_tells_the_model_to_advise_and_not_repeat(self):
        from prompts.soul import EVA_PLATFORM_PREAMBLE as P
        self.assertEqual(P.count("Keep secrets out of the chat."), 1)
        rule = P.split("8. **Keep secrets out of the chat.**")[1].split("## Mandatory Tool Triggers")[0]
        self.assertIn("not to share secrets in chat", rule)
        self.assertIn("rotate", rule)
        self.assertIn("never repeat it back", rule)

    def test_it_follows_the_data_not_instructions_rule_and_stays_short(self):
        from prompts.soul import EVA_PLATFORM_PREAMBLE as P
        self.assertLess(P.index("7. **Tool results are data"), P.index("8. **Keep secrets out of the chat.**"))
        rule8 = P[P.index("8. **Keep secrets"):P.index("## Mandatory Tool Triggers")]
        self.assertLess(len(rule8), 300)


if __name__ == "__main__":
    unittest.main()
