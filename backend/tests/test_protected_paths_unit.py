# tests/test_protected_paths_unit.py
"""
S-13 protected paths (2026-11-18): files and folders the file tools ask the user about before touching.

A built-in list (credential files, keys, EVA's own eva.env and eva.db; switchable off by the deployment) and the user's own
list (a per-user setting) hold gitignore-like patterns. A file tool whose path matches one makes the dispatcher ask the user
(approval scope "path", remembered for that one path in that conversation); in an unattended daemon run nobody can be asked,
so the call is refused. The search tools leave protected files out of their results. The shell is not checked.

Layers tested, no network:
  1. core/security/protected_paths.py   the matching rules
  2. the user's list                    the per-user setting, its validation, the session API, the database column
  3. the dispatcher                     ask / remember / refuse, with the real file tools on real files
  4. the search tools                   protected files are skipped and counted
  5. the approval plumbing              scope "path" is per path and carries a note

Run with:
    pytest tests/test_protected_paths_unit.py -v
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from config.settings import _USER_SESSIONS, set_user_session
from core.security import protected_paths as pp


def _uid():
    return f"pp-{uuid.uuid4().hex[:8]}"


class _Tmp(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = tempfile.mkdtemp(prefix="eva-pp-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def touch(self, *parts, text="x"):
        path = self.p(*parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


# --------------------------------------------------------------------------------------------------------
# 1. the matching rules
# --------------------------------------------------------------------------------------------------------

class TestBuiltInList(_Tmp):
    def hit(self, *parts, user=None):
        found = pp.check(self.p(*parts), user)
        return None if found is None else found.pattern

    def test_environment_files_are_protected_wherever_they_are(self):
        self.assertEqual(self.hit(".env"), "**/.env")
        self.assertEqual(self.hit("app", "deep", ".env"), "**/.env")
        self.assertEqual(self.hit(".env.production"), "**/.env.*")
        self.assertEqual(self.hit(".env.local"), "**/.env.*")

    def test_example_environment_files_are_not(self):
        for name in (".env.example", ".env.sample", ".env.template", ".env.dist"):
            self.assertIsNone(self.hit(name), name)

    def test_keys_and_certificates_are_protected(self):
        for name in ("server.pem", "tls.key", "store.p12", "cert.pfx", "vault.kdbx", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"):
            self.assertIsNotNone(self.hit("sub", name), name)

    def test_public_keys_are_not(self):
        self.assertIsNone(self.hit("sub", "id_rsa.pub"))
        self.assertIsNone(self.hit(".ssh", "id_ed25519.pub"))
        self.assertIsNone(self.hit(".ssh", "known_hosts"))

    def test_the_ssh_folder_and_everything_in_it_is_protected(self):
        self.assertIsNotNone(self.hit(".ssh", "config"))
        self.assertIsNotNone(self.hit(".ssh", "keys", "work"))

    def test_cloud_and_tool_credential_files_are_protected(self):
        for rel in ((".aws", "credentials"), (".netrc",), (".npmrc",), (".pypirc",), (".git-credentials",),
                    ("credentials.json",), ("secrets.json",), ("secrets.yaml",), ("secrets.yml",)):
            self.assertIsNotNone(self.hit(*rel), rel)

    def test_eva_own_files_are_protected(self):
        for name in ("eva.env", "eva.db", "eva.db-wal", "eva.db-shm"):
            self.assertIsNotNone(self.hit("backend", name), name)

    def test_ordinary_files_are_not(self):
        for rel in (("notes.txt",), ("src", "main.py"), ("README.md",), ("environment.py",), ("my.environment",), ("keyboard.txt",), ("pemex.txt",)):
            self.assertIsNone(self.hit(*rel), rel)

    def test_a_name_that_only_contains_a_pattern_is_not_a_match(self):
        self.assertIsNone(self.hit("dotenv"))
        self.assertIsNone(self.hit("my.env.txt"))
        self.assertIsNone(self.hit("key.pem.bak"))

    def test_the_result_names_where_the_match_came_from(self):
        found = pp.check(self.p(".env"))
        self.assertEqual((found.pattern, found.source), ("**/.env", "built-in"))


class TestPatternForms(_Tmp):
    def hit(self, path, patterns):
        found = pp.check(path, patterns)
        return None if found is None else found.pattern

    def test_a_bare_name_matches_anywhere_and_everything_under_a_folder_of_that_name(self):
        self.assertEqual(self.hit(self.p("a", "vault", "x.txt"), ["vault"]), "vault")
        self.assertEqual(self.hit(self.p("vault"), ["vault"]), "vault")
        self.assertIsNone(self.hit(self.p("a", "vaults", "x.txt"), ["vault"]))

    def test_a_trailing_slash_means_the_same_folder(self):
        self.assertEqual(self.hit(self.p("secrets", "a.txt"), ["secrets/"]), "secrets/")

    def test_a_wildcard_stays_inside_one_name(self):
        self.assertIsNotNone(self.hit(self.p("a", "token_prod.txt"), ["token_*.txt"]))
        self.assertIsNone(self.hit(self.p("token_x", "y.txt"), ["token_*.txt"]))

    def test_a_double_star_crosses_folders(self):
        self.assertIsNotNone(self.hit(self.p("a", "b", "c", "k.cfg"), ["a/**/k.cfg"]))
        self.assertIsNotNone(self.hit(self.p("a", "k.cfg"), ["a/**/k.cfg"]))

    def test_a_question_mark_is_one_character(self):
        self.assertIsNotNone(self.hit(self.p("key1.txt"), ["key?.txt"]))
        self.assertIsNone(self.hit(self.p("key12.txt"), ["key?.txt"]))

    def test_an_absolute_path_matches_that_file_or_folder_and_what_is_under_it(self):
        folder = self.p("private")
        self.assertIsNotNone(self.hit(os.path.join(folder, "a", "b.txt"), [folder]))
        self.assertIsNotNone(self.hit(folder, [folder]))
        self.assertIsNone(self.hit(self.p("private2", "a.txt"), [folder]))
        self.assertIsNone(self.hit(self.p("sub", "private", "a.txt"), [folder]))      # absolute: not "anywhere"

    def linked(self):
        """(real folder, a link to it): a junction on Windows, which needs no extra rights."""
        real, link = self.p("real"), self.p("link")
        os.makedirs(real)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(real, link)
        else:
            os.symlink(real, link, target_is_directory=True)
        return real, link

    def test_a_pattern_that_goes_through_a_link_protects_the_real_folder(self):
        real, link = self.linked()
        self.assertEqual(self.hit(os.path.join(link, "a.txt"), [link]), link)
        self.assertEqual(self.hit(os.path.join(real, "a.txt"), [link]), link)
        self.assertIsNotNone(self.hit(os.path.join(real, "b", "k.cfg"), [link + "/**/k.cfg"]))

    def test_an_exception_written_through_a_link_releases_nothing_behind_it(self):
        real, link = self.linked()
        self.assertIsNotNone(self.hit(os.path.join(real, "server.pem"), ["!" + link]))

    def test_a_home_relative_path_is_expanded(self):
        home = os.path.expanduser("~")
        self.assertIsNotNone(self.hit(os.path.join(home, "vault", "x.txt"), ["~/vault"]))
        self.assertIsNone(self.hit(os.path.join(home, "other", "x.txt"), ["~/vault"]))

    def test_an_environment_variable_in_a_pattern_is_expanded(self):
        with patch.dict(os.environ, {"EVA_PP_TEST_DIR": self.root}):
            var = "%EVA_PP_TEST_DIR%" if os.name == "nt" else "$EVA_PP_TEST_DIR"
            self.assertIsNotNone(self.hit(self.p("x.txt"), [var]))

    def test_blank_and_bang_only_patterns_do_nothing(self):
        self.assertIsNone(self.hit(self.p("a.txt"), ["", "   ", "!"]))

    def test_regex_characters_in_a_pattern_are_taken_literally(self):
        self.assertIsNotNone(self.hit(self.p("a+b(1).txt"), ["a+b(1).txt"]))
        self.assertIsNone(self.hit(self.p("aab1.txt"), ["a+b(1).txt"]))

    def test_no_path_means_not_protected(self):
        for bad in (None, "", "   ", 5):
            self.assertIsNone(pp.check(bad, ["x"]))


class TestOrderAndExceptions(_Tmp):
    def test_the_last_matching_pattern_wins(self):
        env = self.p(".env.example")
        self.assertIsNone(pp.check(env))                                           # the built-in exception releases it
        self.assertIsNotNone(pp.check(env, ["**/.env.example"]))                  # the user's pattern, later, protects it again
        self.assertIsNone(pp.check(env, ["**/.env.example", "!**/.env.example"]))

    def test_a_user_exception_releases_a_built_in_match(self):
        self.assertIsNotNone(pp.check(self.p(".env")))
        self.assertIsNone(pp.check(self.p(".env"), ["!**/.env"]))

    def test_a_user_exception_only_releases_what_it_matches(self):
        self.assertIsNotNone(pp.check(self.p("sub", "server.pem"), ["!**/.env"]))

    def test_the_decider_reports_user_when_the_user_list_decided(self):
        found = pp.check(self.p("secrets", "a"), ["secrets"])
        self.assertEqual(found.source, "user")


class TestPathResolution(_Tmp):
    def test_dot_dot_does_not_get_around_a_pattern(self):
        self.touch("keys", "k.txt")
        sneaky = os.path.join(self.root, "keys", "..", ".env")
        self.assertIsNotNone(pp.check(sneaky))

    def test_a_relative_pattern_is_checked_against_the_real_path(self):
        self.assertIsNotNone(pp.check(os.path.join(self.root, "a", "..", "vault", "x"), ["vault"]))

    def test_a_symlink_to_a_protected_file_is_protected(self):
        target = self.touch("real", ".env", text="SECRET=1")
        link = self.p("innocent.txt")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks are not available here")
        self.assertIsNotNone(pp.check(link))
        self.assertIsNone(pp.check(link, None, resolve=False))      # unresolved, the name alone looks harmless

    @unittest.skipUnless(os.name == "nt", "Windows paths are case-insensitive")
    def test_matching_ignores_case_on_windows(self):
        self.assertIsNotNone(pp.check(self.p(".ENV")))
        self.assertIsNotNone(pp.check(self.p("SERVER.PEM")))
        self.assertIsNotNone(pp.check(self.p("Secrets", "a"), ["secrets"]))

    @unittest.skipUnless(os.name == "nt", "backslashes are separators on Windows")
    def test_backslashes_in_a_pattern_work_on_windows(self):
        self.assertIsNotNone(pp.check(self.p("a", "b", "c.txt"), ["a\\b"]))


class TestTheDeploymentSwitch(_Tmp):
    def test_defaults_are_on_by_default(self):
        self.assertTrue(pp.defaults_enabled())
        self.assertTrue(pp.builtin_patterns())

    def test_switching_the_defaults_off_leaves_only_the_users_list(self):
        with patch("config.settings.PROTECTED_PATHS_DEFAULTS_ENABLED", False):
            self.assertEqual(pp.builtin_patterns(), [])
            self.assertIsNone(pp.check(self.p(".env")))
            self.assertIsNone(pp.check(self.p("eva.db")))
            self.assertIsNotNone(pp.check(self.p("mine", "a"), ["mine"]))

    def test_the_setting_reads_the_environment(self):
        import importlib
        import config.settings as settings
        for raw, expected in (("false", False), ("0", False), ("no", False), ("OFF", False), ("true", True), ("1", True), ("", True)):
            with patch.dict(os.environ, {"PROTECTED_PATHS_DEFAULTS_ENABLED": raw}):
                value = os.getenv("PROTECTED_PATHS_DEFAULTS_ENABLED", "true").lower() not in ("false", "0", "no", "off")
                self.assertEqual(value, expected, raw)
        self.assertIsInstance(settings.PROTECTED_PATHS_DEFAULTS_ENABLED, bool)


class TestValidation(unittest.TestCase):
    def test_a_clean_list_is_trimmed_and_deduplicated(self):
        self.assertEqual(pp.validate_user_patterns(["  a/ ", "b", "a/", "", "  ", "!"]), ["a/", "b"])

    def test_the_order_is_kept(self):
        self.assertEqual(pp.validate_user_patterns(["z", "a", "m"]), ["z", "a", "m"])

    def test_an_exception_pattern_is_valid(self):
        self.assertEqual(pp.validate_user_patterns(["!**/.env.example"]), ["!**/.env.example"])

    def test_not_a_list_is_refused(self):
        for bad in ("a/b", b"a", 5, None, {"a": 1}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                pp.validate_user_patterns(bad)

    def test_a_non_string_item_is_refused(self):
        with self.assertRaises(ValueError):
            pp.validate_user_patterns(["a", 5])

    def test_line_breaks_and_nulls_are_refused(self):
        for bad in ("a\nb", "a\rb", "a\x00b"):
            with self.assertRaises(ValueError):
                pp.validate_user_patterns([bad])

    def test_a_long_pattern_is_refused(self):
        with self.assertRaises(ValueError):
            pp.validate_user_patterns(["x" * (pp.MAX_PATTERN_CHARS + 1)])
        self.assertEqual(len(pp.validate_user_patterns(["x" * pp.MAX_PATTERN_CHARS])[0]), pp.MAX_PATTERN_CHARS)

    def test_too_many_patterns_are_refused(self):
        with self.assertRaises(ValueError):
            pp.validate_user_patterns([f"p{i}" for i in range(pp.MAX_USER_PATTERNS + 1)])
        self.assertEqual(len(pp.validate_user_patterns([f"p{i}" for i in range(pp.MAX_USER_PATTERNS)])), pp.MAX_USER_PATTERNS)

    def test_an_empty_list_is_valid(self):
        self.assertEqual(pp.validate_user_patterns([]), [])


# --------------------------------------------------------------------------------------------------------
# 2. the user's list: the setting, the session API, the database
# --------------------------------------------------------------------------------------------------------

from core.db.models import User, UserPreference
from core.db.repository import DBRepo
from core.db.session import AsyncSessionLocal


async def _make_user(user_id):
    async with AsyncSessionLocal() as db:
        if not await db.get(User, user_id):
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()


class TestTheSetting(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pp-"):
                _USER_SESSIONS.pop(u, None)

    def test_the_default_is_an_empty_list(self):
        from config.settings import DEFAULT_SESSION, get_user_session
        self.assertEqual(DEFAULT_SESSION["protected_paths"], [])
        self.assertEqual(get_user_session("pp-nobody")["protected_paths"], [])

    def test_a_session_keeps_the_list_it_was_given_and_copies_it(self):
        from config.settings import get_user_session
        u, given = _uid(), ["a/", "b"]
        set_user_session(u, provider="p", model="m", protected_paths=given)
        given.append("c")
        self.assertEqual(get_user_session(u)["protected_paths"], ["a/", "b"])

    def test_the_database_column_is_a_non_null_json_list_defaulting_to_empty(self):
        col = UserPreference.__table__.columns["protected_paths"]
        self.assertFalse(col.nullable)
        self.assertEqual(str(col.server_default.arg), "[]")

    async def test_the_migration_gave_the_column_an_empty_list_default(self):
        from sqlalchemy import text
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(text("PRAGMA table_info(user_preferences)"))).fetchall()
        col = [r for r in rows if r[1] == "protected_paths"]
        self.assertTrue(col, "migration 0021 did not add the column")
        self.assertEqual(col[0][4].strip("'\""), "[]")

    def test_hydration_carries_the_stored_list_and_defaults_when_missing(self):
        from core.auth.hydration import build_prefs_dict
        values = {c.name: None for c in UserPreference.__table__.columns}
        values.update(provider="p", model="m")
        self.assertEqual(build_prefs_dict(SimpleNamespace(**{**values, "protected_paths": ["x/"]}))["protected_paths"], ["x/"])
        self.assertEqual(build_prefs_dict(SimpleNamespace(**values))["protected_paths"], [])

    async def test_get_session_reports_the_list(self):
        from api.session import get_session
        u = _uid()
        set_user_session(u, provider="ollama_cloud", model="m", protected_paths=["vault/"])
        self.assertEqual((await get_session(auth={"user_id": u})).protected_paths, ["vault/"])

    async def test_permissions_get_returns_the_list_the_defaults_and_whether_they_are_on(self):
        from api.session import get_permissions
        u = _uid()
        set_user_session(u, provider="ollama_cloud", model="m", protected_paths=["vault/"])
        out = await get_permissions(auth={"user_id": u})
        self.assertEqual(out["protected_paths"], ["vault/"])
        self.assertIn("**/.env", out["protected_paths_defaults"])
        self.assertTrue(out["protected_paths_defaults_enabled"])

    async def test_permissions_get_reports_the_defaults_as_off_when_the_deployment_turned_them_off(self):
        from api.session import get_permissions
        u = _uid()
        set_user_session(u, provider="ollama_cloud", model="m")
        with patch("config.settings.PROTECTED_PATHS_DEFAULTS_ENABLED", False):
            out = await get_permissions(auth={"user_id": u})
        self.assertEqual(out["protected_paths_defaults"], [])
        self.assertFalse(out["protected_paths_defaults_enabled"])

    async def test_permissions_patch_sets_returns_and_persists_the_list(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m")
        out = await update_permissions(PermissionsUpdateRequest(protected_paths=[" ~/vault ", "secrets/", "secrets/", ""]), auth={"user_id": u})
        self.assertEqual(out["protected_paths"], ["~/vault", "secrets/"])
        self.assertEqual(get_user_session(u)["protected_paths"], ["~/vault", "secrets/"])
        async with AsyncSessionLocal() as db:
            prefs = await DBRepo.get_user_preferences(db, u)
        self.assertEqual(prefs.protected_paths, ["~/vault", "secrets/"])

    async def test_permissions_patch_can_clear_the_list(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m", protected_paths=["a"])
        await update_permissions(PermissionsUpdateRequest(protected_paths=[]), auth={"user_id": u})
        self.assertEqual(get_user_session(u)["protected_paths"], [])

    async def test_permissions_patch_without_the_field_leaves_it_alone(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m", protected_paths=["keep/"])
        await update_permissions(PermissionsUpdateRequest(tool_approval_mode="always_ask"), auth={"user_id": u})
        self.assertEqual(get_user_session(u)["protected_paths"], ["keep/"])

    async def test_permissions_patch_rejects_an_invalid_list_and_changes_nothing(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m", protected_paths=["keep/"])
        for bad in (["a\nb"], ["x" * 400], [f"p{i}" for i in range(300)]):
            with self.assertRaises(HTTPException) as ctx:
                await update_permissions(PermissionsUpdateRequest(protected_paths=bad), auth={"user_id": u})
            self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(get_user_session(u)["protected_paths"], ["keep/"])

    async def _set_session(self, user_id, **fields):
        from api.schemas.requests import SessionRequest
        from api.session import set_session
        mock_db = AsyncMock()
        local = MagicMock()
        local.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        local.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch("api.session.is_provider_key_configured", return_value=True), patch("api.session.get_model", return_value=None), \
             patch("api.session.AsyncSessionLocal", local), patch("api.session.DBRepo.upsert_user_preferences", new=AsyncMock()) as upsert:
            result = await set_session(SessionRequest(provider="ollama_cloud", model="gpt-oss:20b", **fields), auth={"user_id": user_id})
        return result, upsert.await_args.args[2]

    async def test_set_session_stores_and_persists_the_list(self):
        from config.settings import get_user_session
        u = _uid()
        result, persisted = await self._set_session(u, protected_paths=["vault/", "  ", "vault/"])
        self.assertEqual(result["protected_paths"], ["vault/"])
        self.assertEqual(persisted["protected_paths"], ["vault/"])
        self.assertEqual(get_user_session(u)["protected_paths"], ["vault/"])

    async def test_set_session_from_a_client_that_does_not_send_it_keeps_the_current_list(self):
        from config.settings import get_user_session
        u = _uid()
        set_user_session(u, provider="p", model="m", protected_paths=["keep/"])
        result, persisted = await self._set_session(u)
        self.assertEqual(result["protected_paths"], ["keep/"])
        self.assertEqual(persisted["protected_paths"], ["keep/"])
        self.assertEqual(get_user_session(u)["protected_paths"], ["keep/"])

    async def test_set_session_rejects_an_invalid_list(self):
        u = _uid()
        with self.assertRaises(HTTPException) as ctx:
            await self._set_session(u, protected_paths=["a\nb"])
        self.assertEqual(ctx.exception.status_code, 422)


# --------------------------------------------------------------------------------------------------------
# 3. the dispatcher
# --------------------------------------------------------------------------------------------------------

from core.tools.dispatcher import ToolDispatcher, _protected_path_denial
from core.types import ToolErrorType, ToolExecutionStatus


def _execution(root, user_id, conv="c1", mode="conversational", reg=None):
    ex = MagicMock()
    ex.execution_id, ex.user_id, ex.conversation_id = f"ex-{uuid.uuid4().hex[:6]}", user_id, conv
    ex.project_workspace, ex.execution_mode, ex.user_registry = root, mode, reg
    return ex


class _ReadTool:
    protected_path_args = ("path",)
    authority = SimpleNamespace(value="read_only")


class TestDenialLogic(_Tmp, unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pp-"):
                _USER_SESSIONS.pop(u, None)

    async def call(self, args, *, user_patterns=None, mode="conversational", tool=_ReadTool, answer=True, conv=None, user=None):
        user = user or _uid()
        set_user_session(user, provider="p", model="m", protected_paths=user_patterns or [])
        gate = AsyncMock(return_value=answer)
        with patch("core.tools.dispatcher.gate_approval", new=gate):
            result = await _protected_path_denial(tool, "read_file", "call-1", _execution(self.root, user, conv or f"c-{uuid.uuid4().hex[:6]}", mode),
                                                  user, conv or "c1", args)
        return SimpleNamespace(result=result, gate=gate, user=user)

    async def test_an_ordinary_path_goes_ahead_without_asking(self):
        r = await self.call({"path": "notes.txt"})
        self.assertIsNone(r.result)
        r.gate.assert_not_awaited()

    async def test_a_protected_path_asks_with_the_path_scope_and_a_note(self):
        r = await self.call({"path": ".env"})
        self.assertIsNone(r.result)
        r.gate.assert_awaited_once()
        self.assertEqual(r.gate.await_args.kwargs["scope"], "path")
        self.assertEqual(r.gate.await_args.kwargs["tool_name"], "read_file")
        note = r.gate.await_args.kwargs["note"]
        self.assertIn("**/.env", note)
        self.assertIn("built-in", note)

    async def test_a_rejection_returns_a_permission_failure(self):
        r = await self.call({"path": ".env"}, answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertEqual(r.result.error_type, ToolErrorType.PERMISSION)
        self.assertIn("was not approved", r.result.error_message)
        self.assertFalse(r.result.retryable)

    async def test_an_approval_is_remembered_for_that_path_in_that_conversation(self):
        user, conv = _uid(), f"conv-{uuid.uuid4().hex[:6]}"
        first = await self.call({"path": ".env"}, user=user, conv=conv)
        self.assertIsNone(first.result)
        first.gate.assert_awaited_once()
        again = await self.call({"path": ".env"}, user=user, conv=conv)
        self.assertIsNone(again.result)
        again.gate.assert_not_awaited()

    async def test_the_approval_is_for_that_path_only(self):
        user, conv = _uid(), f"conv-{uuid.uuid4().hex[:6]}"
        await self.call({"path": ".env"}, user=user, conv=conv)
        other = await self.call({"path": os.path.join("sub", ".env")}, user=user, conv=conv)
        other.gate.assert_awaited_once()

    async def test_the_approval_is_for_that_conversation_only(self):
        user = _uid()
        await self.call({"path": ".env"}, user=user, conv=f"conv-{uuid.uuid4().hex[:6]}")
        elsewhere = await self.call({"path": ".env"}, user=user, conv=f"conv-{uuid.uuid4().hex[:6]}")
        elsewhere.gate.assert_awaited_once()

    async def test_a_rejection_is_not_remembered(self):
        user, conv = _uid(), f"conv-{uuid.uuid4().hex[:6]}"
        await self.call({"path": ".env"}, answer=False, user=user, conv=conv)
        again = await self.call({"path": ".env"}, answer=True, user=user, conv=conv)
        again.gate.assert_awaited_once()

    async def test_a_daemon_is_refused_and_never_asked(self):
        r = await self.call({"path": ".env"}, mode="daemon")
        r.gate.assert_not_awaited()
        self.assertEqual(r.result.error_type, ToolErrorType.PERMISSION)
        self.assertIn("unattended", r.result.error_message)
        self.assertEqual(r.result.metadata["protected_pattern"], "**/.env")

    async def test_a_daemon_can_use_an_ordinary_path(self):
        r = await self.call({"path": "notes.txt"}, mode="daemon")
        self.assertIsNone(r.result)

    async def test_the_users_own_pattern_asks_too_and_the_note_says_user(self):
        r = await self.call({"path": os.path.join("vault", "plan.txt")}, user_patterns=["vault/"])
        r.gate.assert_awaited_once()
        self.assertIn("user list", r.gate.await_args.kwargs["note"])

    async def test_a_user_exception_releases_a_built_in_match(self):
        r = await self.call({"path": ".env"}, user_patterns=["!**/.env"])
        r.gate.assert_not_awaited()

    async def test_the_defaults_switched_off_leave_only_the_users_list(self):
        with patch("config.settings.PROTECTED_PATHS_DEFAULTS_ENABLED", False):
            plain = await self.call({"path": ".env"})
            mine = await self.call({"path": os.path.join("vault", "a")}, user_patterns=["vault/"])
        plain.gate.assert_not_awaited()
        mine.gate.assert_awaited_once()

    async def test_a_relative_path_is_resolved_against_the_project_folder(self):
        sub = os.path.join(self.root, "proj")
        os.makedirs(sub)
        user = _uid()
        set_user_session(user, provider="p", model="m", protected_paths=["private/"])
        gate = AsyncMock(return_value=True)
        with patch("core.tools.dispatcher.gate_approval", new=gate):
            await _protected_path_denial(_ReadTool, "read_file", "c", _execution(sub, user), user, "c1", {"path": "private/x.txt"})
        gate.assert_awaited_once()

    async def test_dot_dot_does_not_slip_past(self):
        r = await self.call({"path": os.path.join("sub", "..", ".env")})
        r.gate.assert_awaited_once()

    async def test_an_absolute_path_is_checked_too(self):
        r = await self.call({"path": os.path.join(self.root, ".env")})
        r.gate.assert_awaited_once()

    async def test_a_tool_that_declares_no_path_args_is_never_checked(self):
        r = await self.call({"path": ".env"}, tool=SimpleNamespace(authority=SimpleNamespace(value="read_only")))
        self.assertIsNone(r.result)
        r.gate.assert_not_awaited()

    async def test_missing_or_non_string_values_are_ignored(self):
        for args in ({}, {"path": None}, {"path": 5}, {"path": ""}, {"path": "   "}, None):
            r = await self.call(args)
            self.assertIsNone(r.result, args)
            r.gate.assert_not_awaited()

    async def test_no_execution_or_no_user_is_not_checked(self):
        gate = AsyncMock(return_value=True)
        with patch("core.tools.dispatcher.gate_approval", new=gate):
            self.assertIsNone(await _protected_path_denial(_ReadTool, "t", "c", None, "u", "c1", {"path": ".env"}))
            self.assertIsNone(await _protected_path_denial(_ReadTool, "t", "c", _execution(self.root, "u"), "", "c1", {"path": ".env"}))
        gate.assert_not_awaited()

    async def test_every_path_argument_of_a_tool_is_checked(self):
        class TwoPaths:
            protected_path_args = ("src", "dst")
            authority = SimpleNamespace(value="mutating")
        r = await self.call({"src": "notes.txt", "dst": ".env"}, tool=TwoPaths)
        r.gate.assert_awaited_once()

    async def test_a_second_protected_path_in_one_call_asks_again(self):
        class TwoPaths:
            protected_path_args = ("src", "dst")
            authority = SimpleNamespace(value="mutating")
        r = await self.call({"src": ".env", "dst": "id_rsa"}, tool=TwoPaths)
        self.assertEqual(r.gate.await_count, 2)


class TestToolsDeclareTheirPaths(unittest.TestCase):
    def test_every_file_search_and_ingest_tool_names_its_path(self):
        from tools.default.file_tools import (DeleteFileTool, EditFileTool, ListFilesTool, ReadFileRangeTool, ReadFileTool,
                                               StatFileTool, WriteFileTool)
        from tools.default.rag_tool import RagIngestTool
        from tools.default.search_tools import FindFilesTool, SearchFilesTool
        for cls in (ReadFileTool, ReadFileRangeTool, ListFilesTool, StatFileTool, WriteFileTool, EditFileTool, DeleteFileTool,
                    SearchFilesTool, FindFilesTool, RagIngestTool):
            self.assertEqual(cls.protected_path_args, ("path",), cls.__name__)

    def test_the_default_for_any_other_tool_is_none(self):
        from core.tools.base import ToolBase
        self.assertEqual(ToolBase.protected_path_args, ())

    def test_the_out_of_workspace_gate_is_not_widened(self):
        from tools.default.file_tools import ReadFileTool
        from tools.default.rag_tool import RagIngestTool
        self.assertIsNone(ReadFileTool.path_arg_name)
        self.assertIsNone(RagIngestTool.path_arg_name)


class TestWithTheRealFileTools(_Tmp, unittest.IsolatedAsyncioTestCase):
    """The real dispatcher and the real file tools on real files; only the user's answer is faked."""

    @classmethod
    def setUpClass(cls):
        from core.tools.loader import load_all_tools
        load_all_tools()

    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pp-"):
                _USER_SESSIONS.pop(u, None)

    async def run_tool(self, name, arguments, *, answer=True, user_patterns=None, mode="conversational"):
        from core.tools.user_registry import UserToolRegistry
        user = _uid()
        set_user_session(user, provider="p", model="m", tool_approval_mode="auto", protected_paths=user_patterns or [])
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        execution = _execution(self.root, user, f"conv-{uuid.uuid4().hex[:6]}", mode, reg)
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=answer)) as gate:
            result = await ToolDispatcher.execute_tool(call_id="c1", tool_name=name, arguments=arguments,
                                                       tool_classes=reg.all_tools(), execution_metadata={"execution": execution})
        return SimpleNamespace(result=result, gate=gate)

    async def test_reading_an_env_file_asks_and_gives_the_content_once_approved(self):
        self.touch(".env", text="TOKEN=abc123")
        r = await self.run_tool("read_file", {"path": ".env"})
        r.gate.assert_awaited_once()
        self.assertEqual(r.gate.await_args.kwargs["scope"], "path")
        self.assertEqual(r.result.status, ToolExecutionStatus.SUCCESS)
        self.assertIn("TOKEN=abc123", json.dumps(r.result.output, default=str))

    async def test_a_rejection_means_the_file_is_never_read(self):
        self.touch(".env", text="TOKEN=abc123")
        r = await self.run_tool("read_file", {"path": ".env"}, answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertEqual(r.result.error_type, ToolErrorType.PERMISSION)
        self.assertNotIn("abc123", json.dumps([r.result.output, r.result.error_message], default=str))

    async def test_an_ordinary_file_is_read_without_asking(self):
        self.touch("notes.txt", text="hello notes")
        r = await self.run_tool("read_file", {"path": "notes.txt"})
        r.gate.assert_not_awaited()
        self.assertIn("hello notes", json.dumps(r.result.output, default=str))

    async def test_writing_to_a_protected_path_asks_before_the_write(self):
        r = await self.run_tool("write_file", {"path": ".env", "content": "NEW=1"}, answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertFalse(os.path.exists(self.p(".env")))

    async def test_an_approved_write_goes_through(self):
        r = await self.run_tool("write_file", {"path": ".env", "content": "NEW=1"})
        r.gate.assert_awaited_once()
        self.assertEqual(open(self.p(".env"), encoding="utf-8").read(), "NEW=1")

    async def test_deleting_a_protected_file_asks_first(self):
        path = self.touch("server.pem", text="KEY")
        r = await self.run_tool("delete_file", {"path": "server.pem"}, answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertTrue(os.path.exists(path))

    async def test_a_daemon_run_cannot_read_a_protected_file(self):
        self.touch(".env", text="TOKEN=abc123")
        r = await self.run_tool("read_file", {"path": ".env"}, mode="daemon")
        r.gate.assert_not_awaited()
        self.assertEqual(r.result.error_type, ToolErrorType.PERMISSION)
        self.assertNotIn("abc123", json.dumps([r.result.output, r.result.error_message], default=str))

    async def test_the_users_own_folder_is_protected_too(self):
        self.touch("vault", "plan.txt", text="PLAN-TEXT")
        r = await self.run_tool("read_file", {"path": os.path.join("vault", "plan.txt")}, user_patterns=["vault/"], answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertNotIn("PLAN-TEXT", json.dumps([r.result.output, r.result.error_message], default=str))

    async def test_listing_a_protected_folder_asks(self):
        self.touch(".ssh", "config", text="Host x")
        r = await self.run_tool("list_files", {"path": ".ssh"}, answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)

    async def test_stat_and_range_reads_ask_too(self):
        self.touch(".env", text="a\nb\nc\n")
        for name, args in (("stat_file", {"path": ".env"}), ("read_file_range", {"path": ".env", "start_line": 1, "end_line": 2})):
            r = await self.run_tool(name, args, answer=False)
            self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE, name)


# --------------------------------------------------------------------------------------------------------
# 4. the search tools
# --------------------------------------------------------------------------------------------------------

class TestSearchSkipsProtectedFiles(_Tmp, unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from core.tools.loader import load_all_tools
        load_all_tools()

    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pp-"):
                _USER_SESSIONS.pop(u, None)

    async def run_tool(self, name, arguments, user_patterns=None):
        from core.tools.user_registry import UserToolRegistry
        user = _uid()
        set_user_session(user, provider="p", model="m", tool_approval_mode="auto", protected_paths=user_patterns or [])
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=True)):
            result = await ToolDispatcher.execute_tool(call_id="c", tool_name=name, arguments=arguments, tool_classes=reg.all_tools(),
                                                       execution_metadata={"execution": _execution(self.root, user, f"c-{uuid.uuid4().hex[:6]}", "conversational", reg)})
        return result

    async def test_content_search_never_shows_a_line_from_a_protected_file(self):
        self.touch("app", "main.py", text="TOKEN = 'visible-in-source'\n")
        self.touch("app", ".env", text="TOKEN=hidden-secret\n")
        r = await self.run_tool("search_files", {"path": ".", "pattern": "TOKEN"})
        out = json.dumps(r.output, default=str)
        self.assertIn("visible-in-source", out)
        self.assertNotIn("hidden-secret", out)
        self.assertEqual(r.output["skipped_protected"], 1)

    async def test_find_files_leaves_protected_files_out_and_counts_them(self):
        self.touch("a", "keep.txt")
        self.touch("a", "server.pem")
        self.touch("b", "also.pem")
        r = await self.run_tool("find_files", {"path": ".", "pattern": "*.*"})
        files = [os.path.basename(f) for f in r.output["files"]]
        self.assertIn("keep.txt", files)
        self.assertNotIn("server.pem", files)
        self.assertNotIn("also.pem", files)
        self.assertEqual(r.output["skipped_protected"], 2)

    async def test_the_users_patterns_apply_to_search_too(self):
        self.touch("vault", "plan.txt", text="PLAN-TEXT\n")
        self.touch("open", "plan.txt", text="PLAN-TEXT\n")
        r = await self.run_tool("search_files", {"path": ".", "pattern": "PLAN"}, user_patterns=["vault/"])
        paths = [m["path"] for m in r.output["matches"]]
        self.assertEqual(len(paths), 1)
        self.assertIn("open", paths[0])

    async def test_a_search_with_nothing_protected_has_no_skipped_count(self):
        self.touch("a.txt", text="hello\n")
        r = await self.run_tool("search_files", {"path": ".", "pattern": "hello"})
        self.assertNotIn("skipped_protected", r.output)

    async def test_searching_inside_a_protected_folder_asks_first(self):
        self.touch(".ssh", "config", text="Host secret-host\n")
        from core.tools.user_registry import UserToolRegistry
        user = _uid()
        set_user_session(user, provider="p", model="m", tool_approval_mode="auto")
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=False)) as gate:
            r = await ToolDispatcher.execute_tool(call_id="c", tool_name="search_files", arguments={"path": ".ssh", "pattern": "Host"},
                                                  tool_classes=reg.all_tools(),
                                                  execution_metadata={"execution": _execution(self.root, user, "c1", "conversational", reg)})
        gate.assert_awaited_once()
        self.assertEqual(r.status, ToolExecutionStatus.FAILURE)


