"""
P-21: what the cleaner asks the database and the search index (real test database, a fake search index).

  1. the search index is read per document, over several pages, for one user; a delete takes only one document of one project
  2. what the database says exists (chats, memory references, runs, projects, library entries) is read for this user only
"""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import patch

from core.storage import cleaner


class FakeCollection:
    """The part of a Chroma collection the cleaner uses: get(where, include, limit, offset) and delete(ids)."""

    def __init__(self, rows):
        self.rows = rows                       # {id: metadata}
        self.deleted = []

    def _match(self, where):
        conds = where["$and"] if "$and" in where else [where]
        out = []
        for i, m in self.rows.items():
            if all(m.get(k) == v["$eq"] for c in conds for k, v in c.items()):
                out.append((i, m))
        return out

    def get(self, where=None, include=None, limit=None, offset=0):
        got = self._match(where)[offset:offset + (limit or 10 ** 9)]
        return {"ids": [i for i, _ in got], "metadatas": [m for _, m in got]}

    def delete(self, ids=None, where=None):
        for i in ids or []:
            self.rows.pop(i, None)
            self.deleted.append(i)


class FakeClient:
    def __init__(self, coll):
        self.coll = coll

    def get_or_create_collection(self, **kw):
        return self.coll


def make_collection():
    rows = {}
    for n in range(1200):                                           # more than one page
        rows[f"a{n}"] = {"tenant_id": "u1", "source_filename": "big.pdf", "text": "hello"}
    rows["b1"] = {"tenant_id": "u1", "source_filename": "p.pdf", "project_id": "P1", "text": "abc"}
    rows["b2"] = {"tenant_id": "u1", "source_filename": "p.pdf", "text": "global one of the same name"}
    rows["c1"] = {"tenant_id": "u2", "source_filename": "big.pdf", "text": "other user"}
    return FakeCollection(rows)


class TestSearchIndex(unittest.TestCase):

    def test_groups_are_read_per_document_over_several_pages_for_one_user(self):
        c = make_collection()
        with patch("core.rag.client.get_chroma_client", return_value=FakeClient(c)):
            groups = {(g.project_id, g.filename): (g.chunks, g.bytes) for g in cleaner.load_vector_groups("u1")}
        self.assertEqual(groups[(None, "big.pdf")], (1200, 1200 * 5))
        self.assertEqual(groups[("P1", "p.pdf")], (1, 3))
        self.assertEqual(groups[(None, "p.pdf")], (1, len("global one of the same name")))
        self.assertEqual(len(groups), 3)                                 # u2's are not in it

    def test_a_delete_takes_only_that_document_in_that_project_of_that_user(self):
        c = make_collection()
        with patch("core.rag.client.get_chroma_client", return_value=FakeClient(c)):
            n = cleaner.delete_vector_group("u1", "P1", "p.pdf")
        self.assertEqual((n, c.deleted), (1, ["b1"]))
        self.assertIn("b2", c.rows)                                       # the global one of the same name stays
        self.assertIn("c1", c.rows)

    def test_a_global_delete_does_not_take_the_projects_entries(self):
        c = make_collection()
        with patch("core.rag.client.get_chroma_client", return_value=FakeClient(c)):
            n = cleaner.delete_vector_group("u1", None, "p.pdf")
        self.assertEqual((n, c.deleted), (1, ["b2"]))
        self.assertIn("b1", c.rows)

    def test_a_big_document_is_deleted_in_batches_across_pages(self):
        c = make_collection()
        with patch("core.rag.client.get_chroma_client", return_value=FakeClient(c)):
            n = cleaner.delete_vector_group("u1", None, "big.pdf")
        self.assertEqual(n, 1200)
        self.assertIn("c1", c.rows)
        self.assertEqual(len(c.deleted), 1200)

    def test_an_index_that_cannot_be_read_is_no_failure(self):
        with patch("core.rag.client.get_chroma_client", side_effect=RuntimeError("no index")):
            self.assertEqual(cleaner.load_vector_groups("u1"), [])


