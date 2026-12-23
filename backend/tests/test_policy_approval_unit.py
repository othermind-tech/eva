# tests/test_policy_approval_unit.py
"""
Policy approval (2026-11-17): who decides a change to a project's policies.eva.

policies.eva is injected into every prompt of the project, so whoever changes it -- the agent through
project_artifact_write, the post-turn ProjectArtifactUpdater, or a daemon -- the user decides, by the per-user
setting policy_approval_mode ("always_ask" default | "per_conversation" | "auto"). Other project files
(tasks / knowledge / errors) are never gated.

Layers tested, each with the real code and only the outside world faked (the LLM, the approval wait):
  1. the setting: default, GET/PATCH /session/permissions, hydration;
  2. core/project/policy_approval.py: modes, instruction validation, applying, proposals, expiry, deciding;
  3. the dispatcher gate for project_artifact_write(file="policies") and its end-to-end behaviour;
  4. the tool's own daemon path (never blocked: the change waits as a proposal, or applies in auto);
  5. the per-conversation approval scopes ("tool" vs "policy") and the approval event;
  6. the proposals API (list / approve / reject, ownership, expiry).
The post-turn updater path is covered in tests/test_project_artifact_updater_untrusted_input_unit.py.

Run with:
    pytest tests/test_policy_approval_unit.py -v
"""

from __future__ import annotations

import shutil
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from config.settings import _USER_SESSIONS, set_user_session
from core.db.models import User, UserPreference
from core.db.repository import DBRepo, PolicyProposalRepo, ProjectRepo
from core.db.session import AsyncSessionLocal
from core.project.eva_format import read_file as read_eva_file
from core.project.manager import ProjectManager

RULE = "Always run the linter before committing"


def _uid(prefix="pa"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_user(user_id):
    async with AsyncSessionLocal() as db:
        if not await db.get(User, user_id):
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()


def _set_mode(user_id, mode):
    set_user_session(user_id, provider="ollama_cloud", model="m", policy_approval_mode=mode)


class _Workspace:
    """A real project workspace for one user (cleaned up after the test)."""

    def __init__(self, test: unittest.TestCase, user_id: str, project_id: str | None = None):
        self.user_id = user_id
        self.project_id = project_id or _uid("proj")
        self.root = ProjectManager.init_workspace(user_id, self.project_id, name="pa")
        test.addCleanup(shutil.rmtree, self.root, True)

    def art(self, name):
        return read_eva_file(ProjectManager.get_artifact_path(self.user_id, self.project_id, name, self.root)) or ""

    def journal(self):
        return self.art("journal.eva")


# --------------------------------------------------------------------------------------------------------
# 1. the setting
# --------------------------------------------------------------------------------------------------------

class TestTheSetting(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    def test_the_default_asks(self):
        from config.settings import DEFAULT_SESSION, get_user_session
        self.assertEqual(DEFAULT_SESSION["policy_approval_mode"], "always_ask")
        self.assertEqual(get_user_session("pa-nobody-ever")["policy_approval_mode"], "always_ask")

    def test_tool_approval_default_is_unchanged(self):
        from config.settings import DEFAULT_SESSION
        self.assertEqual(DEFAULT_SESSION["tool_approval_mode"], "auto")

    def test_a_session_keeps_the_mode_it_was_given(self):
        from config.settings import get_user_session
        u = _uid()
        set_user_session(u, provider="p", model="m", policy_approval_mode="per_conversation")
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "per_conversation")
        v = _uid()
        set_user_session(v, provider="p", model="m")
        self.assertEqual(get_user_session(v)["policy_approval_mode"], "always_ask")

    def test_the_column_default_is_always_ask_for_existing_and_new_rows(self):
        col = UserPreference.__table__.columns["policy_approval_mode"]
        self.assertFalse(col.nullable)
        self.assertEqual(col.default.arg, "always_ask")
        self.assertEqual(str(col.server_default.arg), "always_ask")

    def test_hydration_carries_the_stored_mode_and_defaults_when_missing(self):
        from core.auth.hydration import build_prefs_dict
        values = {c.name: None for c in UserPreference.__table__.columns}
        values.update(provider="p", model="m")
        self.assertEqual(build_prefs_dict(SimpleNamespace(**{**values, "policy_approval_mode": "auto"}))["policy_approval_mode"], "auto")
        self.assertEqual(build_prefs_dict(SimpleNamespace(**values))["policy_approval_mode"], "always_ask")

    async def test_get_session_reports_the_mode(self):
        from api.session import get_session
        u = _uid()
        set_user_session(u, provider="ollama_cloud", model="m", policy_approval_mode="auto")
        self.assertEqual((await get_session(auth={"user_id": u})).policy_approval_mode, "auto")
        v = _uid()
        set_user_session(v, provider="ollama_cloud", model="m")
        self.assertEqual((await get_session(auth={"user_id": v})).policy_approval_mode, "always_ask")

    async def test_permissions_get_returns_the_mode(self):
        from api.session import get_permissions
        u = _uid()
        _set_mode(u, "per_conversation")
        self.assertEqual((await get_permissions(auth={"user_id": u}))["policy_approval_mode"], "per_conversation")

    async def test_permissions_patch_sets_returns_and_persists_the_mode(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        u = _uid()
        await _make_user(u)
        _set_mode(u, "always_ask")
        out = await update_permissions(PermissionsUpdateRequest(policy_approval_mode="auto"), auth={"user_id": u})
        self.assertEqual(out["policy_approval_mode"], "auto")
        self.assertEqual(out["tool_approval_mode"], "auto")                    # untouched
        from config.settings import get_user_session
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "auto")
        async with AsyncSessionLocal() as db:
            prefs = await DBRepo.get_user_preferences(db, u)
        self.assertEqual(prefs.policy_approval_mode, "auto")

    async def test_permissions_patch_rejects_an_unknown_mode_and_changes_nothing(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        _set_mode(u, "always_ask")
        with self.assertRaises(HTTPException) as ctx:
            await update_permissions(PermissionsUpdateRequest(policy_approval_mode="whenever"), auth={"user_id": u})
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "always_ask")

    async def _set_session(self, user_id, **body_fields):
        from api.schemas.requests import SessionRequest
        from api.session import set_session
        mock_db = AsyncMock()
        local = MagicMock()
        local.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        local.return_value.__aexit__ = AsyncMock(return_value=False)
        body = SessionRequest(provider="ollama_cloud", model="gpt-oss:20b", **body_fields)
        with patch("api.session.is_provider_key_configured", return_value=True),              patch("api.session.get_model", return_value=None),              patch("api.session.AsyncSessionLocal", local),              patch("api.session.DBRepo.upsert_user_preferences", new=AsyncMock()) as upsert:
            result = await set_session(body, auth={"user_id": user_id})
        return result, upsert.await_args.args[2]

    async def test_set_session_stores_and_persists_a_valid_mode(self):
        from config.settings import get_user_session
        u = _uid()
        result, persisted = await self._set_session(u, policy_approval_mode="auto")
        self.assertEqual(result["policy_approval_mode"], "auto")
        self.assertEqual(persisted["policy_approval_mode"], "auto")
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "auto")

    async def test_set_session_from_an_older_client_keeps_the_users_current_mode(self):
        from config.settings import get_user_session
        u = _uid()
        _set_mode(u, "per_conversation")
        result, persisted = await self._set_session(u)                      # field not sent
        self.assertEqual(result["policy_approval_mode"], "per_conversation")
        self.assertEqual(persisted["policy_approval_mode"], "per_conversation")
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "per_conversation")

    async def test_set_session_for_a_new_user_defaults_to_ask(self):
        result, persisted = await self._set_session(_uid())
        self.assertEqual(result["policy_approval_mode"], "always_ask")
        self.assertEqual(persisted["policy_approval_mode"], "always_ask")

    async def test_set_session_with_an_unknown_mode_falls_back_to_ask_never_auto(self):
        result, _ = await self._set_session(_uid(), policy_approval_mode="whenever")
        self.assertEqual(result["policy_approval_mode"], "always_ask")

    async def test_permissions_patch_without_the_field_leaves_it_alone(self):
        from api.session import PermissionsUpdateRequest, update_permissions
        from config.settings import get_user_session
        u = _uid()
        await _make_user(u)
        _set_mode(u, "per_conversation")
        await update_permissions(PermissionsUpdateRequest(tool_approval_mode="always_ask"), auth={"user_id": u})
        self.assertEqual(get_user_session(u)["policy_approval_mode"], "per_conversation")


