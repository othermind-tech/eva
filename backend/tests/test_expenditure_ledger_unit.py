# tests/test_expenditure_ledger_unit.py
"""
DB-03: the permanent expenditure ledger.

execution_metrics holds the detail of each run and is cleaned up; expenditure_daily keeps what was spent, per day, for ever. A
finished run is folded into the ledger (its numbers added, its detail deleted, in one transaction) after
EVA_METRICS_RETENTION_DAYS, at once when its conversation or daemon is deleted, and when a daemon has more than its newest 50.

The safety net is one property: every total the product shows (the usage summary, the cost dashboard, the project metrics)
is the same before and after a fold. The tests build a spread of runs, record the totals, fold, and compare.

Run with:
    pytest tests/test_expenditure_ledger_unit.py -v
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from core.db import expenditure as exp
from core.db.expenditure import ExpenditureRepo
from core.db.models import ExecutionMetrics, ExpenditureDaily, User
from core.db.repository import DBRepo, ExecutionMetricsRepo
from core.db.session import AsyncSessionLocal

BACKEND = Path(__file__).resolve().parent.parent
NOW = datetime.now(timezone.utc)


def days_ago(n, hour=12):
    return (NOW - timedelta(days=n)).replace(hour=hour, minute=0, second=0, microsecond=0)


async def make_user():
    user_id = f"ex-{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", username=user_id, password_hash="x"))
        await db.commit()
    return user_id


async def make_conversation(user_id, project_id=None):
    async with AsyncSessionLocal() as db:
        return (await DBRepo.create_conversation(db, user_id=user_id, title="ex", project_id=project_id)).id


async def add_run(user_id, conversation_id, *, age=0, status="completed", provider="p1", model="m1", cost=0.01, prompt=100,
                  completion=50, reasoning=10, cached=20, steps=2, duration=1000, project_id=None, trigger=None, daemon=None):
    execution_id = f"e-{uuid.uuid4().hex[:10]}"
    created = days_ago(age)
    async with AsyncSessionLocal() as db:
        db.add(ExecutionMetrics(
            execution_id=execution_id, conversation_id=conversation_id, user_id=user_id, status=status, provider_used=provider,
            model_used=model, computed_cost_usd=cost, prompt_tokens=prompt, completion_tokens=completion, reasoning_tokens=reasoning,
            cached_tokens=cached, total_steps=steps, duration_ms=duration, project_id=project_id, triggered_by=trigger,
            daemon_name=daemon, created_at=created, completed_at=created + timedelta(seconds=5)))
        await db.commit()
    return execution_id


async def live_count(user_id):
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(func.count()).select_from(ExecutionMetrics).where(ExecutionMetrics.user_id == user_id))).scalar()


async def totals(user_id, project_id=None):
    """Everything the product shows, in one comparable structure."""
    async with AsyncSessionLocal() as db:
        out = {"user": await ExecutionMetricsRepo.aggregate_for_user(db, user_id),
               "dashboard": await ExecutionMetricsRepo.get_token_usage_summary(db, user_id)}
        if project_id:
            out["project"] = await ExecutionMetricsRepo.aggregate_for_project(db, project_id)
    return out


def same(a, b, path=""):
    """Equal, floats to within rounding, datetimes compared as UTC."""
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(a - b) < 1e-9
    if isinstance(a, datetime) and isinstance(b, datetime):
        fix = lambda m: m if m.tzinfo else m.replace(tzinfo=timezone.utc)
        return fix(a) == fix(b)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k], f"{path}.{k}") for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y, path) for x, y in zip(a, b))
    return a == b


def diffs(a, b, path=""):
    """The paths at which two structures differ (floats within rounding, datetimes as UTC), empty when they are the same."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f"{path}: keys {sorted(set(a) ^ set(b))}"] if a.keys() != b.keys() else []
        for k in a.keys() & b.keys():
            out += diffs(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if a and isinstance(a[0], dict) and "provider" in a[0] and isinstance(b[0], dict):
            order = lambda rows: sorted(rows, key=lambda r: (-(r.get("execution_count") or r.get("executions") or 0), r["provider"], r.get("model") or ""))
            a, b = order(a), order(b)                  # providers with the same run count have no defined order
        if len(a) != len(b):
            return [f"{path}: length {len(a)} != {len(b)}"]
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in diffs(x, y, f"{path}[{i}]")]
    return [] if same(a, b) else [f"{path}: {a!r} != {b!r}"]


