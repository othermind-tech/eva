# core/record/legacy_startup.py
"""
TR-07 phase 3, the gated startup step: the conversations of the old transcript tables become records, then the tables go.

Run once at every start, after the migrations and before the app serves (main.py lifespan). The record is the only transcript;
`messages`, `tool_calls` and `conversation_summaries` hold nothing the app reads. A database that still has rows in them
(an install from before the record) is handled in this order, and ONLY in this order:

  1. convert every conversation with messages to a record (core/record/legacy_conversion.py: idempotent, atomic per
     conversation, each one verified against its old rows before it is written);
  2. only if EVERY conversation verified: copy the database file to a dated backup beside it and check the copy;
  3. only if the backup is good: drop the three tables.

Anything else drops nothing: the failure is logged with the conversations and their problems, the tables stay, and the next
start tries again. A conversation that failed is remembered for this run (``is_unconverted``) so a message cannot be sent
into it: that would start a second, empty history beside the one that could not be converted.

A database with no rows in the old tables (a fresh install, or an already converted one) just has the empty tables dropped
(migration 0023 normally already did). A database that is not SQLite is left alone. This function never raises; the caller
logs the result and carries on.

Messages with no conversation row (orphans) are not conversions: nothing could reach them already. They stay in the backup.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)

OLD_TABLES = ("tool_calls", "conversation_summaries", "messages")          # the child first

_UNCONVERTED: Set[str] = set()


def is_unconverted(conversation_id: Optional[str]) -> bool:
    """Did this conversation fail the conversion on this start (so it has no record and must not get one by accident)?"""
    return bool(conversation_id) and str(conversation_id) in _UNCONVERTED


def reset_for_tests() -> None:
    _UNCONVERTED.clear()


def sqlite_path(database_url: str) -> Optional[str]:
    """The file of an SQLite URL (``sqlite+aiosqlite:///./eva.db``), None for anything else (or an in-memory database)."""
    if not database_url or not database_url.startswith("sqlite"):
        return None
    path = database_url.split(":///", 1)[1] if ":///" in database_url else ""
    if not path or path.startswith(":memory:"):
        return None
    return os.path.abspath(path)


def _tables(con: sqlite3.Connection) -> Set[str]:
    return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}


def _count(con: sqlite3.Connection, table: str) -> int:
    return con.execute(f'select count(*) from "{table}"').fetchone()[0]


def _backup(db_path: str) -> str:
    """Copy the database (consistently, through SQLite's own backup) to a dated file beside it and check the copy."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = f"{db_path}.pre-record-{stamp}.bak"
    src = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    check = sqlite3.connect(dest)
    try:
        if check.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("the backup failed its integrity check")
        src2 = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
        try:
            for table in OLD_TABLES:
                if table in _tables(src2) and _count(src2, table) != _count(check, table):
                    raise RuntimeError(f"the backup holds a different number of rows in {table}")
        finally:
            src2.close()
    finally:
        check.close()
    return dest


def _drop(db_path: str) -> None:
    con = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        con.execute("pragma foreign_keys=OFF")
        con.execute("begin immediate")
        try:
            for table in OLD_TABLES:
                con.execute(f'drop table if exists "{table}"')
            con.execute("commit")
        except BaseException:
            con.execute("rollback")
            raise
    finally:
        con.close()


def run_startup_conversion(database_url: Optional[str] = None) -> Dict[str, Any]:
    """The whole step. Returns a summary dict with a ``state``; never raises."""
    try:
        if database_url is None:
            from config.settings import DATABASE_URL  # noqa: PLC0415
            database_url = DATABASE_URL
        db_path = sqlite_path(database_url)
        if db_path is None:
            return {"state": "skipped", "why": "the database is not a file-based SQLite database"}
        if not os.path.exists(db_path):
            return {"state": "nothing_to_do", "why": "no database file yet"}

        con = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
        try:
            present = [t for t in OLD_TABLES if t in _tables(con)]
            rows = {t: _count(con, t) for t in present}
        finally:
            con.close()
        if not present:
            return {"state": "nothing_to_do", "why": "the old tables are already gone"}
        if not any(rows.values()):
            _drop(db_path)
            return {"state": "dropped_empty", "tables": present}

        from core.record import legacy_conversion  # noqa: PLC0415
        report = legacy_conversion.run(db_path, dry_run=False)
        counts = report.counts()
        failed = [c for c in report.conversations if c.status == "failed"]
        _UNCONVERTED.clear()
        _UNCONVERTED.update(c.conversation_id for c in failed)
        if failed:
            for c in failed:
                logger.error("[RECORD] Conversation %s could not be converted (%s); the old tables are kept",
                             c.conversation_id, "; ".join(c.problems)[:400])
            return {"state": "failed", "counts": counts, "failed": [c.conversation_id for c in failed],
                    "orphan_messages": report.orphan_messages}
        try:
            backup = _backup(db_path)
        except Exception as exc:
            logger.error("[RECORD] The database backup before dropping the old tables failed (%s); the tables are kept", exc)
            return {"state": "backup_failed", "counts": counts, "error": str(exc)}
        _drop(db_path)
        return {"state": "converted_and_dropped", "counts": counts, "backup": backup,
                "orphan_messages": report.orphan_messages, "seconds": round(report.seconds, 2)}
    except Exception as exc:
        logger.error("[RECORD] The legacy conversion step failed (%s); nothing was dropped", exc, exc_info=True)
        return {"state": "error", "error": str(exc)}
