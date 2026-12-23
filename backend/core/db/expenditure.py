# core/db/expenditure.py
"""
DB-03: the permanent expenditure ledger and how finished runs are folded into it.

``execution_metrics`` is the detailed record of each run (tool latencies, error text, fallback details) and is cleaned up.
``expenditure_daily`` (core/db/models.py::ExpenditureDaily) is what is kept for ever: tokens, cost and counts per UTC day,
project, kind, source, item, status and trigger. Folding a run adds its numbers to its day's row and deletes the detailed row,
inside the caller's transaction, so a failure can neither lose a run nor count it twice.

A run is folded
  * after METRICS_RETENTION_DAYS (the daily cleanup, ``fold_older_than``),
  * when its conversation is deleted, or all of the user's conversations (``fold(... conversation_id ...)``),
  * when its daemon is deleted, or when the daemon has more than its newest 50 runs.
Only finished runs are folded (a run that is still going is left, and is folded by a later pass once it has finished).

The readers (usage summary, cost dashboard, project metrics) add the live rows and the ledger rows. A date range that cuts
into the ledger's part counts whole days: a ledger row has a day, not a time.

Money is USD only. ``kind`` is "llm" today; "tool" and "mcp" are for paid tools and MCP servers that have no producer yet.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import delete, func, select

from .models import ExecutionMetrics, ExpenditureDaily

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = ("completed", "failed", "cancelled", "aborted")
KIND_LLM = "llm"
KINDS = ("llm", "tool", "mcp")


def day_of(moment: datetime) -> date:
    """The UTC day of a timestamp (a naive one is taken to be UTC, which is how the database returns them)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.date()


def _key_of(row: ExecutionMetrics) -> Tuple[str, date, str, str, str, str, str, str]:
    return (row.user_id, day_of(row.created_at), row.project_id or "", KIND_LLM, row.provider_used or "unknown",
            row.model_used or "unknown", row.status, row.triggered_by or "conversation")


