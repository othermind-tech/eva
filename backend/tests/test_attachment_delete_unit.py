# tests/test_attachment_delete_unit.py
"""
DB-05: what deleting a conversation does with the library files it used.

  * GET  /conversations/{id}/delete-preview and /conversations/all/delete-preview   the files, which only the deleted
                                                                                   conversation(s) use, which are shared
  * DELETE /conversations/{id} and DELETE /conversations   take the user's list of files to delete (or none: the setting)
  * PATCH /session/permissions   attachment_delete_choice  ask | delete | keep ("always do this")
  * GET  /attachments   each library file with the number of conversations that use it

The endpoint functions are called directly on the real test database; only the blob deletion is replaced by a recorder.

Run with:
    pytest tests/test_attachment_delete_unit.py -v
"""

from __future__ import annotations

import pathlib
import re
import unittest
import uuid
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from api import attachments as attachments_api
from api import conversation_management as cm
from api import session as session_api
from api.schemas.requests import DeleteConversationRequest
from config.settings import get_user_session, set_user_session
from core.db.models import Attachment, ConversationAttachment, User
from core.db.repository import AttachmentRepo, ConversationAttachmentRepo, DBRepo
from core.db.session import AsyncSessionLocal
from core.files import attachment_cleanup as cleanup


class _Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("utils.blob_store.delete_file_blob", side_effect=lambda *a, **k: True)
        self.blob_delete = patcher.start()
        self.addCleanup(patcher.stop)

    async def user(self):
        user_id = f"att-{uuid.uuid4().hex[:8]}"
        async with AsyncSessionLocal() as db:
            db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
            await db.commit()
        return user_id

    async def conversation(self, user_id):
        async with AsyncSessionLocal() as db:
            return (await DBRepo.create_conversation(db, user_id=user_id, title="att")).id

    async def library_file(self, user_id, name="a.txt", kind="file", size=100, project_id=None):
        async with AsyncSessionLocal() as db:
            return (await AttachmentRepo.create(db, user_id=user_id, attachment_type=kind, filename=name,
                                                blob_path=f"{uuid.uuid4().hex}_{name}", size_bytes=size, project_id=project_id)).id

    async def link(self, user_id, conversation_id, attachment_id, kind="file"):
        async with AsyncSessionLocal() as db:
            await ConversationAttachmentRepo.create(db, conversation_id=conversation_id, user_id=user_id,
                                                    attachment_type=kind, attachment_id=attachment_id)

    async def exists(self, attachment_id):
        async with AsyncSessionLocal() as db:
            return await AttachmentRepo.get(db, attachment_id) is not None

    async def preview(self, user_id, conversation_id):
        async with AsyncSessionLocal() as db:
            return await cm.delete_conversation_preview(conversation_id, auth={"user_id": user_id}, db=db)

    async def delete(self, user_id, conversation_id, ids="unset"):
        body = None if ids == "unset" else DeleteConversationRequest(delete_attachment_ids=ids)
        async with AsyncSessionLocal() as db:
            return await cm.delete_conversation(conversation_id, body=body, auth={"user_id": user_id}, db=db)

    def choose(self, user_id, value):
        set_user_session(user_id, provider="p", model="m", attachment_delete_choice=value)


