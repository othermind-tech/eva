# tests/test_memory_expiry_unit.py
"""
DB-04: a memory row has an optional expires_at. The daily cleanup deletes rows past it (built with A-04 Phase B); this file also
pins the read side: until that pass has run, an expired row must not be recalled, searched, counted or hold a slot.

A row with expires_at NULL is permanent and is never touched, whatever its age.

Run with:
    pytest tests/test_memory_expiry_unit.py -v
"""

from __future__ import annotations

import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from core.db.models import AgentMemoryEntry, User, UserMemoryFact
from core.db.repository import MemoryRepo
from core.db.session import AsyncSessionLocal

BACKEND = Path(__file__).resolve().parent.parent
NOW = datetime.now(timezone.utc)
PAST, FUTURE = NOW - timedelta(days=1), NOW + timedelta(days=1)


async def make_user():
    user_id = f"mx-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
        await db.commit()
    return user_id


async def add_fact(user_id, text, expires_at=None, slot_key=None, category="misc"):
    async with AsyncSessionLocal() as db:
        row = await MemoryRepo.add_user_fact(db, user_id, text, category=category, slot_key=slot_key)
        row.expires_at = expires_at
        await db.commit()
        return row.id


async def add_entry(user_id, scope, text, expires_at=None, entry_type="note"):
    async with AsyncSessionLocal() as db:
        row = await MemoryRepo.add_agent_entry(db, user_id, scope, entry_type, text, expires_at=expires_at)
        return row.id


class TestThePurge(unittest.IsolatedAsyncioTestCase):
    async def test_only_rows_past_their_expiry_are_deleted(self):
        user_id = await make_user()
        gone_f = await add_fact(user_id, "expired fact", PAST)
        keep_f = await add_fact(user_id, "future fact", FUTURE)
        perm_f = await add_fact(user_id, "permanent fact", None)
        gone_e = await add_entry(user_id, "s", "expired entry", PAST)
        keep_e = await add_entry(user_id, "s", "future entry", FUTURE)
        perm_e = await add_entry(user_id, "s", "permanent entry", None)
        async with AsyncSessionLocal() as db:
            out = await MemoryRepo.purge_expired(db)
            facts = {r for (r,) in (await db.execute(select(UserMemoryFact.id).where(UserMemoryFact.user_id == user_id))).all()}
            entries = {r for (r,) in (await db.execute(select(AgentMemoryEntry.id).where(AgentMemoryEntry.user_id == user_id))).all()}
        self.assertGreaterEqual(out["user_facts_purged"], 1)
        self.assertGreaterEqual(out["agent_entries_purged"], 1)
        self.assertEqual(facts, {keep_f, perm_f})
        self.assertEqual(entries, {keep_e, perm_e})
        self.assertNotIn(gone_f, facts)
        self.assertNotIn(gone_e, entries)

    async def test_an_old_permanent_row_is_never_touched(self):
        user_id = await make_user()
        old = await add_fact(user_id, "very old permanent fact", None)
        async with AsyncSessionLocal() as db:
            row = await db.get(UserMemoryFact, old)
            row.created_at = NOW - timedelta(days=3650)
            await db.commit()
            await MemoryRepo.purge_expired(db)
            self.assertIsNotNone(await db.get(UserMemoryFact, old))

    async def test_a_second_purge_deletes_nothing_more(self):
        user_id = await make_user()
        await add_fact(user_id, "expired", PAST)
        async with AsyncSessionLocal() as db:
            await MemoryRepo.purge_expired(db)
            out = await MemoryRepo.purge_expired(db)
        self.assertEqual(out, {"user_facts_purged": 0, "agent_entries_purged": 0})

    async def test_the_daily_pass_runs_it(self):
        from core.tasks import cleanup
        user_id = await make_user()
        gone = await add_fact(user_id, "expired by the pass", PAST)
        out = await cleanup._purge_expired_memory()
        self.assertGreaterEqual(out["user_facts_purged"], 1)
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await db.get(UserMemoryFact, gone))
        self.assertIn('_run_pass_with_retry("Memory expiry", _purge_expired_memory)',
                      (BACKEND / "core" / "tasks" / "cleanup.py").read_text(encoding="utf-8"))

    async def test_the_error_entries_the_agent_writes_get_the_ttl(self):
        """The one writer that sets an expiry today: agent entries of type "error"."""
        from config.settings import AGENT_MEMORY_ERROR_ENTRY_TTL_DAYS
        self.assertGreater(AGENT_MEMORY_ERROR_ENTRY_TTL_DAYS, 0)
        text = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in (BACKEND / "core").rglob("*.py"))
        self.assertIn("AGENT_MEMORY_ERROR_ENTRY_TTL_DAYS", text)