class _Case(unittest.IsolatedAsyncioTestCase):
    def assertSame(self, before, after):
        self.assertEqual(diffs(before, after), [])

    async def spread(self):
        """A user with runs over many days, providers, models, statuses, triggers and a project, some without a cost."""
        user_id = await make_user()
        project = f"p-{uuid.uuid4().hex[:6]}"
        c1, c2 = await make_conversation(user_id), await make_conversation(user_id, project)
        for age, kw in [(200, {}), (200, {"model": "m2", "cost": 0.05}), (150, {"provider": "p2", "cost": None}),
                        (120, {"status": "failed", "cost": 0.0}), (100, {"project_id": project, "conv": c2}),
                        (95, {"project_id": project, "conv": c2, "status": "cancelled"}),
                        (91, {"trigger": "daemon", "daemon": "d1", "provider": "p3", "model": "m9"}),
                        (60, {}), (30, {"project_id": project, "conv": c2}), (3, {"cost": None}), (0, {})]:
            conv = kw.pop("conv", c1)
            await add_run(user_id, conv, age=age, **kw)
        return user_id, project, c1, c2


class TestTheFold(_Case):
    async def test_every_total_is_the_same_after_folding_old_runs(self):
        user_id, project, *_ = await self.spread()
        before = await totals(user_id, project)
        cutoff = NOW - timedelta(days=90)
        async with AsyncSessionLocal() as db:
            folded = await ExpenditureRepo.fold_older_than(db, cutoff)
        self.assertEqual(folded, 7)
        self.assertEqual(await live_count(user_id), 4)
        self.assertSame(before, await totals(user_id, project))

    async def test_folding_everything_keeps_the_totals_too(self):
        user_id, project, *_ = await self.spread()
        before = await totals(user_id, project)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW + timedelta(days=1))
        self.assertEqual(await live_count(user_id), 0)
        self.assertSame(before, await totals(user_id, project))

    async def test_a_second_pass_changes_nothing(self):
        user_id, project, *_ = await self.spread()
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW - timedelta(days=90))
        first = await totals(user_id, project)
        async with AsyncSessionLocal() as db:
            self.assertEqual(await ExpenditureRepo.fold_older_than(db, NOW - timedelta(days=90)), 0)
        self.assertSame(first, await totals(user_id, project))

    async def test_a_range_inside_the_live_part_is_exact(self):
        user_id, project, *_ = await self.spread()
        start, end = NOW - timedelta(days=45), NOW
        async with AsyncSessionLocal() as db:
            before = await ExecutionMetricsRepo.aggregate_for_user(db, user_id, start=start, end=end)
            await ExpenditureRepo.fold_older_than(db, NOW - timedelta(days=90))
            after = await ExecutionMetricsRepo.aggregate_for_user(db, user_id, start=start, end=end)
        self.assertSame(before, after)

    async def test_a_range_over_the_ledger_counts_whole_days(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, cost=0.10)
        await add_run(user_id, conv, age=101, cost=0.20)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
            only_day_100 = await ExecutionMetricsRepo.aggregate_for_user(
                db, user_id, start=days_ago(100, hour=23), end=days_ago(100, hour=1))   # inside that day, either way
        self.assertAlmostEqual(only_day_100["total_cost_usd"], 0.10)
        self.assertEqual(only_day_100["execution_count"], 1)

    async def test_the_dashboard_filters_by_provider_over_folded_runs(self):
        user_id, *_ = await self.spread()
        async with AsyncSessionLocal() as db:
            before = await ExecutionMetricsRepo.get_token_usage_summary(db, user_id, provider="p2")
            await ExpenditureRepo.fold_older_than(db, NOW + timedelta(days=1))
            after = await ExecutionMetricsRepo.get_token_usage_summary(db, user_id, provider="p2")
        self.assertSame(before, after)
        self.assertEqual([r["provider_used"] for r in after], ["p2"])

    async def test_a_run_that_is_not_finished_is_left_alone(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        done = await add_run(user_id, conv, age=200)
        running = await add_run(user_id, conv, age=200, status="running")
        waiting = await add_run(user_id, conv, age=200, status="awaiting_approval")
        async with AsyncSessionLocal() as db:
            self.assertEqual(await ExpenditureRepo.fold_older_than(db, NOW - timedelta(days=90)), 1)
            left = {r[0] for r in (await db.execute(select(ExecutionMetrics.execution_id).where(ExecutionMetrics.user_id == user_id))).all()}
        self.assertEqual(left, {running, waiting})
        self.assertNotIn(done, left)

    async def test_folding_adds_to_an_existing_ledger_row(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, cost=0.10, prompt=10)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
        await add_run(user_id, conv, age=100, cost=0.30, prompt=5)                 # the same day, key and status, later
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
            rows = (await db.execute(select(ExpenditureDaily).where(ExpenditureDaily.user_id == user_id))).scalars().all()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].runs, rows[0].prompt_tokens, rows[0].cost_known_count), (2, 15, 2))
        self.assertAlmostEqual(rows[0].cost_usd, 0.40)

    async def test_a_cost_that_was_never_known_stays_unknown(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, cost=None)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
            agg = await ExecutionMetricsRepo.aggregate_for_user(db, user_id)
        self.assertIsNone(agg["total_cost_usd"])
        self.assertTrue(agg["cost_is_partial"])
        self.assertEqual(agg["execution_count"], 1)

    async def test_a_missing_provider_or_model_is_unknown_in_the_ledger_and_none_in_the_dashboard(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, provider=None, model=None)
        async with AsyncSessionLocal() as db:
            before = await ExecutionMetricsRepo.get_token_usage_summary(db, user_id)
            await ExpenditureRepo.fold_older_than(db, NOW)
            after = await ExecutionMetricsRepo.get_token_usage_summary(db, user_id)
            row = (await db.execute(select(ExpenditureDaily).where(ExpenditureDaily.user_id == user_id))).scalar_one()
        self.assertEqual((row.source, row.item), ("unknown", "unknown"))
        self.assertSame(before, after)

    async def test_the_days_are_utc_days(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        late = (NOW - timedelta(days=100)).replace(hour=23, minute=59, second=0, microsecond=0)
        async with AsyncSessionLocal() as db:
            db.add(ExecutionMetrics(execution_id="e-late-" + uuid.uuid4().hex[:6], conversation_id=conv, user_id=user_id,
                                    status="completed", created_at=late))
            await db.commit()
            await ExpenditureRepo.fold_older_than(db, NOW)
            day = (await db.execute(select(ExpenditureDaily.day).where(ExpenditureDaily.user_id == user_id))).scalar_one()
        self.assertEqual(day, late.date())
        self.assertEqual(exp.day_of(datetime(2026, 1, 1, 23, 30)), date(2026, 1, 1))
        self.assertEqual(exp.day_of(datetime(2026, 1, 1, 23, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))), date(2026, 1, 1))
        self.assertEqual(exp.day_of(datetime(2026, 1, 2, 3, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))), date(2026, 1, 1))

    async def test_a_failed_transaction_loses_nothing_and_counts_nothing(self):
        user_id, project, *_ = await self.spread()
        before = await totals(user_id, project)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold(db, ExecutionMetrics.created_at < NOW - timedelta(days=90))
            await db.rollback()                                                   # the caller's transaction fails
        self.assertEqual(await live_count(user_id), 11)
        async with AsyncSessionLocal() as db:
            self.assertEqual((await db.execute(select(func.count()).select_from(ExpenditureDaily).where(ExpenditureDaily.user_id == user_id))).scalar(), 0)
        self.assertSame(before, await totals(user_id, project))

    async def test_a_big_backlog_is_folded_in_batches(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        for i in range(7):
            await add_run(user_id, conv, age=100 + i)
        before = await totals(user_id)
        async with AsyncSessionLocal() as db:
            self.assertEqual(await ExpenditureRepo.fold_older_than(db, NOW, batch=3), 7)
        self.assertEqual(await live_count(user_id), 0)
        self.assertSame(before, await totals(user_id))


class TestDeletes(_Case):
    async def test_deleting_a_conversation_folds_its_runs_and_keeps_the_totals(self):
        user_id, project, c1, c2 = await self.spread()
        before = await totals(user_id, project)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, c2)
        self.assertEqual(await live_count(user_id), 8)               # c2 had three runs
        self.assertSame(before, await totals(user_id, project))
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(func.count()).select_from(ExecutionMetrics).where(ExecutionMetrics.conversation_id == c2))).scalar()
        self.assertEqual(rows, 0)

    async def test_the_runs_keep_their_own_days_not_the_day_of_the_delete(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=10)
        await add_run(user_id, conv, age=20)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, conv)
            days = sorted(d for (d,) in (await db.execute(select(ExpenditureDaily.day).where(ExpenditureDaily.user_id == user_id))).all())
        self.assertEqual(days, [days_ago(20).date(), days_ago(10).date()])

    async def test_another_conversation_keeps_its_detail(self):
        user_id, project, c1, c2 = await self.spread()
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, c2)
            left = (await db.execute(select(func.count()).select_from(ExecutionMetrics).where(ExecutionMetrics.conversation_id == c1))).scalar()
        self.assertEqual(left, 8)

    async def test_deleting_all_conversations_folds_everything_of_the_user_only(self):
        user_id, project, *_ = await self.spread()
        other = await make_user()
        other_conv = await make_conversation(other)
        await add_run(other, other_conv, age=5)
        before = await totals(user_id, project)
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_all_conversations_for_user(db, user_id)
        self.assertEqual(await live_count(user_id), 0)
        self.assertEqual(await live_count(other), 1)
        self.assertSame(before, await totals(user_id, project))

    async def test_a_run_still_going_in_a_deleted_conversation_is_folded_later(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=1)
        running = await add_run(user_id, conv, age=1, status="running")
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, conv)
        self.assertEqual(await live_count(user_id), 1)
        async with AsyncSessionLocal() as db:
            await db.execute(ExecutionMetrics.__table__.update().where(ExecutionMetrics.execution_id == running).values(status="completed"))
            await db.commit()
            self.assertEqual(await ExpenditureRepo.fold_older_than(db, NOW + timedelta(days=1)), 1)
        self.assertEqual(await live_count(user_id), 0)


