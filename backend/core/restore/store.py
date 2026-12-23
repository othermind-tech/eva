# core/restore/store.py
"""
The restore-point store (TR-09, decision row 12): one small SQLite file per conversation, beside its record
(``<conversation folder>/restore/restore.db``), holding content-addressed before-images of files.

    blobs      content hash -> compressed bytes (one copy of any content, however many times it is saved)
    captures   one row per (turn, path): what the path held BEFORE EVA first changed it in that turn
               ("file" with a hash, "absent" for a file EVA created, "dir" for a folder, "no_image" when it could
               not be saved, with the reason)
    paths      the last state EVA left each path in (a hash), so a restore can tell that somebody else changed it since
    restores   one row per restore that was applied, with the safety copy of what each file held just before it
               (this is what "undo the rewind" puts back)

A "turn" is named by the sequence number of the user record that started it (the anchor): sequence numbers never repeat,
so an anchor identifies a turn for the life of the conversation, and a turn that a rewind removed is recognised by its
anchor no longer being live.

The store is behind a small interface (``save`` / ``restore`` / ``manifest`` in capture.py and restorer.py use it); nothing
else opens the file. A connection is opened for each operation and closed again, so moving or deleting the conversation's
folder is safe on Windows (the same rule as the record).

"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import sqlite3
import threading
import time
import zlib
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS blobs (
    hash TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    packed INTEGER NOT NULL,
    data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    anchor_seq INTEGER NOT NULL,
    key TEXT NOT NULL,
    path TEXT NOT NULL,
    state TEXT NOT NULL,
    hash TEXT,
    size INTEGER,
    mode INTEGER,
    reason TEXT,
    tool TEXT,
    call_id TEXT,
    execution_id TEXT,
    ts REAL NOT NULL,
    UNIQUE (anchor_seq, key)
);
CREATE INDEX IF NOT EXISTS captures_anchor ON captures (anchor_seq);
CREATE TABLE IF NOT EXISTS paths (
    key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    state TEXT NOT NULL,
    hash TEXT,
    anchor_seq INTEGER,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS baseline (
    key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS restores (
    id TEXT PRIMARY KEY,
    from_seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    summary TEXT,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS restore_entries (
    restore_id TEXT NOT NULL,
    key TEXT NOT NULL,
    path TEXT NOT NULL,
    state TEXT NOT NULL,
    hash TEXT,
    size INTEGER,
    mode INTEGER,
    PRIMARY KEY (restore_id, key)
);
"""

_SCHEMA_VERSION = 1

_locks_guard = threading.Lock()
_locks: Dict[str, threading.RLock] = {}


def path_key(path: str) -> str:
    """The identity of a path in the store: absolute, normalised, case-folded on Windows."""
    return os.path.normcase(os.path.abspath(path))


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: str, *, limit: Optional[int] = None) -> Optional[str]:
    """SHA-256 of a file's content, or None when it cannot be read (or is over ``limit`` bytes)."""
    try:
        if limit is not None and os.path.getsize(path) > limit:
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