class TestLoadKnownFromTheDatabase(unittest.IsolatedAsyncioTestCase):

    async def test_chats_memory_runs_projects_and_entries_are_read_for_this_user_only(self):
        from datetime import datetime, timedelta, timezone
        from core.db.models import (AgentMemoryEntry, Attachment, Conversation, DaemonConfig, ExecutionMetrics, Project, User,
                                    UserMemoryFact)
        from core.db.session import AsyncSessionLocal
        u, other = str(uuid.uuid4()), str(uuid.uuid4())
        pid_chat, pid_att, pid_real, pid_daemon = (str(uuid.uuid4()) for _ in range(4))
        old = datetime.now(timezone.utc) - timedelta(days=40)
        c1, c2, c3 = (str(uuid.uuid4()) for _ in range(3))

        async def remove_my_rows():
            # the test database is shared: old run rows left behind would be counted by tests that fold the whole table
            from sqlalchemy import delete as sa_delete
            async with AsyncSessionLocal() as cleanup_db:
                for model in (ExecutionMetrics, UserMemoryFact, AgentMemoryEntry, Attachment, DaemonConfig, Project, Conversation):
                    await cleanup_db.execute(sa_delete(model).where(model.user_id.in_([u, other])))
                await cleanup_db.execute(sa_delete(User).where(User.id.in_([u, other])))
                await cleanup_db.commit()
        self.addAsyncCleanup(remove_my_rows)
        async with AsyncSessionLocal() as db:
            for x in (u, other):
                db.add(User(id=x, email=f"{x}@t.local", username=x, password_hash="x"))
            await db.commit()
            db.add_all([
                Conversation(id=c1, user_id=u, title="one", project_id=pid_chat, created_at=old, updated_at=old),
                Conversation(id=c2, user_id=u, title="two", created_at=old, updated_at=old),
                Conversation(id=c3, user_id=other, title="theirs", created_at=old, updated_at=old),
                Project(id=pid_real, user_id=u, name="P", workspace_path="x"),
                DaemonConfig(user_id=u, name="d", description="d", trigger_message="t", system_prompt="s", tools=[], max_steps=3,
                             project_id=pid_daemon),
                Attachment(id=str(uuid.uuid4()), user_id=u, attachment_type="file", filename="f", blob_path="f", project_id=pid_att,
                           created_at=old),
                UserMemoryFact(user_id=u, fact="x", source_conversation_id=c1),
                AgentMemoryEntry(agent_scope_key="s", user_id=u, entry_type="note", content="y", source_conversation_id=c2),
                UserMemoryFact(user_id=other, fact="z", source_conversation_id=c3),
                ExecutionMetrics(execution_id=f"e-{uuid.uuid4().hex[:8]}", conversation_id=c1, user_id=u, status="failed", created_at=old),
                ExecutionMetrics(execution_id=f"e-{uuid.uuid4().hex[:8]}", conversation_id=c1, user_id=u, status="Cancelled", created_at=old),
            ])
            await db.commit()
        known = await cleaner.load_known(u, None, [cleaner.EMPTY_CONVERSATIONS, cleaner.PROJECT_LEFTOVERS])
        self.assertEqual({c.id for c in known.conversations}, {c1, c2})
        self.assertEqual(known.memory_refs, {c1, c2})                          # both kinds of memory, this user's only
        self.assertEqual(sorted(known.run_statuses[c1]), ["cancelled", "failed"])    # lower-cased
        self.assertGreater(known.newest_run[c1], 0)
        self.assertEqual(known.project_ids, {pid_real})
        self.assertEqual(known.used_project_ids, {pid_chat, pid_att, pid_daemon})    # named by a chat, a library entry or a daemon
        self.assertEqual(known.busy_ids, set())
        self.assertGreater(next(c for c in known.conversations if c.id == c1).created, 0)

    async def test_only_what_the_kinds_need_is_loaded(self):
        known = await cleaner.load_known(str(uuid.uuid4()), None, [cleaner.TEMP_LEFTOVERS])
        self.assertEqual((known.conversations, known.vector_groups, known.db_reclaim_bytes), ([], [], None))

    async def test_a_busy_chat_is_marked_busy(self):
        from core.db.models import Conversation, User
        from core.db.session import AsyncSessionLocal
        u, cid = str(uuid.uuid4()), str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(User(id=u, email=f"{u}@t.local", username=u, password_hash="x"))
            await db.commit()
            db.add(Conversation(id=cid, user_id=u, title="x"))
            await db.commit()
        with patch.object(cleaner, "is_busy", side_effect=lambda c: c == cid):
            known = await cleaner.load_known(u, None, [cleaner.EMPTY_CONVERSATIONS])
        self.assertEqual(known.busy_ids, {cid})

    async def test_the_search_index_is_only_read_when_asked_for(self):
        with patch.object(cleaner, "load_vector_groups", return_value=[cleaner.VecGroup(None, "x.pdf", 1, 1)]) as m:
            await cleaner.load_known(str(uuid.uuid4()), None, [cleaner.TEMP_LEFTOVERS])
            m.assert_not_called()
            known = await cleaner.load_known(str(uuid.uuid4()), None, [cleaner.INDEX_LEFTOVERS])
        self.assertEqual([g.filename for g in known.vector_groups], ["x.pdf"])


if __name__ == "__main__":
    unittest.main()