class TestDaemons(_Case):
    async def daemon_runs(self, user_id, name, n):
        conv = await make_conversation(user_id)
        for i in range(n):
            await add_run(user_id, conv, age=n - i, trigger="daemon", daemon=name, cost=0.02)
        return conv

    async def test_the_newest_fifty_rule_folds_instead_of_deleting(self):
        user_id = await make_user()
        await self.daemon_runs(user_id, "watcher", 5)
        before = await totals(user_id)
        async with AsyncSessionLocal() as db:
            self.assertEqual(await ExecutionMetricsRepo.purge_old_daemon_runs(db, user_id, "watcher", keep=2), 3)
        self.assertEqual(await live_count(user_id), 2)
        self.assertSame(before, await totals(user_id))

    async def test_deleting_a_daemon_folds_its_runs(self):
        from core.daemons.registry import daemon_registry
        from core.db.models import DaemonConfig
        user_id = await make_user()
        await self.daemon_runs(user_id, "gone", 3)
        other = await self.daemon_runs(user_id, "stays", 2)
        async with AsyncSessionLocal() as db:
            db.add(DaemonConfig(user_id=user_id, name="gone", description="d", trigger_message="t", system_prompt="s", tools=[], max_steps=3))
            await db.commit()
        before = await totals(user_id)
        self.assertTrue(await daemon_registry.delete(user_id, "gone"))
        async with AsyncSessionLocal() as db:
            names = [d for (d,) in (await db.execute(select(ExecutionMetrics.daemon_name).where(ExecutionMetrics.user_id == user_id))).all()]
        self.assertEqual(sorted(names), ["stays", "stays"])
        self.assertSame(before, await totals(user_id))

    async def test_a_daemons_spend_counts_under_its_trigger_in_the_project_view(self):
        user_id = await make_user()
        project = f"p-{uuid.uuid4().hex[:6]}"
        conv = await make_conversation(user_id, project)
        await add_run(user_id, conv, age=100, trigger="daemon", daemon="d", project_id=project)
        await add_run(user_id, conv, age=100, project_id=project)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
            agg = await ExecutionMetricsRepo.aggregate_for_project(db, project)
        self.assertEqual(agg["trigger_counts"], {"daemon": 1, "conversation": 1})
        self.assertEqual((agg["total_executions"], agg["successful"], agg["success_rate"]), (2, 2, 1.0))