class ExpenditureRepo:

    # ------------------------------------------------------------------ folding

    @staticmethod
    async def fold(db, condition, *, limit: Optional[int] = None) -> int:
        """
        Fold the finished execution_metrics rows that match ``condition`` into the ledger and delete them. Does NOT commit:
        the caller's transaction decides, so the fold and whatever else the caller does (deleting the conversation, pruning
        the daemon) stand or fall together. Returns how many rows were folded.
        """
        query = select(ExecutionMetrics).where(condition, ExecutionMetrics.status.in_(TERMINAL_STATUSES))
        if limit:
            query = query.limit(limit)
        rows = (await db.execute(query)).scalars().all()
        if not rows:
            return 0

        groups: Dict[tuple, Dict[str, Any]] = {}
        for r in rows:
            acc = groups.setdefault(_key_of(r), {"runs": 0, "cost_usd": 0.0, "cost_known_count": 0, "prompt_tokens": 0,
                                                 "completion_tokens": 0, "reasoning_tokens": 0, "cached_tokens": 0,
                                                 "total_steps": 0, "duration_ms_total": 0, "last_completed_at": None})
            acc["runs"] += 1
            if r.computed_cost_usd is not None:
                acc["cost_usd"] += float(r.computed_cost_usd)
                acc["cost_known_count"] += 1
            acc["prompt_tokens"] += r.prompt_tokens or 0
            acc["completion_tokens"] += r.completion_tokens or 0
            acc["reasoning_tokens"] += r.reasoning_tokens or 0
            acc["cached_tokens"] += r.cached_tokens or 0
            acc["total_steps"] += r.total_steps or 0
            acc["duration_ms_total"] += r.duration_ms or 0
            if r.completed_at is not None and (acc["last_completed_at"] is None or _aware(r.completed_at) > acc["last_completed_at"]):
                acc["last_completed_at"] = _aware(r.completed_at)

        for key, acc in groups.items():
            existing = await db.get(ExpenditureDaily, key)
            if existing is None:
                db.add(ExpenditureDaily(user_id=key[0], day=key[1], project_id=key[2], kind=key[3], source=key[4], item=key[5],
                                        status=key[6], trigger=key[7], **acc))
            else:
                existing.runs += acc["runs"]
                existing.cost_usd += acc["cost_usd"]
                existing.cost_known_count += acc["cost_known_count"]
                for column in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens", "total_steps", "duration_ms_total"):
                    setattr(existing, column, (getattr(existing, column) or 0) + acc[column])
                if acc["last_completed_at"] is not None and (existing.last_completed_at is None
                                                             or _aware(existing.last_completed_at) < acc["last_completed_at"]):
                    existing.last_completed_at = acc["last_completed_at"]
        await db.flush()
        await db.execute(delete(ExecutionMetrics).where(ExecutionMetrics.execution_id.in_([r.execution_id for r in rows])))
        return len(rows)

    @staticmethod
    async def fold_older_than(db, cutoff: datetime, *, batch: int = 2000) -> int:
        """Fold every finished run created before ``cutoff``, a batch per transaction. Returns how many were folded."""
        total = 0
        while True:
            n = await ExpenditureRepo.fold(db, ExecutionMetrics.created_at < cutoff, limit=batch)
            await db.commit()
            total += n
            if n < batch:
                return total

    # ------------------------------------------------------------------ reading

    @staticmethod
    async def rows(db, *, user_id: Optional[str] = None, project_id: Optional[str] = None, provider: Optional[str] = None,
                   start: Optional[datetime] = None, end: Optional[datetime] = None, kind: Optional[str] = KIND_LLM
                   ) -> List[ExpenditureDaily]:
        """Ledger rows of a user (or project) in a date range, whole days (a day is in if it is between the days of start and end)."""
        query = select(ExpenditureDaily)
        if user_id:
            query = query.where(ExpenditureDaily.user_id == user_id)
        if project_id:
            query = query.where(ExpenditureDaily.project_id == project_id)
        if provider:
            query = query.where(ExpenditureDaily.source == provider)
        if kind:
            query = query.where(ExpenditureDaily.kind == kind)
        if start:
            query = query.where(ExpenditureDaily.day >= day_of(start))
        if end:
            query = query.where(ExpenditureDaily.day <= day_of(end))
        return list((await db.execute(query)).scalars().all())

    @staticmethod
    async def spend_by_kind(db, user_id: str, *, start: Optional[datetime] = None, end: Optional[datetime] = None) -> Dict[str, dict]:
        """Everything the user spent, by kind: ledger rows plus the live (not yet folded) runs, which are all "llm" today."""
        out: Dict[str, dict] = {}
        for r in await ExpenditureRepo.rows(db, user_id=user_id, start=start, end=end, kind=None):
            e = out.setdefault(r.kind, {"cost_usd": 0.0, "runs": 0, "cost_known_count": 0})
            e["cost_usd"] += r.cost_usd or 0.0
            e["runs"] += r.runs or 0
            e["cost_known_count"] += r.cost_known_count or 0
        live = select(func.coalesce(func.sum(ExecutionMetrics.computed_cost_usd), 0.0), func.count(ExecutionMetrics.execution_id),
                      func.count(ExecutionMetrics.computed_cost_usd)).where(ExecutionMetrics.user_id == user_id)
        if start:
            live = live.where(ExecutionMetrics.created_at >= start)
        if end:
            live = live.where(ExecutionMetrics.created_at <= end)
        cost, runs, known = (await db.execute(live)).one()
        if runs:
            e = out.setdefault(KIND_LLM, {"cost_usd": 0.0, "runs": 0, "cost_known_count": 0})
            e["cost_usd"] += float(cost or 0.0)
            e["runs"] += runs
            e["cost_known_count"] += known
        return out

    # ------------------------------------------------------------------ merging into the existing aggregates

    @staticmethod
    def merge_totals(live: dict, rows: Iterable[ExpenditureDaily], *, live_with_cost: int, runs_key: str = "execution_count") -> dict:
        """
        Add ledger rows to an aggregate dict of the shape aggregate_for_user / aggregate_for_project return (``runs_key`` is
        "execution_count" for the first and "total_executions" for the second). The numbers it adds are the same ones those
        aggregates sum from the live rows, so the result equals what a table that was never cleaned up would have given.
        ``live_with_cost`` is how many live runs had a cost; it decides, with the ledger's count, whether the cost is partial.
        """
        rows = list(rows)
        if not rows:
            return live
        runs = sum(r.runs or 0 for r in rows)
        known = sum(r.cost_known_count or 0 for r in rows)
        live[runs_key] = (live.get(runs_key) or 0) + runs
        for name in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens"):
            live[name] = (live.get(name) or 0) + sum(getattr(r, name) or 0 for r in rows)
        live["total_tokens"] = live["prompt_tokens"] + live["completion_tokens"]
        live["tool_calls_count"] = (live.get("tool_calls_count") or 0) + sum(r.total_steps or 0 for r in rows)
        folded_ms = sum(r.duration_ms_total or 0 for r in rows)
        if live.get("duration_total_ms") is not None or folded_ms:
            live["duration_total_ms"] = (live.get("duration_total_ms") or 0) + folded_ms
        if live.get("total_cost_usd") is not None or known:
            live["total_cost_usd"] = (live.get("total_cost_usd") or 0.0) + sum(r.cost_usd or 0.0 for r in rows)
        live["cost_is_partial"] = bool(live[runs_key] > 0 and (live_with_cost + known) < live[runs_key])
        return live

    @staticmethod
    def merge_providers(live: List[dict], rows: Iterable[ExpenditureDaily], *, by_model: bool = False,
                        count_key: str = "execution_count", cost_key: str = "total_cost_usd", token_key: str = "total_tokens") -> List[dict]:
        """Add ledger rows to a per-provider (or per-provider-and-model) breakdown, keeping the largest run count first."""
        index = {((p["provider"], p.get("model")) if by_model else p["provider"]): p for p in live}
        for r in rows:
            provider = r.source or "unknown"
            key = (provider, r.item or "unknown") if by_model else provider
            entry = index.get(key)
            if entry is None:
                entry = {"provider": provider, count_key: 0, token_key: 0, cost_key: None}
                if by_model:
                    entry["model"] = r.item or "unknown"
                index[key] = entry
            entry[count_key] = (entry.get(count_key) or 0) + (r.runs or 0)
            entry[token_key] = (entry.get(token_key) or 0) + (r.prompt_tokens or 0) + (r.completion_tokens or 0)
            if entry.get(cost_key) is not None or r.cost_known_count:
                entry[cost_key] = (entry.get(cost_key) or 0.0) + (r.cost_usd or 0.0)
        return sorted(index.values(), key=lambda p: (-(p.get(count_key) or 0), p["provider"], p.get("model") or ""))


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)