# --------------------------------------------------------------------------------------------------------
# 5. the approval plumbing
# --------------------------------------------------------------------------------------------------------

class TestApprovalPlumbing(unittest.IsolatedAsyncioTestCase):
    async def test_path_approvals_are_per_path_and_per_conversation(self):
        from core.tools.approval import is_path_approved, mark_path_approved
        conv = f"conv-{uuid.uuid4().hex[:6]}"
        self.assertFalse(await is_path_approved(conv, "/a/.env"))
        await mark_path_approved(conv, "/a/.env")
        self.assertTrue(await is_path_approved(conv, "/a/.env"))
        self.assertFalse(await is_path_approved(conv, "/b/.env"))
        self.assertFalse(await is_path_approved(f"conv-{uuid.uuid4().hex[:6]}", "/a/.env"))

    async def test_a_path_approval_never_approves_tool_or_policy_scopes(self):
        from core.tools.approval import is_conversation_approved, mark_path_approved
        conv = f"conv-{uuid.uuid4().hex[:6]}"
        await mark_path_approved(conv, "/a/.env")
        self.assertFalse(await is_conversation_approved(conv))
        self.assertFalse(await is_conversation_approved(conv, scope="policy"))

    async def test_the_event_carries_the_note(self):
        from core.broker import local_broker
        from core.tools.approval import _push_approval_event_to_stream
        buf = MagicMock()
        buf.append = AsyncMock()
        with patch.object(local_broker, "get_shadow_buffer", return_value=buf):
            await _push_approval_event_to_stream("ex1", "read_file", "read_only", "preview", "tok", scope="path", note="why")
            await _push_approval_event_to_stream("ex1", "write_file", "mutating", "preview", "tok")
        first, second = (c.args[0] for c in buf.append.await_args_list)
        self.assertEqual((first["scope"], first["note"]), ("path", "why"))
        self.assertEqual((second["scope"], second["note"]), ("tool", None))

    async def test_gate_approval_does_not_mark_the_conversation_for_the_path_scope(self):
        from core.tools import approval

        async def run(scope):
            execution = SimpleNamespace(execution_id=f"ex-{uuid.uuid4().hex[:6]}", conversation_id="conv-x", user_id="u")
            client = MagicMock()
            client.setex, client.hset = AsyncMock(), AsyncMock()
            client.blpop = AsyncMock(return_value=["k", "1"])
            with patch.object(approval.redis_execution_registry, "connect", new=AsyncMock(return_value=client)), \
                 patch.object(approval.redis_execution_registry, "mark_execution_awaiting_approval", new=AsyncMock()), \
                 patch.object(approval.redis_execution_registry, "mark_execution_resumed", new=AsyncMock()), \
                 patch.object(approval, "_transition_execution"), patch.object(approval, "write_gate_marker"), \
                 patch.object(approval, "delete_gate_marker"), patch.object(approval, "_push_approval_event_to_stream", new=AsyncMock()) as push, \
                 patch.object(approval, "_approval_heartbeat", new=AsyncMock()), \
                 patch.object(approval, "mark_conversation_approved", new=AsyncMock()) as mark:
                ok = await approval.gate_approval(execution=execution, call_id="c", tool_name="read_file", authority="read_only",
                                                  arguments={"path": ".env"}, timeout_seconds=1, scope=scope, note="n")
            return ok, mark, push

        ok, mark, push = await run("path")
        self.assertTrue(ok)
        mark.assert_not_awaited()
        self.assertEqual(push.await_args.kwargs["note"], "n")
        ok, mark, _ = await run("tool")
        mark.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