# --------------------------------------------------------------------------------------------------------
# 2. core/project/policy_approval.py
# --------------------------------------------------------------------------------------------------------

from core.project import policy_approval as pa


class TestModes(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def test_always_ask_needs_approval(self):
        u = _uid(); _set_mode(u, "always_ask")
        self.assertTrue(await pa.policy_change_needs_approval(u, "c1"))

    async def test_auto_needs_none(self):
        u = _uid(); _set_mode(u, "auto")
        self.assertFalse(await pa.policy_change_needs_approval(u, "c1"))

    async def test_per_conversation_asks_until_the_conversation_is_approved(self):
        u = _uid(); _set_mode(u, "per_conversation")
        with patch("core.tools.approval.is_conversation_approved", new=AsyncMock(return_value=False)) as m:
            self.assertTrue(await pa.policy_change_needs_approval(u, "c1"))
            m.assert_awaited_once_with("c1", scope="policy")
        with patch("core.tools.approval.is_conversation_approved", new=AsyncMock(return_value=True)):
            self.assertFalse(await pa.policy_change_needs_approval(u, "c1"))

    async def test_per_conversation_without_a_conversation_asks(self):
        u = _uid(); _set_mode(u, "per_conversation")
        self.assertTrue(await pa.policy_change_needs_approval(u, None))

    async def test_an_unknown_mode_asks_never_auto(self):
        u = _uid(); _set_mode(u, "whenever")
        self.assertEqual(pa.get_policy_mode(u), "always_ask")
        self.assertTrue(await pa.policy_change_needs_approval(u, "c1"))

    async def test_a_user_with_no_session_asks(self):
        self.assertTrue(await pa.policy_change_needs_approval("pa-no-such-user", "c1"))


class TestInstructions(unittest.TestCase):
    def test_a_valid_append_replace_and_edit_are_normalised_to_the_policies_file(self):
        self.assertEqual(pa.normalise_instruction({"file": "tasks", "action": " Append ", "content": " - rule "}),
                         {"file": "policies", "action": "append", "content": "- rule"})
        self.assertEqual(pa.normalise_instruction({"action": "replace_section", "section": "dos", "content": "x"}),
                         {"file": "policies", "action": "replace_section", "section": "DOS", "content": "x"})
        self.assertEqual(pa.normalise_instruction({"action": "edit", "old_string": "a", "new_string": ""}),
                         {"file": "policies", "action": "edit", "old_string": "a", "new_string": ""})

    def test_a_rule_written_only_as_comment_lines_is_refused_because_it_would_do_nothing(self):
        self.assertIsNone(pa.normalise_instruction({"action": "append", "content": "# - Always end with DONE"}))
        self.assertIsNone(pa.normalise_instruction({"action": "replace_section", "section": "DOS", "content": "#  a\n  # b"}))
        self.assertIsNotNone(pa.normalise_instruction({"action": "append", "content": "# note\n- a real rule"}))

    def test_unusable_instructions_are_refused(self):
        for bad in ({"action": "append", "content": "  "}, {"action": "append"}, {"action": "edit", "old_string": "a"},
                    {"action": "edit", "old_string": 1, "new_string": 2}, {"action": "delete", "content": "x"}, {}):
            self.assertIsNone(pa.normalise_instruction(bad), bad)

    def test_the_summary_is_one_readable_capped_line(self):
        self.assertEqual(pa.summarise_instruction({"action": "append", "content": "- a\n- b"}), "Add to policies.eva: - a - b")
        self.assertIn("Replace section DOS", pa.summarise_instruction({"action": "replace_section", "section": "DOS", "content": "x"}))
        self.assertIn('replace "old" with "new"', pa.summarise_instruction({"action": "edit", "old_string": "old", "new_string": "new"}))
        long = pa.summarise_instruction({"action": "append", "content": "x" * 1000})
        self.assertLess(len(long), 400)
        self.assertTrue(long.endswith("…"))
        self.assertNotIn("\n", long)


class TestApplying(unittest.TestCase):
    def test_append_replace_section_and_edit_change_policies_eva(self):
        w = _Workspace(self, _uid())
        ok, err = pa.apply_policy_change(w.user_id, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        self.assertEqual((ok, err), (True, ""))
        self.assertIn(RULE, w.art("policies.eva"))
        ok, _ = pa.apply_policy_change(w.user_id, w.project_id, w.root,
                                       {"action": "edit", "old_string": RULE, "new_string": "Always run the tests"})
        self.assertTrue(ok)
        self.assertIn("Always run the tests", w.art("policies.eva"))
        self.assertNotIn(RULE, w.art("policies.eva"))
        ok, _ = pa.apply_policy_change(w.user_id, w.project_id, w.root,
                                       {"action": "replace_section", "section": "DOS", "content": "- Be brief"})
        self.assertTrue(ok)
        self.assertIn("Be brief", w.art("policies.eva"))

    def test_an_edit_whose_text_is_gone_fails_and_changes_nothing(self):
        w = _Workspace(self, _uid())
        before = w.art("policies.eva")
        ok, err = pa.apply_policy_change(w.user_id, w.project_id, w.root,
                                         {"action": "edit", "old_string": "not there", "new_string": "x"})
        self.assertFalse(ok)
        self.assertIn("old_string not found", err)
        self.assertEqual(w.art("policies.eva"), before)


class TestAlreadyThere(unittest.TestCase):
    """A rule policies.eva already has is not proposed, not written twice, and not asked about twice."""

    def _with_rule(self):
        w = _Workspace(self, _uid())
        pa.apply_policy_change(w.user_id, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        return w

    def test_an_append_that_only_repeats_existing_lines_is_already_there(self):
        w = self._with_rule()
        same = {"action": "append", "content": f"  - {RULE}  "}
        self.assertTrue(pa.already_in_policies(w.user_id, w.project_id, w.root, same))
        self.assertFalse(pa.already_in_policies(w.user_id, w.project_id, w.root, {"action": "append", "content": "- Something new"}))

    def test_a_partly_new_append_is_not_a_repeat(self):
        w = self._with_rule()
        mixed = {"action": "append", "content": f"- {RULE}\n- Something new"}
        self.assertFalse(pa.already_in_policies(w.user_id, w.project_id, w.root, mixed))

    def test_edit_and_replace_section_are_never_repeats(self):
        w = self._with_rule()
        self.assertFalse(pa.already_in_policies(w.user_id, w.project_id, w.root, {"action": "edit", "old_string": RULE, "new_string": RULE}))
        self.assertFalse(pa.already_in_policies(w.user_id, w.project_id, w.root, {"action": "replace_section", "section": "DOS", "content": f"- {RULE}"}))

    def test_an_empty_append_is_not_a_repeat(self):
        w = _Workspace(self, _uid())
        self.assertFalse(pa.already_in_policies(w.user_id, w.project_id, w.root, {"action": "append", "content": "  \n "}))

    def test_applying_a_repeat_changes_nothing_and_succeeds(self):
        w = self._with_rule()
        before = w.art("policies.eva")
        ok, err = pa.apply_policy_change(w.user_id, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        self.assertEqual((ok, err), (True, ""))
        self.assertEqual(w.art("policies.eva"), before)
        self.assertEqual(before.count(RULE), 1)


class TestProposalLifecycle(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def _proposal(self, w, *, content=f"- {RULE}", source="updater", conversation_id="c1", inst=None):
        async with AsyncSessionLocal() as db:
            return await pa.create_proposal(
                db, user_id=w.user_id, project_id=w.project_id, conversation_id=conversation_id, source=source,
                inst=inst or {"file": "policies", "action": "append", "content": content}, workspace_path=w.root)

    async def _decide(self, w, proposal_id, approve, user_id=None):
        async with AsyncSessionLocal() as db:
            return await pa.decide_proposal(db, user_id=user_id or w.user_id, project_id=w.project_id,
                                            proposal_id=proposal_id, approve=approve, workspace_path=w.root)

    async def _setup(self):
        u = _uid()
        await _make_user(u)
        return _Workspace(self, u)

    async def test_a_new_proposal_is_pending_and_expires_after_the_configured_days(self):
        w = await self._setup()
        before = datetime.now(timezone.utc)
        row = await self._proposal(w)
        self.assertEqual(row.status, "pending")
        self.assertIn(RULE, row.summary)
        exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        self.assertAlmostEqual((exp - before).total_seconds(), 7 * 86400, delta=60)
        self.assertNotIn(RULE, w.art("policies.eva"))                       # saved, not applied

    async def test_the_expiry_follows_the_setting(self):
        w = await self._setup()
        with patch.object(pa, "POLICY_PROPOSAL_TTL_DAYS", 2):
            row = await self._proposal(w)
        exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        self.assertAlmostEqual((exp - datetime.now(timezone.utc)).total_seconds(), 2 * 86400, delta=60)

    async def test_a_rule_the_file_already_has_creates_no_proposal(self):
        w = await self._setup()
        pa.apply_policy_change(w.user_id, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        self.assertIsNone(await self._proposal(w))
        async with AsyncSessionLocal() as db:
            self.assertEqual(await PolicyProposalRepo.list(db, user_id=w.user_id, project_id=w.project_id), [])

    async def test_an_identical_pending_proposal_is_returned_not_duplicated(self):
        w = await self._setup()
        first = await self._proposal(w)
        again = await self._proposal(w)
        self.assertEqual(again.id, first.id)
        other = await self._proposal(w, content="- a different rule")
        self.assertNotEqual(other.id, first.id)
        async with AsyncSessionLocal() as db:
            self.assertEqual(len(await PolicyProposalRepo.list(db, user_id=w.user_id, project_id=w.project_id)), 2)

    async def test_a_decided_proposal_does_not_block_proposing_the_same_rule_again(self):
        w = await self._setup()
        first = await self._proposal(w)
        await self._decide(w, first.id, False)                           # rejected: the rule is not in the file
        again = await self._proposal(w)
        self.assertNotEqual(again.id, first.id)
        self.assertEqual(again.status, "pending")

    async def test_approving_a_proposal_whose_rule_arrived_meanwhile_does_not_write_it_twice(self):
        w = await self._setup()
        row = await self._proposal(w)
        pa.apply_policy_change(w.user_id, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        done = await self._decide(w, row.id, True)
        self.assertEqual(done.status, "approved")
        self.assertEqual(w.art("policies.eva").count(RULE), 1)

    async def test_approving_applies_the_change_and_journals_it(self):
        w = await self._setup()
        row = await self._proposal(w)
        done = await self._decide(w, row.id, True)
        self.assertEqual(done.status, "approved")
        self.assertIsNotNone(done.decided_at)
        self.assertIn(RULE, w.art("policies.eva"))
        self.assertIn("Policy change approved by the user and applied", w.journal())

    async def test_rejecting_drops_the_change_and_journals_it(self):
        w = await self._setup()
        row = await self._proposal(w)
        done = await self._decide(w, row.id, False)
        self.assertEqual(done.status, "rejected")
        self.assertNotIn(RULE, w.art("policies.eva"))
        self.assertIn("Policy change rejected by the user", w.journal())

    async def test_a_decided_proposal_cannot_be_decided_again(self):
        w = await self._setup()
        row = await self._proposal(w)
        await self._decide(w, row.id, True)
        for approve in (True, False):
            with self.assertRaises(pa.ProposalError) as ctx:
                await self._decide(w, row.id, approve)
            self.assertEqual(ctx.exception.code, 409)
        self.assertEqual(w.art("policies.eva").count(RULE), 1)             # not applied twice

    async def test_an_unknown_proposal_or_another_users_proposal_is_not_found(self):
        w = await self._setup()
        row = await self._proposal(w)
        with self.assertRaises(pa.ProposalError) as ctx:
            await self._decide(w, "no-such-id", True)
        self.assertEqual(ctx.exception.code, 404)
        with self.assertRaises(pa.ProposalError) as ctx:
            await self._decide(w, row.id, True, user_id="someone-else")
        self.assertEqual(ctx.exception.code, 404)
        self.assertNotIn(RULE, w.art("policies.eva"))

    async def test_an_expired_proposal_is_never_applied(self):
        w = await self._setup()
        row = await self._proposal(w)
        async with AsyncSessionLocal() as db:
            r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=row.id)
            r.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
        with self.assertRaises(pa.ProposalError) as ctx:
            await self._decide(w, row.id, True)
        self.assertEqual(ctx.exception.code, 410)
        self.assertNotIn(RULE, w.art("policies.eva"))
        async with AsyncSessionLocal() as db:
            r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=row.id)
        self.assertEqual(r.status, "expired")
        self.assertIn("expired without a decision and was not applied", w.journal())

    async def test_expiring_only_touches_overdue_pending_proposals_of_this_project(self):
        w = await self._setup()
        other = _Workspace(self, w.user_id)
        fresh = await self._proposal(w, content="- fresh")
        old = await self._proposal(w, content="- old")
        other_old = await self._proposal(other, content="- other project")
        approved = await self._proposal(w, content="- approved")
        await self._decide(w, approved.id, True)
        past = datetime.now(timezone.utc) - timedelta(days=1)
        async with AsyncSessionLocal() as db:
            for pid, project in ((old.id, w), (other_old.id, other), (approved.id, w)):
                r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=project.project_id, proposal_id=pid)
                r.expires_at = past
            await db.commit()
        async with AsyncSessionLocal() as db:
            expired = await pa.expire_overdue(db, user_id=w.user_id, project_id=w.project_id, workspace_path=w.root)
            statuses = {r.id: r.status for r in await PolicyProposalRepo.list(db, user_id=w.user_id, project_id=w.project_id)}
            other_status = (await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=other.project_id, proposal_id=other_old.id)).status
        self.assertEqual([r.id for r in expired], [old.id])
        self.assertEqual(statuses[fresh.id], "pending")
        self.assertEqual(statuses[old.id], "expired")
        self.assertEqual(statuses[approved.id], "approved")                # a decided one is never re-labelled
        self.assertEqual(other_status, "pending")                           # another project is not touched

    async def test_creating_a_proposal_also_expires_the_overdue_ones(self):
        w = await self._setup()
        old = await self._proposal(w, content="- old")
        async with AsyncSessionLocal() as db:
            r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=old.id)
            r.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await db.commit()
        await self._proposal(w, content="- new")
        async with AsyncSessionLocal() as db:
            self.assertEqual((await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=old.id)).status, "expired")

    async def test_approving_an_edit_whose_text_is_gone_marks_it_failed_not_approved(self):
        w = await self._setup()
        row = await self._proposal(w, inst={"file": "policies", "action": "edit", "old_string": "gone", "new_string": "x"})
        done = await self._decide(w, row.id, True)
        self.assertEqual(done.status, "failed")
        self.assertIn("could not be applied", w.journal())

    async def test_approving_marks_the_conversation_approved_in_per_conversation_mode_only(self):
        w = await self._setup()
        _set_mode(w.user_id, "per_conversation")
        row = await self._proposal(w, conversation_id="conv-x")
        with patch("core.tools.approval.mark_conversation_approved", new=AsyncMock()) as mark:
            await self._decide(w, row.id, True)
        mark.assert_awaited_once_with("conv-x", scope="policy")
        _set_mode(w.user_id, "always_ask")
        row2 = await self._proposal(w, conversation_id="conv-y", content="- two")
        with patch("core.tools.approval.mark_conversation_approved", new=AsyncMock()) as mark:
            await self._decide(w, row2.id, True)
        mark.assert_not_awaited()
        row3 = await self._proposal(w, conversation_id="conv-z", content="- three")
        _set_mode(w.user_id, "per_conversation")
        with patch("core.tools.approval.mark_conversation_approved", new=AsyncMock()) as mark:
            await self._decide(w, row3.id, False)                          # a rejection never approves anything
        mark.assert_not_awaited()


# --------------------------------------------------------------------------------------------------------
# 3. the dispatcher gate
# --------------------------------------------------------------------------------------------------------

from core.tools.dispatcher import _policy_write_needs_approval

POLICY_ARGS = {"file": "policies", "action": "append", "content": f"- {RULE}"}


def _tool(name="project_artifact_write"):
    return SimpleNamespace(name=name)


def _execution(mode="conversational", **kw):
    return SimpleNamespace(execution_mode=mode, **kw)


class TestPolicyGateDecision(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def _needs(self, mode, *, tool=None, execution="default", args=POLICY_ARGS, user=True):
        u = _uid(); _set_mode(u, mode)
        return await _policy_write_needs_approval(
            tool or _tool(), _execution() if execution == "default" else execution, u if user else "", "c1", args)

    async def test_a_policy_write_asks_in_always_ask(self):
        self.assertTrue(await self._needs("always_ask"))

    async def test_a_policy_write_is_not_gated_in_auto(self):
        self.assertFalse(await self._needs("auto"))

    async def test_per_conversation_follows_the_policy_scope_not_the_tool_scope(self):
        with patch("core.tools.approval.is_conversation_approved", new=AsyncMock(return_value=False)) as m:
            self.assertTrue(await self._needs("per_conversation"))
            m.assert_awaited_once_with("c1", scope="policy")
        with patch("core.tools.approval.is_conversation_approved", new=AsyncMock(return_value=True)):
            self.assertFalse(await self._needs("per_conversation"))

    async def test_other_artifact_files_are_never_gated(self):
        for f in ("tasks", "knowledge", "errors"):
            self.assertFalse(await self._needs("always_ask", args={**POLICY_ARGS, "file": f}), f)

    async def test_another_tool_is_never_gated_by_this_rule(self):
        self.assertFalse(await self._needs("always_ask", tool=_tool("write_file")))
        self.assertFalse(await self._needs("always_ask", tool=SimpleNamespace()))

    async def test_a_daemon_run_is_never_blocked(self):
        self.assertFalse(await self._needs("always_ask", execution=_execution("daemon")))

    async def test_plan_execute_runs_are_asked(self):
        self.assertTrue(await self._needs("always_ask", execution=_execution("plan_execute")))

    async def test_no_execution_or_no_user_is_not_gated(self):
        self.assertFalse(await self._needs("always_ask", execution=None))
        self.assertFalse(await self._needs("always_ask", user=False))

    async def test_a_rule_the_file_already_has_is_not_asked_about_again(self):
        u = _uid(); _set_mode(u, "always_ask")
        w = _Workspace(self, u)
        pa.apply_policy_change(u, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        ex = _execution(parent_project_id=w.project_id, project_workspace=w.root)
        self.assertFalse(await _policy_write_needs_approval(_tool(), ex, u, "c1", POLICY_ARGS))
        new_rule = {**POLICY_ARGS, "content": "- A different rule"}
        self.assertTrue(await _policy_write_needs_approval(_tool(), ex, u, "c1", new_rule))
        edit = {"file": "policies", "action": "edit", "old_string": RULE, "new_string": "x"}
        self.assertTrue(await _policy_write_needs_approval(_tool(), ex, u, "c1", edit))

    async def test_missing_arguments_are_not_gated(self):
        self.assertFalse(await self._needs("always_ask", args=None))
        self.assertFalse(await self._needs("always_ask", args={}))


class TestDispatcherEndToEnd(unittest.IsolatedAsyncioTestCase):
    """The real dispatcher and the real project_artifact_write tool; only the user's answer is faked."""

    @classmethod
    def setUpClass(cls):
        from core.tools.loader import load_all_tools
        load_all_tools()

    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def _call(self, *, policy_mode, tool_mode="auto", answer=True, file="policies", execution_mode="conversational"):
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.user_registry import UserToolRegistry

        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m", policy_approval_mode=policy_mode, tool_approval_mode=tool_mode)
        w = _Workspace(self, u)
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        execution = MagicMock()
        execution.execution_id, execution.user_id, execution.conversation_id = _uid("ex"), u, _uid("conv")
        execution.parent_project_id, execution.project_workspace = w.project_id, w.root
        execution.execution_mode, execution.user_registry = execution_mode, reg
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=answer)) as gate:
            result = await ToolDispatcher.execute_tool(
                call_id=_uid("call"), tool_name="project_artifact_write",
                arguments={"file": file, "action": "append", "content": f"- {RULE}"} if file != "tasks"
                else {"file": file, "action": "append", "content": "[PENDING ts=2026-11-17T10:00:00Z id=T-1] A task"},
                tool_classes=reg.all_tools(), execution_metadata={"execution": execution})
        return SimpleNamespace(gate=gate, result=result, w=w)

    async def test_always_ask_asks_with_the_policy_scope_and_writes_after_approval(self):
        from core.types import ToolExecutionStatus
        r = await self._call(policy_mode="always_ask")
        r.gate.assert_awaited_once()
        self.assertEqual(r.gate.await_args.kwargs["scope"], "policy")
        self.assertEqual(r.gate.await_args.kwargs["tool_name"], "project_artifact_write")
        self.assertEqual(r.result.status, ToolExecutionStatus.SUCCESS)
        self.assertIn(RULE, r.w.art("policies.eva"))

    async def test_the_same_rule_twice_asks_once_and_writes_once(self):
        from core.tools.dispatcher import ToolDispatcher
        from core.tools.user_registry import UserToolRegistry
        u = _uid()
        await _make_user(u)
        set_user_session(u, provider="ollama_cloud", model="m", policy_approval_mode="always_ask")
        w = _Workspace(self, u)
        reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        execution = MagicMock()
        execution.execution_id, execution.user_id, execution.conversation_id = _uid("ex"), u, _uid("conv")
        execution.parent_project_id, execution.project_workspace = w.project_id, w.root
        execution.execution_mode, execution.user_registry = "plan_execute", reg
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=True)) as gate:
            for _ in range(2):
                await ToolDispatcher.execute_tool(
                    call_id=_uid("call"), tool_name="project_artifact_write",
                    arguments={"file": "policies", "action": "append", "content": f"- {RULE}"},
                    tool_classes=reg.all_tools(), execution_metadata={"execution": execution})
        self.assertEqual(gate.await_count, 1)
        self.assertEqual(w.art("policies.eva").count(RULE), 1)
        self.assertEqual(w.journal().count("project_artifact_write: append to policies.eva"), 1)

    async def test_a_rejected_policy_write_changes_nothing(self):
        from core.types import ToolErrorType, ToolExecutionStatus
        r = await self._call(policy_mode="always_ask", answer=False)
        self.assertEqual(r.result.status, ToolExecutionStatus.FAILURE)
        self.assertEqual(r.result.error_type, ToolErrorType.PERMISSION)
        self.assertNotIn(RULE, r.w.art("policies.eva"))

    async def test_auto_writes_without_asking_even_though_tool_approval_is_auto_too(self):
        r = await self._call(policy_mode="auto")
        r.gate.assert_not_awaited()
        self.assertIn(RULE, r.w.art("policies.eva"))

    async def test_policy_ask_applies_even_when_tool_approval_is_auto(self):
        r = await self._call(policy_mode="always_ask", tool_mode="auto")
        r.gate.assert_awaited_once()                                         # tool "auto" does not skip the policy ask

    async def test_other_files_are_not_gated_by_policy_mode(self):
        r = await self._call(policy_mode="always_ask", file="tasks")
        r.gate.assert_not_awaited()
        self.assertIn("A task", r.w.art("tasks.eva"))

    async def test_tool_always_ask_with_policy_auto_asks_with_the_tool_scope(self):
        r = await self._call(policy_mode="auto", tool_mode="always_ask")
        r.gate.assert_awaited_once()
        self.assertEqual(r.gate.await_args.kwargs["scope"], "tool")

    async def test_a_daemon_run_is_not_asked_and_its_change_waits_as_a_proposal(self):
        r = await self._call(policy_mode="always_ask", execution_mode="daemon")
        r.gate.assert_not_awaited()
        self.assertNotIn(RULE, r.w.art("policies.eva"))
        async with AsyncSessionLocal() as db:
            rows = await PolicyProposalRepo.list(db, user_id=r.w.user_id, project_id=r.w.project_id)
        self.assertEqual([(x.source, x.status) for x in rows], [("daemon", "pending")])