class TestTheCleanupPass(_Case):
    async def test_the_pass_folds_what_is_older_than_the_setting(self):
        from core.tasks import cleanup
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100)
        await add_run(user_id, conv, age=40)
        await add_run(user_id, conv, age=2)
        before = await totals(user_id)
        with patch("config.settings.METRICS_RETENTION_DAYS", 30):
            out = await cleanup._fold_old_metrics()
        self.assertGreaterEqual(out["folded"], 2)
        self.assertEqual(await live_count(user_id), 1)
        self.assertSame(before, await totals(user_id))

    async def test_zero_switches_the_age_rule_off(self):
        from core.tasks import cleanup
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=400)
        with patch("config.settings.METRICS_RETENTION_DAYS", 0):
            out = await cleanup._fold_old_metrics()
        self.assertEqual(out["folded"], 0)
        self.assertEqual(await live_count(user_id), 1)

    async def test_the_pass_is_in_the_daily_loop(self):
        text = (BACKEND / "core" / "tasks" / "cleanup.py").read_text(encoding="utf-8")
        self.assertIn('_run_pass_with_retry("Metrics fold", _fold_old_metrics)', text)

    def test_the_default_is_ninety_days_and_the_name_is_the_agreed_one(self):
        import config.settings as settings
        self.assertEqual(settings.METRICS_RETENTION_DAYS, 90)
        self.assertIn('os.getenv("EVA_METRICS_RETENTION_DAYS", "90")', (BACKEND / "config" / "settings.py").read_text(encoding="utf-8"))