class TestThePreview(_Case):
    async def test_it_lists_the_files_and_splits_removable_from_shared(self):
        user_id = await self.user()
        mine, other = await self.conversation(user_id), await self.conversation(user_id)
        only = await self.library_file(user_id, "only.txt", size=100)
        pic = await self.library_file(user_id, "pic.png", kind="image", size=900)
        both = await self.library_file(user_id, "both.txt", size=50)
        for att in (only, pic, both):
            await self.link(user_id, mine, att, "image" if att == pic else "file")
        await self.link(user_id, other, both)                                   # a fork or a second chat uses it too
        out = await self.preview(user_id, mine)
        by_id = {f.attachment_id: f for f in out.files}
        self.assertEqual(set(by_id), {only, pic, both})
        self.assertFalse(by_id[only].shared)
        self.assertTrue(by_id[both].shared)
        self.assertEqual(by_id[both].other_conversations, 1)
        self.assertEqual((out.removable_count, out.removable_bytes, out.shared_count), (2, 1000, 1))
        self.assertEqual((out.conversation_id, out.attachment_delete_choice), (mine, "ask"))

    async def test_conversation_and_execution_references_are_not_files(self):
        user_id = await self.user()
        mine, ref = await self.conversation(user_id), await self.conversation(user_id)
        async with AsyncSessionLocal() as db:
            await ConversationAttachmentRepo.create(db, conversation_id=mine, user_id=user_id,
                                                    attachment_type="conversation_ref", ref_conversation_id=ref)
        self.assertEqual((await self.preview(user_id, mine)).files, [])

    async def test_a_link_to_a_file_that_is_already_gone_is_not_offered(self):
        user_id = await self.user()
        mine = await self.conversation(user_id)
        await self.link(user_id, mine, "no-such-file")
        self.assertEqual((await self.preview(user_id, mine)).files, [])

    async def test_another_users_conversation_is_not_found(self):
        owner, intruder = await self.user(), await self.user()
        conv = await self.conversation(owner)
        with self.assertRaises(HTTPException) as caught:
            await self.preview(intruder, conv)
        self.assertEqual(caught.exception.status_code, 404)

    async def test_it_shows_the_standing_choice(self):
        user_id = await self.user()
        self.choose(user_id, "delete")
        conv = await self.conversation(user_id)
        self.assertEqual((await self.preview(user_id, conv)).attachment_delete_choice, "delete")

    async def test_the_all_preview_lists_every_linked_file_and_none_is_shared(self):
        user_id, other_user = await self.user(), await self.user()
        a, b = await self.conversation(user_id), await self.conversation(user_id)
        f1, f2 = await self.library_file(user_id, "1.txt", size=10), await self.library_file(user_id, "2.txt", size=20)
        unused = await self.library_file(user_id, "unused.txt")
        theirs = await self.library_file(other_user, "theirs.txt")
        await self.link(user_id, a, f1)
        await self.link(user_id, b, f1)
        await self.link(user_id, b, f2)
        async with AsyncSessionLocal() as db:
            out = await cm.delete_all_preview(auth={"user_id": user_id}, db=db)
        ids = {f.attachment_id for f in out.files}
        self.assertEqual(ids, {f1, f2})
        self.assertNotIn(unused, ids)
        self.assertNotIn(theirs, ids)
        self.assertEqual((out.conversation_id, out.removable_count, out.removable_bytes, out.shared_count), (None, 2, 30, 0))