class RestoreStore:
    """The store of one conversation. ``folder`` is the conversation's record folder."""

    def __init__(self, folder: pathlib.Path) -> None:
        self.dir = pathlib.Path(folder) / "restore"
        self.db_path = self.dir / "restore.db"
        key = os.path.normcase(os.path.abspath(str(self.db_path)))
        with _locks_guard:
            self._lock = _locks.setdefault(key, threading.RLock())

    # -- connection ---------------------------------------------------------
    @contextlib.contextmanager
    def _conn(self, create: bool = True) -> Iterator[sqlite3.Connection]:
        if create:
            self.dir.mkdir(parents=True, exist_ok=True)
        elif not self.db_path.exists():
            raise FileNotFoundError(str(self.db_path))
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=30000")
                if conn.execute("PRAGMA user_version").fetchone()[0] < _SCHEMA_VERSION:
                    conn.executescript(_SCHEMA)
                    conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.execute("COMMIT")
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def exists(self) -> bool:
        return self.db_path.exists()

    # -- blobs --------------------------------------------------------------
    @staticmethod
    def _put_blob(conn: sqlite3.Connection, data: bytes) -> str:
        digest = hash_bytes(data)
        row = conn.execute("SELECT 1 FROM blobs WHERE hash=?", (digest,)).fetchone()
        if row is None:
            packed = zlib.compress(data, 3) if len(data) > 64 else data
            is_packed = 1 if packed is not data and len(packed) < len(data) else 0
            conn.execute("INSERT INTO blobs (hash, size, packed, data) VALUES (?,?,?,?)",
                         (digest, len(data), is_packed, sqlite3.Binary(packed if is_packed else data)))
        return digest

    def put_blob(self, data: bytes) -> str:
        with self._conn() as conn:
            return self._put_blob(conn, data)

    def get_blob(self, digest: str) -> Optional[bytes]:
        if not self.exists():
            return None
        with self._conn(create=False) as conn:
            row = conn.execute("SELECT packed, data FROM blobs WHERE hash=?", (digest,)).fetchone()
        if row is None:
            return None
        raw = bytes(row["data"])
        return zlib.decompress(raw) if row["packed"] else raw

    def has_blob(self, digest: str) -> bool:
        if not self.exists():
            return False
        with self._conn(create=False) as conn:
            return conn.execute("SELECT 1 FROM blobs WHERE hash=?", (digest,)).fetchone() is not None

    def stored_bytes(self) -> int:
        if not self.exists():
            return 0
        with self._conn(create=False) as conn:
            return int(conn.execute("SELECT COALESCE(SUM(LENGTH(data)),0) FROM blobs").fetchone()[0])

    # -- captures (before-images) -----------------------------------------------
    def has_capture(self, anchor_seq: int, path: str) -> bool:
        if not self.exists():
            return False
        with self._conn(create=False) as conn:
            return conn.execute("SELECT 1 FROM captures WHERE anchor_seq=? AND key=?",
                                (anchor_seq, path_key(path))).fetchone() is not None

    def save(self, anchor_seq: int, path: str, state: str, *, data: Optional[bytes] = None, size: Optional[int] = None,
             mode: Optional[int] = None, reason: Optional[str] = None, tool: Optional[str] = None,
             call_id: Optional[str] = None, execution_id: Optional[str] = None) -> bool:
        """
        Record what ``path`` held before this turn's first change to it. state: "file" (``data`` is its content),
        "absent", "dir", or "no_image" (``reason`` says why). Returns False when the turn already has a row for the
        path (the first one is the one that matters).
        """
        key = path_key(path)
        with self._conn() as conn:
            if conn.execute("SELECT 1 FROM captures WHERE anchor_seq=? AND key=?", (anchor_seq, key)).fetchone():
                return False
            digest = self._put_blob(conn, data) if (state == "file" and data is not None) else None
            conn.execute(
                "INSERT INTO captures (anchor_seq, key, path, state, hash, size, mode, reason, tool, call_id, execution_id, ts)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (anchor_seq, key, os.path.abspath(path), state, digest,
                 size if size is not None else (len(data) if data is not None else None), mode, reason, tool, call_id,
                 execution_id, time.time()))
        return True

    @staticmethod
    def _capture_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {k: row[k] for k in row.keys()}

    def manifest(self, *, anchors: Optional[Iterable[int]] = None) -> List[Dict[str, Any]]:
        """Every capture row, oldest first (optionally only those of the given turns)."""
        if not self.exists():
            return []
        with self._conn(create=False) as conn:
            rows = [self._capture_dict(r) for r in conn.execute("SELECT * FROM captures ORDER BY id")]
        if anchors is not None:
            wanted = set(anchors)
            rows = [r for r in rows if r["anchor_seq"] in wanted]
        return rows

    def captures_from(self, from_seq: int, live_anchors: Optional[Iterable[int]] = None) -> List[Dict[str, Any]]:
        """
        What a restore to "before the turn at ``from_seq``" has to put back: for each path changed in a live turn
        at or after ``from_seq``, the capture of the EARLIEST such turn (its before-image is the state the path had
        when that stretch of the conversation began).
        """
        rows = [r for r in self.manifest() if r["anchor_seq"] >= from_seq]
        if live_anchors is not None:
            live = set(live_anchors)
            rows = [r for r in rows if r["anchor_seq"] in live]
        earliest: Dict[str, Dict[str, Any]] = {}
        for row in sorted(rows, key=lambda r: (r["anchor_seq"], r["id"])):
            earliest.setdefault(row["key"], row)
        return list(earliest.values())

    # -- the last state EVA left a path in --------------------------------------
    def set_last(self, path: str, state: str, digest: Optional[str], anchor_seq: Optional[int] = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO paths (key, path, state, hash, anchor_seq, ts) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET path=excluded.path, state=excluded.state, hash=excluded.hash,"
                " anchor_seq=excluded.anchor_seq, ts=excluded.ts",
                (path_key(path), os.path.abspath(path), state, digest, anchor_seq, time.time()))

    def get_last(self, path: str) -> Optional[Dict[str, Any]]:
        if not self.exists():
            return None
        with self._conn(create=False) as conn:
            row = conn.execute("SELECT * FROM paths WHERE key=?", (path_key(path),)).fetchone()
        return self._capture_dict(row) if row else None

    # -- the opt-in baseline: content of files in the scanned folders (shell coverage) ---------
    def baseline_all(self) -> Dict[str, Dict[str, Any]]:
        if not self.exists():
            return {}
        with self._conn(create=False) as conn:
            return {r["key"]: self._capture_dict(r) for r in conn.execute("SELECT * FROM baseline")}

    def baseline_put(self, path: str, size: int, mtime_ns: int, data: bytes) -> str:
        with self._conn() as conn:
            digest = self._put_blob(conn, data)
            conn.execute(
                "INSERT INTO baseline (key, path, size, mtime_ns, hash) VALUES (?,?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET path=excluded.path, size=excluded.size, mtime_ns=excluded.mtime_ns,"
                " hash=excluded.hash", (path_key(path), os.path.abspath(path), size, mtime_ns, digest))
        return digest

    def baseline_forget(self, path: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM baseline WHERE key=?", (path_key(path),))

    # -- restores (the safety copy and the record of what was done) --------------
    def new_restore(self, restore_id: str, from_seq: int, summary: Optional[Dict[str, Any]] = None) -> None:
        with self._conn() as conn:
            conn.execute("INSERT INTO restores (id, from_seq, status, summary, ts) VALUES (?,?,?,?,?)",
                         (restore_id, from_seq, "applying", json.dumps(summary or {}, default=str), time.time()))

    def add_restore_entry(self, restore_id: str, path: str, state: str, *, data: Optional[bytes] = None,
                          size: Optional[int] = None, mode: Optional[int] = None) -> None:
        with self._conn() as conn:
            digest = self._put_blob(conn, data) if (state == "file" and data is not None) else None
            conn.execute(
                "INSERT OR REPLACE INTO restore_entries (restore_id, key, path, state, hash, size, mode) VALUES (?,?,?,?,?,?,?)",
                (restore_id, path_key(path), os.path.abspath(path), state, digest,
                 size if size is not None else (len(data) if data is not None else None), mode))

    def set_restore_status(self, restore_id: str, status: str, summary: Optional[Dict[str, Any]] = None) -> None:
        with self._conn() as conn:
            if summary is None:
                conn.execute("UPDATE restores SET status=? WHERE id=?", (status, restore_id))
            else:
                conn.execute("UPDATE restores SET status=?, summary=? WHERE id=?",
                             (status, json.dumps(summary, default=str), restore_id))

    def get_restore(self, restore_id: str) -> Optional[Dict[str, Any]]:
        if not self.exists():
            return None
        with self._conn(create=False) as conn:
            row = conn.execute("SELECT * FROM restores WHERE id=?", (restore_id,)).fetchone()
            if row is None:
                return None
            entries = [self._capture_dict(r) for r in
                       conn.execute("SELECT * FROM restore_entries WHERE restore_id=? ORDER BY path", (restore_id,))]
        out = self._capture_dict(row)
        out["summary"] = json.loads(out.get("summary") or "{}")
        out["entries"] = entries
        return out

    def list_restores(self) -> List[Dict[str, Any]]:
        if not self.exists():
            return []
        with self._conn(create=False) as conn:
            rows = [self._capture_dict(r) for r in conn.execute("SELECT * FROM restores ORDER BY ts")]
        for row in rows:
            row["summary"] = json.loads(row.get("summary") or "{}")
        return rows

    def delete_restore(self, restore_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM restore_entries WHERE restore_id=?", (restore_id,))
            conn.execute("DELETE FROM restores WHERE id=?", (restore_id,))
        self.gc_blobs()

    def rebase(self, old_root: str, new_root: str) -> int:
        """
        A folder was moved: point every saved path under ``old_root`` at ``new_root`` so a restore writes where the files are now,
        not where they used to be.
        """
        old_abs, new_abs = os.path.abspath(old_root), os.path.abspath(new_root)
        old_key = path_key(old_abs)

        def resolve(path: str) -> Optional[str]:
            key = path_key(path)
            if key != old_key and not key.startswith(old_key + os.sep):
                return None
            return new_abs + os.path.abspath(path)[len(old_abs):]

        return self.repoint(resolve)

    def repoint(self, resolve: Callable[[str], Optional[str]]) -> int:
        """
        Files were moved: ``resolve(saved path)`` gives where each one is now, or None to leave it. Every table that names a path
        is rewritten. Returns the number of rows changed.
        """
        if not self.exists():
            return 0
        changed = 0
        with self._conn(create=False) as conn:
            for table in ("captures", "paths", "baseline", "restore_entries"):
                rows = conn.execute(f"SELECT rowid AS rid, key, path FROM {table}").fetchall()
                for row in rows:
                    new_path = resolve(row["path"])
                    if not new_path or path_key(new_path) == row["key"]:
                        continue
                    new_path = os.path.abspath(new_path)
                    try:
                        conn.execute(f"UPDATE {table} SET key=?, path=? WHERE rowid=?", (path_key(new_path), new_path, row["rid"]))
                        changed += 1
                    except sqlite3.IntegrityError:
                        conn.execute(f"DELETE FROM {table} WHERE rowid=?", (row["rid"],))
        return changed

    # -- housekeeping -------------------------------------------------------
    def drop_captures_before(self, anchor_seq: int) -> int:
        """Forget the captures of turns before ``anchor_seq`` (a rewind past them can no longer restore their files)."""
        with self._conn() as conn:
            n = conn.execute("DELETE FROM captures WHERE anchor_seq < ?", (anchor_seq,)).rowcount
        self.gc_blobs()
        return n

    def drop_captures(self, anchors: Iterable[int]) -> int:
        anchors = list(anchors)
        if not anchors:
            return 0
        with self._conn() as conn:
            n = 0
            for a in anchors:
                n += conn.execute("DELETE FROM captures WHERE anchor_seq=?", (a,)).rowcount
        self.gc_blobs()
        return n

    def vacuum(self) -> None:
        """Give the pages freed by dropped captures back to the disk (own connection: VACUUM cannot run inside a transaction)."""
        if not self.exists():
            return
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("VACUUM")
            finally:
                conn.close()

    def gc_blobs(self) -> int:
        """Delete the content nothing refers to any more."""
        if not self.exists():
            return 0
        with self._conn(create=False) as conn:
            return conn.execute(
                "DELETE FROM blobs WHERE hash NOT IN (SELECT hash FROM captures WHERE hash IS NOT NULL)"
                " AND hash NOT IN (SELECT hash FROM restore_entries WHERE hash IS NOT NULL)"
                " AND hash NOT IN (SELECT hash FROM baseline)").rowcount


def store_for_folder(folder: pathlib.Path) -> RestoreStore:
    return RestoreStore(folder)
