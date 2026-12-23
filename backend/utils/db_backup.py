# utils/db_backup.py
"""
A copy of the database before a migration changes it (2026-12-14: needed for a packaged install, where an update arrives by itself and
the user cannot undo it; useful for every build).

Before ``alembic upgrade head``, when the database file exists and its revision is not the head the new version expects, the file is copied
(with SQLite's own backup, which is consistent while the file is in use and handles the write-ahead log) into ``<data folder>/backups/``,
the copy is checked, and only the newest DB_MIGRATION_BACKUPS_KEEP copies are kept. A fresh database, one already at the head, a
non-SQLite database, a turned-off setting (EVA_DB_MIGRATION_BACKUP=0) or too little free disk space is skipped, with the reason.

It never raises and never stops the start: a failed copy is logged as an error and the migration goes on (a start that refuses to run is
worse for the user than an update without a copy). The result is a dict with a ``state``.

Restoring (EVA must not be running): ``python -m utils.db_backup --list`` shows the copies; ``python -m utils.db_backup --restore <file>``
puts one back (the current file is kept beside it as ``.before-restore``).
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

BACKUP_DIR_NAME = "backups"
_MARK = ".pre-"
_SUFFIX = ".bak"


def _sqlite_path(database_url: Optional[str]) -> Optional[str]:
    from core.record.legacy_startup import sqlite_path  # noqa: PLC0415
    return sqlite_path(database_url) if database_url else None


def _current_revision(db_path: str) -> Optional[str]:
    """The database's alembic revision; None when it has none; '' when the file holds no tables at all."""
    con = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        if not tables:
            return ""
        if "alembic_version" not in tables:
            return None
        row = con.execute("select version_num from alembic_version").fetchone()
        return row[0] if row else None
    finally:
        con.close()


def _head_revision() -> Optional[str]:
    from alembic.config import Config  # noqa: PLC0415
    from alembic.script import ScriptDirectory  # noqa: PLC0415
    return ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()


def list_backups(directory: Path) -> List[Path]:
    """The migration copies in ``directory`` (the data folder's backups folder), oldest first."""
    if not directory.is_dir():
        return []
    return sorted((p for p in directory.iterdir() if _MARK in p.name and p.name.endswith(_SUFFIX)), key=lambda p: (p.stat().st_mtime, p.name))


def _table_names(con: sqlite3.Connection) -> List[str]:
    return sorted(r[0] for r in con.execute("select name from sqlite_master where type='table'"))


def _verify(copy: Path, expected_tables: List[str]) -> None:
    """Raises when the copy is damaged or does not hold the tables the original does."""
    check = sqlite3.connect(str(copy))
    try:
        if check.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("the copy failed its integrity check")
        if _table_names(check) != expected_tables:
            raise RuntimeError("the copy holds different tables")
    finally:
        check.close()


def _copy_and_check(db_path: str, dest: Path) -> None:
    src = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
        finally:
            out.close()
        _verify(dest, _table_names(src))
    finally:
        src.close()


def backup_before_migration(database_url: Optional[str] = None, *, head: Optional[str] = None) -> Dict[str, Any]:
    """The whole step; returns a summary dict with a ``state`` (backed_up, up_to_date, nothing_to_do, skipped, failed). Never raises."""
    dest: Optional[Path] = None
    try:
        import config.settings as s  # noqa: PLC0415
        if not s.DB_MIGRATION_BACKUP:
            return {"state": "skipped", "why": "turned off (EVA_DB_MIGRATION_BACKUP=0)"}
        if database_url is None:
            database_url = s.DATABASE_URL
        db_path = _sqlite_path(database_url)
        if db_path is None:
            return {"state": "skipped", "why": "the database is not a file-based SQLite database"}
        if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
            return {"state": "nothing_to_do", "why": "no database yet"}
        current = _current_revision(db_path)
        if current == "":
            return {"state": "nothing_to_do", "why": "the database is empty"}
        head = head or _head_revision()
        if current is not None and current == head:
            return {"state": "up_to_date", "revision": current}
        folder = Path(db_path).resolve().parent / BACKUP_DIR_NAME
        size = os.path.getsize(db_path)
        folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder).free
        if free < int(size * 1.2) + 16 * 1024 * 1024:
            logger.error("[DB BACKUP] not enough free disk space for a copy (%d MB free, database %d MB); migrating without one",
                         free // 2 ** 20, size // 2 ** 20)
            return {"state": "skipped", "why": "not enough free disk space", "free_mb": free // 2 ** 20, "database_mb": size // 2 ** 20}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = folder / f"{Path(db_path).name}{_MARK}{current or 'none'}-to-{head}-{stamp}{_SUFFIX}"
        _copy_and_check(db_path, dest)
        keep = max(1, int(s.DB_MIGRATION_BACKUPS_KEEP))
        for old in list_backups(folder)[:-keep]:
            try:
                old.unlink()
            except OSError:
                logger.debug("Could not remove an old migration copy: %s", old, exc_info=True)
        logger.info("[DB BACKUP] %s -> %s copied to %s (%d MB)", current or "no revision", head, dest, size // 2 ** 20)
        return {"state": "backed_up", "path": str(dest), "from": current, "to": head, "size_mb": size // 2 ** 20}
    except Exception as exc:  # noqa: BLE001
        logger.error("[DB BACKUP] could not copy the database before the migration; migrating without one: %s", exc, exc_info=True)
        if dest is not None:
            try:
                dest.unlink()
            except OSError:
                pass
        return {"state": "failed", "error": str(exc)}


def restore(backup: str, database_url: Optional[str] = None) -> str:
    """Put a copy back as the database (EVA must not be running: the instance lock is taken). Returns the file written."""
    import config.settings as s  # noqa: PLC0415
    from utils.instance_lock import AlreadyRunning, acquire, data_directory  # noqa: PLC0415
    database_url = database_url or s.DATABASE_URL
    db_path = _sqlite_path(database_url)
    if db_path is None:
        raise RuntimeError("the database is not a file-based SQLite database")
    src = Path(backup)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    check = sqlite3.connect(str(src))
    try:
        if check.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("that copy fails its integrity check")
    finally:
        check.close()
    try:
        acquire(data_directory(database_url))
    except AlreadyRunning as exc:
        raise RuntimeError(f"EVA is running; close it first ({exc})") from exc
    live = Path(db_path)
    if live.exists():
        shutil.copy2(live, str(live) + ".before-restore")
    for extra in ("-wal", "-shm"):                      # a leftover write-ahead log would be replayed onto the restored file
        p = Path(str(live) + extra)
        if p.exists():
            p.unlink()
    shutil.copy2(src, live)
    return str(live)


def _main(argv: List[str]) -> int:
    import config.settings as s  # noqa: PLC0415
    db_path = _sqlite_path(s.DATABASE_URL)
    if db_path is None:
        print("The database is not a file-based SQLite database.")
        return 1
    if len(argv) >= 1 and argv[0] == "--list":
        for p in list_backups(Path(db_path).resolve().parent / BACKUP_DIR_NAME):
            print(f"{p}  ({p.stat().st_size // 2 ** 20} MB, {datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d %H:%M})")
        return 0
    if len(argv) == 2 and argv[0] == "--restore":
        print("Restored:", restore(argv[1]))
        return 0
    print("usage: python -m utils.db_backup --list | --restore <copy>")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