class TestTheRoutes(unittest.TestCase):
    def test_the_all_route_comes_before_the_per_conversation_one(self):
        paths = [getattr(r, "path", "") for r in cm.router.routes]
        self.assertLess(paths.index("/conversations/all/delete-preview"), paths.index("/conversations/{conversation_id}/delete-preview"))

    def test_a_real_request_to_the_all_route_is_not_read_as_a_conversation_id(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api.deps import get_db
        from core.auth.dependencies import get_current_auth
        app = FastAPI()
        app.include_router(cm.router)
        app.dependency_overrides[get_current_auth] = lambda: {"user_id": "nobody-q", "session_id": "s"}
        with TestClient(app) as client:
            all_route = client.get("/conversations/all/delete-preview")
            one_route = client.get("/conversations/some-id/delete-preview")
        self.assertEqual(all_route.status_code, 200)
        self.assertEqual(all_route.json()["conversation_id"], None)
        self.assertEqual(one_route.status_code, 404)


class TestDeletingOneConversation(_Case):
    async def setup_two(self, user_id):
        mine, other = await self.conversation(user_id), await self.conversation(user_id)
        only = await self.library_file(user_id, "only.txt")
        both = await self.library_file(user_id, "both.txt")
        await self.link(user_id, mine, only)
        await self.link(user_id, mine, both)
        await self.link(user_id, other, both)
        return mine, other, only, both

    async def test_with_no_answer_and_the_default_setting_every_file_is_kept(self):
        user_id = await self.user()
        mine, _, only, both = await self.setup_two(user_id)
        out = await self.delete(user_id, mine)
        self.assertEqual((out["deleted_files"], out["kept_files"]), (0, 2))
        self.assertTrue(await self.exists(only) and await self.exists(both))
        self.blob_delete.assert_not_called()

    async def test_the_users_list_deletes_those_files_and_their_blobs(self):
        user_id = await self.user()
        mine, _, only, both = await self.setup_two(user_id)
        out = await self.delete(user_id, mine, [only])
        self.assertEqual((out["deleted_files"], out["kept_files"]), (1, 1))
        self.assertFalse(await self.exists(only))
        self.assertTrue(await self.exists(both))
        self.assertEqual(self.blob_delete.call_count, 1)

    async def test_a_file_another_conversation_uses_is_never_deleted_even_if_asked(self):
        user_id = await self.user()
        mine, other, only, both = await self.setup_two(user_id)
        out = await self.delete(user_id, mine, [only, both])
        self.assertEqual(out["deleted_files"], 1)
        self.assertTrue(await self.exists(both))
        async with AsyncSessionLocal() as db:
            self.assertEqual(len(await ConversationAttachmentRepo.list_for_conversation(db, other)), 1)      # its link is intact

    async def test_an_id_that_is_not_this_conversations_is_ignored(self):
        user_id, other_user = await self.user(), await self.user()
        mine = await self.conversation(user_id)
        stranger = await self.library_file(user_id, "unrelated.txt")                # in the library, linked to nothing here
        theirs = await self.library_file(other_user, "theirs.txt")
        out = await self.delete(user_id, mine, [stranger, theirs, "made-up"])
        self.assertEqual(out["deleted_files"], 0)
        self.assertTrue(await self.exists(stranger) and await self.exists(theirs))

    async def test_an_empty_list_keeps_everything_even_when_the_setting_says_delete(self):
        user_id = await self.user()
        self.choose(user_id, "delete")
        mine, _, only, _ = await self.setup_two(user_id)
        out = await self.delete(user_id, mine, [])
        self.assertEqual(out["deleted_files"], 0)
        self.assertTrue(await self.exists(only))

    async def test_the_delete_setting_removes_the_removable_files_when_there_is_no_answer(self):
        user_id = await self.user()
        self.choose(user_id, "delete")
        mine, _, only, both = await self.setup_two(user_id)
        out = await self.delete(user_id, mine)
        self.assertEqual((out["deleted_files"], out["kept_files"]), (1, 1))
        self.assertFalse(await self.exists(only))
        self.assertTrue(await self.exists(both))

    async def test_the_keep_and_ask_settings_keep_the_files(self):
        for value in ("keep", "ask"):
            user_id = await self.user()
            self.choose(user_id, value)
            mine, _, only, _ = await self.setup_two(user_id)
            self.assertEqual((await self.delete(user_id, mine))["deleted_files"], 0, value)
            self.assertTrue(await self.exists(only), value)

    async def test_the_conversation_itself_is_deleted_either_way(self):
        user_id = await self.user()
        mine, _, only, _ = await self.setup_two(user_id)
        await self.delete(user_id, mine, [only])
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await DBRepo.get_conversation(db, mine))
            self.assertEqual(await ConversationAttachmentRepo.list_for_conversation(db, mine), [])

    async def test_a_failure_to_remove_one_blob_is_reported_not_raised(self):
        user_id = await self.user()
        mine, _, only, _ = await self.setup_two(user_id)
        self.blob_delete.side_effect = OSError("locked")
        out = await self.delete(user_id, mine, [only])
        self.assertEqual((out["deleted_conversation_id"], out["deleted_files"], out["kept_files"]), (mine, 0, 2))
        self.assertTrue(await self.exists(only))                                  # the row stays so it can be tried again

    async def test_the_library_file_check_after_the_delete_keeps_a_file_that_was_linked_in_the_meantime(self):
        user_id = await self.user()
        mine, other = await self.conversation(user_id), await self.conversation(user_id)
        att = await self.library_file(user_id)
        await self.link(user_id, other, att)                                       # linked elsewhere after any preview
        async with AsyncSessionLocal() as db:
            self.assertEqual(await cleanup.delete_library_files(db, user_id, [att]), 0)
        self.assertTrue(await self.exists(att))