class TestTheReadFilter(unittest.IsolatedAsyncioTestCase):
    """Rows that are past their time but not yet purged."""

    async def test_search_and_list_of_facts_skip_expired_rows(self):
        user_id = await make_user()
        await add_fact(user_id, "alpha expired", PAST, category="c")
        live = await add_fact(user_id, "alpha live", FUTURE, category="c")
        perm = await add_fact(user_id, "alpha permanent", None, category="c")
        async with AsyncSessionLocal() as db:
            found = {r.id for r in await MemoryRepo.search_user_facts(db, user_id, "alpha")}
            blank = {r.id for r in await MemoryRepo.search_user_facts(db, user_id, "")}
            listed = {r.id for r in await MemoryRepo.get_user_facts(db, user_id)}
            by_cat = {r.id for r in await MemoryRepo.get_user_facts(db, user_id, category="c")}
        for got in (found, blank, listed, by_cat):
            self.assertEqual(got, {live, perm})

    async def test_search_and_list_of_entries_skip_expired_rows(self):
        user_id = await make_user()
        await add_entry(user_id, "scope-a", "beta expired", PAST)
        live = await add_entry(user_id, "scope-a", "beta live", FUTURE)
        perm = await add_entry(user_id, "scope-a", "beta permanent", None)
        async with AsyncSessionLocal() as db:
            found = {r.id for r in await MemoryRepo.search_agent_entries(db, user_id, "beta")}
            listed = {r.id for r in await MemoryRepo.get_agent_entries(db, user_id, "scope-a")}
        self.assertEqual(found, {live, perm})
        self.assertEqual(listed, {live, perm})

    async def test_an_expired_fact_does_not_hold_its_slot(self):
        user_id = await make_user()
        await add_fact(user_id, "occupation: old job", PAST, slot_key="user.occupation")
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await MemoryRepo.get_user_fact_by_slot(db, user_id, "user.occupation"))
        fresh = await add_fact(user_id, "occupation: new job", FUTURE, slot_key="user.occupation")
        async with AsyncSessionLocal() as db:
            slot = await MemoryRepo.get_user_fact_by_slot(db, user_id, "user.occupation")
        self.assertEqual(slot.id, fresh)

    async def test_a_scope_with_only_expired_entries_is_not_listed(self):
        user_id = await make_user()
        await add_entry(user_id, "dead-scope", "x", PAST)
        await add_entry(user_id, "live-scope", "y", None)
        await add_entry(user_id, "live-scope", "z", PAST)
        async with AsyncSessionLocal() as db:
            scopes = {s["scope_key"]: s["entry_count"] for s in await MemoryRepo.list_agent_scopes(db, user_id)}
        self.assertEqual(scopes, {"live-scope": 1})

    async def test_the_counts_leave_out_expired_rows(self):
        user_id = await make_user()
        await add_fact(user_id, "f1", PAST)
        await add_fact(user_id, "f2", None)
        await add_entry(user_id, "gone", "e1", PAST)
        await add_entry(user_id, "here", "e2", FUTURE)
        async with AsyncSessionLocal() as db:
            summary = await MemoryRepo.get_memory_summary(db, user_id)
        self.assertEqual(summary["user_facts_count"], 1)
        self.assertEqual(summary["agent_entries_count"], 1)
        self.assertEqual(summary["agent_active_scopes"], ["here"])

    async def test_fetching_one_row_by_its_id_is_not_filtered(self):
        """A known id is still readable (for delete or inspect) until the purge removes it."""
        user_id = await make_user()
        fact = await add_fact(user_id, "expired but addressed by id", PAST)
        entry = await add_entry(user_id, "s", "expired but addressed by id", PAST)
        async with AsyncSessionLocal() as db:
            self.assertIsNotNone(await MemoryRepo.get_user_fact(db, fact, user_id))
            self.assertIsNotNone(await MemoryRepo.get_agent_entry(db, entry, user_id))

    async def test_one_user_expiry_never_hides_another_users_rows(self):
        a, b = await make_user(), await make_user()
        await add_fact(a, "shared words", PAST)
        mine = await add_fact(b, "shared words", None)
        async with AsyncSessionLocal() as db:
            got = {r.id for r in await MemoryRepo.search_user_facts(db, b, "shared")}
        self.assertEqual(got, {mine})


if __name__ == "__main__":
    unittest.main()