class TestPaidToolsAndMcpAreReady(_Case):
    """No producer writes a tool or mcp row yet; the ledger must already hold one and keep it apart from the llm numbers."""

    async def test_a_paid_tool_row_is_kept_counted_by_kind_and_not_mixed_into_the_llm_totals(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, cost=0.10)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW)
            db.add_all([ExpenditureDaily(user_id=user_id, day=days_ago(100).date(), kind="mcp", source="search-server", item="web_search",
                                         runs=4, cost_usd=0.40, cost_known_count=4),
                        ExpenditureDaily(user_id=user_id, day=days_ago(50).date(), kind="tool", source="vendor", item="ocr",
                                         runs=2, cost_usd=0.06, cost_known_count=2)])
            await db.commit()
            agg = await ExecutionMetricsRepo.aggregate_for_user(db, user_id)
            spend = await ExpenditureRepo.spend_by_kind(db, user_id)
        self.assertEqual(agg["execution_count"], 1)
        self.assertAlmostEqual(agg["total_cost_usd"], 0.10)
        self.assertAlmostEqual(spend["llm"]["cost_usd"], 0.10)
        self.assertAlmostEqual(spend["mcp"]["cost_usd"], 0.40)
        self.assertAlmostEqual(spend["tool"]["cost_usd"], 0.06)
        self.assertAlmostEqual(sum(v["cost_usd"] for v in spend.values()), 0.56)

    async def test_the_total_spend_includes_runs_not_yet_folded(self):
        user_id = await make_user()
        conv = await make_conversation(user_id)
        await add_run(user_id, conv, age=100, cost=0.10)
        await add_run(user_id, conv, age=1, cost=0.05)
        async with AsyncSessionLocal() as db:
            await ExpenditureRepo.fold_older_than(db, NOW - timedelta(days=30))
            spend = await ExpenditureRepo.spend_by_kind(db, user_id)
        self.assertAlmostEqual(spend["llm"]["cost_usd"], 0.15)
        self.assertEqual(spend["llm"]["runs"], 2)

    def test_the_kinds_are_the_three_agreed_ones_and_money_is_usd_only(self):
        self.assertEqual(exp.KINDS, ("llm", "tool", "mcp"))
        self.assertIn("cost_usd", ExpenditureDaily.__table__.c)
        self.assertNotIn("currency", ExpenditureDaily.__table__.c)

    def test_the_ledger_has_no_delete_path(self):
        import inspect
        source = inspect.getsource(exp)
        self.assertNotIn("delete(ExpenditureDaily", source)


class TestTheMigration(unittest.TestCase):
    def test_0025_creates_the_ledger_and_the_index_and_downgrades_cleanly(self):
        import sqlite3
        tmp = Path(tempfile.mkdtemp(prefix="eva-mig-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        db = tmp / "m.db"
        env = {k: v for k, v in os.environ.items() if k != "EVA_LOG_DIR"}
        env["DATABASE_URL"] = "sqlite+aiosqlite:///" + str(db).replace("\\", "/")

        def run(*args):
            proc = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        run("upgrade", "0025")
        con = sqlite3.connect(str(db))
        cols = [r[1] for r in con.execute("pragma table_info(expenditure_daily)")]
        idx = [r[1] for r in con.execute("pragma index_list(execution_metrics)")]
        con.close()
        for needed in ("user_id", "day", "project_id", "kind", "source", "item", "status", "trigger", "runs", "cost_usd", "cost_known_count"):
            self.assertIn(needed, cols)
        self.assertIn("ix_execution_metrics_user_created", idx)
        run("downgrade", "0024")
        con = sqlite3.connect(str(db))
        self.assertIsNone(con.execute("select 1 from sqlite_master where name='expenditure_daily'").fetchone())
        con.close()


if __name__ == "__main__":
    unittest.main()