class TestTheRules(_Case):
    """The two layers on their own: what may be chosen, and what is still checked when the files are actually deleted."""

    def entry(self, attachment_id, shared):
        return cleanup.LibraryFile(attachment_id=attachment_id, filename="f", attachment_type="file", size_bytes=1,
                                   project_id=None, shared=shared, other_conversations=1 if shared else 0)

    def test_a_shared_file_cannot_be_chosen(self):
        candidates = [self.entry("mine", False), self.entry("shared", True)]
        self.assertEqual(cleanup.files_to_remove("nobody-z", candidates, ["mine", "shared", "unknown"]), ["mine"])

    def test_the_standing_choice_never_includes_a_shared_file(self):
        user_id = "rules-user"
        set_user_session(user_id, provider="p", model="m", attachment_delete_choice="delete")
        candidates = [self.entry("mine", False), self.entry("shared", True)]
        self.assertEqual(cleanup.files_to_remove(user_id, candidates, None), ["mine"])

    async def test_a_file_of_another_user_is_not_deleted_even_if_nothing_links_to_it(self):
        owner, intruder = await self.user(), await self.user()
        att = await self.library_file(owner)
        async with AsyncSessionLocal() as db:
            self.assertEqual(await cleanup.delete_library_files(db, intruder, [att]), 0)
        self.assertTrue(await self.exists(att))
        self.blob_delete.assert_not_called()

    async def test_a_link_that_is_not_a_file_link_does_not_make_a_file_removable_or_listed(self):
        user_id = await self.user()
        conv = await self.conversation(user_id)
        att = await self.library_file(user_id)
        await self.link(user_id, conv, att, kind="conversation_ref")             # a malformed row: a reference that names a file
        async with AsyncSessionLocal() as db:
            self.assertEqual(await cleanup.library_files_of(db, user_id, [conv]), [])


class TestDeletingEverything(_Case):
    async def test_the_users_list_deletes_those_files_only(self):
        user_id, other_user = await self.user(), await self.user()
        a, b = await self.conversation(user_id), await self.conversation(user_id)
        f1, f2 = await self.library_file(user_id, "1.txt"), await self.library_file(user_id, "2.txt")
        unused = await self.library_file(user_id, "unused.txt")
        theirs = await self.library_file(other_user, "theirs.txt")
        await self.link(user_id, a, f1)
        await self.link(user_id, b, f1)
        await self.link(user_id, b, f2)
        async with AsyncSessionLocal() as db:
            out = await cm.delete_all_conversations(body=DeleteConversationRequest(delete_attachment_ids=[f1, unused, theirs]),
                                                    auth={"user_id": user_id}, db=db)
        self.assertEqual((out["deleted_conversations"], out["deleted_files"], out["kept_files"]), (2, 1, 1))
        self.assertFalse(await self.exists(f1))
        self.assertTrue(await self.exists(f2) and await self.exists(unused) and await self.exists(theirs))

    async def test_the_delete_setting_removes_every_file_the_conversations_used_but_not_unused_library_files(self):
        user_id = await self.user()
        self.choose(user_id, "delete")
        a = await self.conversation(user_id)
        used, unused = await self.library_file(user_id, "used.txt"), await self.library_file(user_id, "unused.txt")
        await self.link(user_id, a, used)
        async with AsyncSessionLocal() as db:
            out = await cm.delete_all_conversations(body=None, auth={"user_id": user_id}, db=db)
        self.assertEqual((out["deleted_files"], out["kept_files"]), (1, 0))
        self.assertFalse(await self.exists(used))
        self.assertTrue(await self.exists(unused))

    async def test_with_no_answer_and_the_default_setting_every_file_is_kept(self):
        user_id = await self.user()
        a = await self.conversation(user_id)
        used = await self.library_file(user_id)
        await self.link(user_id, a, used)
        async with AsyncSessionLocal() as db:
            out = await cm.delete_all_conversations(body=None, auth={"user_id": user_id}, db=db)
        self.assertEqual((out["deleted_files"], out["kept_files"]), (0, 1))
        self.assertTrue(await self.exists(used))