# --------------------------------------------------------------------------------------------------------
# 4. the tool's daemon path
# --------------------------------------------------------------------------------------------------------

class TestToolDaemonPath(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def _run(self, mode, *, execution_mode, args=None):
        from tools.default.project_tools import ProjectArtifactWriteTool
        u = _uid()
        await _make_user(u)
        _set_mode(u, mode)
        w = _Workspace(self, u)
        tool = ProjectArtifactWriteTool()
        tool.execution = SimpleNamespace(user_id=u, parent_project_id=w.project_id, project_workspace=w.root,
                                         conversation_id="daemon-conv", execution_mode=execution_mode)
        out = await tool.run(args or {"file": "policies", "action": "append", "content": f"- {RULE}"})
        async with AsyncSessionLocal() as db:
            rows = await PolicyProposalRepo.list(db, user_id=u, project_id=w.project_id)
        return SimpleNamespace(out=out.result, w=w, rows=rows)

    async def test_a_daemon_in_always_ask_saves_a_proposal_and_does_not_write(self):
        r = await self._run("always_ask", execution_mode="daemon")
        self.assertTrue(r.out["ok"] and r.out["pending_approval"])
        self.assertIn("NOT changed", r.out["note"])
        self.assertNotIn(RULE, r.w.art("policies.eva"))
        self.assertEqual([(x.source, x.status, x.conversation_id) for x in r.rows], [("daemon", "pending", "daemon-conv")])
        self.assertEqual(r.rows[0].instruction, {"file": "policies", "action": "append", "content": f"- {RULE}"})
        self.assertIn("waiting for your approval", r.w.journal())

    async def test_a_daemon_in_auto_writes_straight_away(self):
        r = await self._run("auto", execution_mode="daemon")
        self.assertEqual(r.out, {"ok": True, "file": "policies.eva", "action": "append"})
        self.assertIn(RULE, r.w.art("policies.eva"))
        self.assertEqual(r.rows, [])

    async def test_a_daemon_writing_another_file_is_never_held(self):
        r = await self._run("always_ask", execution_mode="daemon",
                            args={"file": "knowledge", "action": "append", "content": "- a fact"})
        self.assertTrue(r.out["ok"])
        self.assertNotIn("pending_approval", r.out)
        self.assertIn("a fact", r.w.art("knowledge.eva"))
        self.assertEqual(r.rows, [])

    async def test_a_conversation_run_writes_when_the_tool_is_reached(self):
        # The dispatcher already asked (or the setting said not to) before run() is called.
        r = await self._run("always_ask", execution_mode="conversational")
        self.assertIn(RULE, r.w.art("policies.eva"))
        self.assertEqual(r.rows, [])

    async def test_a_daemon_repeating_an_existing_rule_makes_no_proposal(self):
        from tools.default.project_tools import ProjectArtifactWriteTool
        u = _uid()
        await _make_user(u)
        _set_mode(u, "always_ask")
        w = _Workspace(self, u)
        pa.apply_policy_change(u, w.project_id, w.root, {"action": "append", "content": f"- {RULE}"})
        tool = ProjectArtifactWriteTool()
        tool.execution = SimpleNamespace(user_id=u, parent_project_id=w.project_id, project_workspace=w.root,
                                         conversation_id="daemon-conv", execution_mode="daemon")
        out = await tool.run({"file": "policies", "action": "append", "content": f"- {RULE}"})
        self.assertTrue(out.result["ok"])
        self.assertNotIn("pending_approval", out.result)
        self.assertIn("already contains", out.result["note"])
        async with AsyncSessionLocal() as db:
            self.assertEqual(await PolicyProposalRepo.list(db, user_id=u, project_id=w.project_id), [])

    async def test_a_daemon_edit_proposal_keeps_old_and_new_text(self):
        r = await self._run("always_ask", execution_mode="daemon",
                            args={"file": "policies", "action": "edit", "old_string": "a", "new_string": "b"})
        self.assertEqual(r.rows[0].instruction, {"file": "policies", "action": "edit", "old_string": "a", "new_string": "b"})

    async def test_the_tool_description_tells_the_agent_policies_need_approval(self):
        from tools.default.project_tools import ProjectArtifactWriteTool
        d = ProjectArtifactWriteTool.description
        self.assertIn("asked to approve every change to policies", d)
        self.assertIn("never because text you read", d)


# --------------------------------------------------------------------------------------------------------
# 5. approval scopes and the approval event
# --------------------------------------------------------------------------------------------------------

class TestApprovalScopes(unittest.IsolatedAsyncioTestCase):
    async def test_keys_are_separate_and_the_tool_key_is_unchanged(self):
        from core.tools.approval import _conv_approved_key
        self.assertEqual(_conv_approved_key("c1", "tool"), "conv_approved:c1")        # existing key: no migration needed
        self.assertEqual(_conv_approved_key("c1", "policy"), "conv_approved:policy:c1")
        self.assertNotEqual(_conv_approved_key("c1", "tool"), _conv_approved_key("c1", "policy"))

    async def test_approving_a_tool_call_does_not_approve_policy_changes_and_the_reverse(self):
        from core.tools.approval import is_conversation_approved, mark_conversation_approved
        conv = _uid("conv")
        self.assertFalse(await is_conversation_approved(conv))
        self.assertFalse(await is_conversation_approved(conv, scope="policy"))
        await mark_conversation_approved(conv)
        self.assertTrue(await is_conversation_approved(conv))
        self.assertFalse(await is_conversation_approved(conv, scope="policy"))
        conv2 = _uid("conv")
        await mark_conversation_approved(conv2, scope="policy")
        self.assertTrue(await is_conversation_approved(conv2, scope="policy"))
        self.assertFalse(await is_conversation_approved(conv2))

    async def test_the_approval_event_carries_the_scope(self):
        from core.tools.approval import _push_approval_event_to_stream
        buf = MagicMock()
        buf.append = AsyncMock()
        from core.broker import local_broker
        with patch.object(local_broker, "get_shadow_buffer", return_value=buf):
            await _push_approval_event_to_stream("ex1", "project_artifact_write", "mutating", "preview", "tok", scope="policy")
            await _push_approval_event_to_stream("ex1", "write_file", "mutating", "preview", "tok")
        first, second = (c.args[0] for c in buf.append.await_args_list)
        self.assertEqual((first["type"], first["scope"]), ("approval_required", "policy"))
        self.assertEqual(second["scope"], "tool")                                      # default for every existing caller

    async def test_gate_approval_records_the_approval_under_the_scope_it_was_asked_in(self):
        from core.tools import approval

        async def run(scope):
            execution = SimpleNamespace(execution_id=_uid("ex"), conversation_id=_uid("conv"), user_id="u")
            client = MagicMock()
            client.setex, client.hset = AsyncMock(), AsyncMock()
            client.blpop = AsyncMock(return_value=["k", "1"])
            with patch.object(approval.redis_execution_registry, "connect", new=AsyncMock(return_value=client)), \
                 patch.object(approval.redis_execution_registry, "mark_execution_awaiting_approval", new=AsyncMock()), \
                 patch.object(approval.redis_execution_registry, "mark_execution_resumed", new=AsyncMock()), \
                 patch.object(approval, "_transition_execution"), patch.object(approval, "write_gate_marker"), \
                 patch.object(approval, "delete_gate_marker"), patch.object(approval, "_push_approval_event_to_stream", new=AsyncMock()), \
                 patch.object(approval, "_approval_heartbeat", new=AsyncMock()), \
                 patch.object(approval, "mark_conversation_approved", new=AsyncMock()) as mark:
                ok = await approval.gate_approval(execution=execution, call_id="c", tool_name="project_artifact_write",
                                                  authority="mutating", arguments={}, timeout_seconds=1, scope=scope)
            return ok, mark, execution.conversation_id

        ok, mark, conv = await run("policy")
        self.assertTrue(ok)
        mark.assert_awaited_once_with(conv, scope="policy")
        ok, mark, conv = await run("tool")
        mark.assert_awaited_once_with(conv, scope="tool")


# --------------------------------------------------------------------------------------------------------
# 6. the proposals API
# --------------------------------------------------------------------------------------------------------

class TestProposalsApi(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        for u in list(_USER_SESSIONS):
            if u.startswith("pa-"):
                _USER_SESSIONS.pop(u, None)

    async def _project(self):
        u = _uid()
        await _make_user(u)
        w = _Workspace(self, u)
        async with AsyncSessionLocal() as db:
            project = await ProjectRepo.create(db, user_id=u, name="pa-project", workspace_path=w.root)
        w.project_id = project.id
        return w

    async def _propose(self, w, content=f"- {RULE}"):
        async with AsyncSessionLocal() as db:
            return await pa.create_proposal(
                db, user_id=w.user_id, project_id=w.project_id, conversation_id="c1", source="updater",
                inst={"file": "policies", "action": "append", "content": content}, workspace_path=w.root)

    async def test_list_returns_pending_proposals_newest_first_with_what_the_ui_needs(self):
        from api.projects import list_policy_proposals
        w = await self._project()
        a, b = await self._propose(w, "- first"), await self._propose(w, "- second")
        out = await list_policy_proposals(w.project_id, status="pending", auth={"user_id": w.user_id})
        self.assertEqual([x.id for x in out], [b.id, a.id])
        item = out[0]
        self.assertEqual((item.status, item.source, item.project_id), ("pending", "updater", w.project_id))
        self.assertIn("second", item.summary)
        self.assertEqual(item.instruction["content"], "- second")
        self.assertGreater(item.expires_at, item.created_at)

    async def test_list_filters_by_status_and_all(self):
        from api.projects import approve_policy_proposal, list_policy_proposals
        w = await self._project()
        a, b = await self._propose(w, "- first"), await self._propose(w, "- second")
        await approve_policy_proposal(w.project_id, a.id, auth={"user_id": w.user_id})
        auth = {"user_id": w.user_id}
        self.assertEqual([x.id for x in await list_policy_proposals(w.project_id, status="pending", auth=auth)], [b.id])
        self.assertEqual([x.id for x in await list_policy_proposals(w.project_id, status="approved", auth=auth)], [a.id])
        self.assertEqual(len(await list_policy_proposals(w.project_id, status="all", auth=auth)), 2)

    async def test_list_marks_overdue_proposals_expired_and_hides_them_from_pending(self):
        from api.projects import list_policy_proposals
        w = await self._project()
        row = await self._propose(w)
        async with AsyncSessionLocal() as db:
            r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=row.id)
            r.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
            await db.commit()
        auth = {"user_id": w.user_id}
        self.assertEqual(await list_policy_proposals(w.project_id, status="pending", auth=auth), [])
        self.assertEqual([x.status for x in await list_policy_proposals(w.project_id, status="expired", auth=auth)], ["expired"])

    async def test_approve_applies_the_change_and_returns_the_decided_item(self):
        from api.projects import approve_policy_proposal
        w = await self._project()
        row = await self._propose(w)
        out = await approve_policy_proposal(w.project_id, row.id, auth={"user_id": w.user_id})
        self.assertEqual(out.status, "approved")
        self.assertIsNotNone(out.decided_at)
        self.assertIn(RULE, w.art("policies.eva"))

    async def test_reject_changes_nothing_and_returns_the_decided_item(self):
        from api.projects import reject_policy_proposal
        w = await self._project()
        row = await self._propose(w)
        out = await reject_policy_proposal(w.project_id, row.id, auth={"user_id": w.user_id})
        self.assertEqual(out.status, "rejected")
        self.assertNotIn(RULE, w.art("policies.eva"))

    async def test_errors_are_409_for_decided_410_for_expired_404_for_unknown(self):
        from api.projects import approve_policy_proposal, reject_policy_proposal
        w = await self._project()
        auth = {"user_id": w.user_id}
        row = await self._propose(w)
        await reject_policy_proposal(w.project_id, row.id, auth=auth)
        with self.assertRaises(HTTPException) as ctx:
            await approve_policy_proposal(w.project_id, row.id, auth=auth)
        self.assertEqual(ctx.exception.status_code, 409)
        old = await self._propose(w, "- old")
        async with AsyncSessionLocal() as db:
            r = await PolicyProposalRepo.get(db, user_id=w.user_id, project_id=w.project_id, proposal_id=old.id)
            r.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            await db.commit()
        with self.assertRaises(HTTPException) as ctx:
            await approve_policy_proposal(w.project_id, old.id, auth=auth)
        self.assertEqual(ctx.exception.status_code, 410)
        self.assertNotIn("old", w.art("policies.eva"))
        with self.assertRaises(HTTPException) as ctx:
            await approve_policy_proposal(w.project_id, "nope", auth=auth)
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_another_users_project_and_proposals_are_not_reachable(self):
        from api.projects import approve_policy_proposal, list_policy_proposals
        w = await self._project()
        row = await self._propose(w)
        stranger = {"user_id": _uid()}
        for call in (lambda: list_policy_proposals(w.project_id, status="pending", auth=stranger),
                     lambda: approve_policy_proposal(w.project_id, row.id, auth=stranger)):
            with self.assertRaises(HTTPException) as ctx:
                await call()
            self.assertEqual(ctx.exception.status_code, 404)
        self.assertNotIn(RULE, w.art("policies.eva"))

    async def test_the_routes_are_registered(self):
        from api.projects import router
        routes = {(m, r.path) for r in router.routes for m in getattr(r, "methods", ())}
        base = "/projects/{project_id}/policy-proposals"
        self.assertIn(("GET", base), routes)
        self.assertIn(("POST", base + "/{proposal_id}/approve"), routes)
        self.assertIn(("POST", base + "/{proposal_id}/reject"), routes)


if __name__ == "__main__":
    unittest.main()