class TestTheSetting(_Case):
    async def patch(self, user_id, value):
        if not get_user_session(user_id).get("provider"):
            set_user_session(user_id, provider="p", model="m")
        body = session_api.PermissionsUpdateRequest(attachment_delete_choice=value)
        with patch.object(session_api.DBRepo, "upsert_user_preferences", new=MagicMock(side_effect=_async_none)) as upsert:
            out = await session_api.update_permissions(body, auth={"user_id": user_id})
        return out, upsert

    async def test_it_defaults_to_ask(self):
        user_id = await self.user()
        set_user_session(user_id, provider="p", model="m")
        self.assertEqual(get_user_session(user_id)["attachment_delete_choice"], "ask")

    async def test_each_allowed_value_is_accepted_stored_and_persisted(self):
        for value in ("delete", "keep", "ask"):
            user_id = await self.user()
            out, upsert = await self.patch(user_id, value)
            self.assertEqual(out["attachment_delete_choice"], value)
            self.assertEqual(get_user_session(user_id)["attachment_delete_choice"], value)
            self.assertEqual(upsert.call_args.args[2]["attachment_delete_choice"], value)

    async def test_anything_else_is_a_422_and_changes_nothing(self):
        user_id = await self.user()
        set_user_session(user_id, provider="p", model="m", attachment_delete_choice="keep")
        with self.assertRaises(HTTPException) as caught:
            await self.patch(user_id, "sometimes")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(get_user_session(user_id)["attachment_delete_choice"], "keep")

    async def test_an_unknown_value_in_the_session_is_treated_as_ask(self):
        user_id = await self.user()
        set_user_session(user_id, provider="p", model="m", attachment_delete_choice="garbage")
        self.assertEqual(cleanup.current_choice(user_id), "ask")

    async def test_the_get_returns_it(self):
        user_id = await self.user()
        set_user_session(user_id, provider="p", model="m", attachment_delete_choice="delete")
        out = await session_api.get_permissions(auth={"user_id": user_id})
        self.assertEqual(out["attachment_delete_choice"], "delete")

    async def test_it_survives_a_restart_through_the_stored_preferences(self):
        from core.auth.hydration import build_prefs_dict
        from core.db.models import UserPreference
        prefs = UserPreference(user_id="u", provider="p", model="m", attachment_delete_choice="delete")
        self.assertEqual(build_prefs_dict(prefs)["attachment_delete_choice"], "delete")
        self.assertEqual(UserPreference.__table__.c.attachment_delete_choice.server_default.arg, "ask")

    async def test_migration_0024_adds_the_column_after_0023(self):
        text = pathlib.Path(__file__).resolve().parent.parent.joinpath("alembic", "versions", "0024_attachment_delete_choice.py").read_text(encoding="utf-8")
        self.assertRegex(text, r"revision: str = '0024'")
        self.assertRegex(text, r"down_revision: Union\[str, None\] = '0023'")
        self.assertIn("add_column", text)
        self.assertIn("drop_column", text)


def _async_none(*a, **k):
    async def _inner():
        return None
    return _inner()


class TestTheLibrary(_Case):
    async def test_each_file_shows_how_many_conversations_use_it(self):
        user_id = await self.user()
        a, b = await self.conversation(user_id), await self.conversation(user_id)
        used_twice = await self.library_file(user_id, "2.txt")
        used_once = await self.library_file(user_id, "1.txt")
        unused = await self.library_file(user_id, "0.txt")
        await self.link(user_id, a, used_twice)
        await self.link(user_id, b, used_twice)
        await self.link(user_id, a, used_once)
        out = await attachments_api.list_attachments(project_id=None, current_auth={"user_id": user_id})
        counts = {x.attachment_id: x.linked_conversations for x in out}
        self.assertEqual(counts, {used_twice: 2, used_once: 1, unused: 0})

    async def test_two_links_from_one_conversation_count_once(self):
        user_id = await self.user()
        a = await self.conversation(user_id)
        att = await self.library_file(user_id)
        await self.link(user_id, a, att)
        async with AsyncSessionLocal() as db:
            db.add(ConversationAttachment(conversation_id=a, user_id=user_id, attachment_type="file", attachment_id=att))
            await db.commit()
        out = await attachments_api.list_attachments(project_id=None, current_auth={"user_id": user_id})
        self.assertEqual(out[0].linked_conversations, 1)


if __name__ == "__main__":
    unittest.main()
