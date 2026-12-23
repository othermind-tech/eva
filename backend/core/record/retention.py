# core/record/retention.py
"""
TR-07 phase 3 / TR-09: what the conversation record keeps and for how long.

Three things, run together by the cleanup task (core/tasks/cleanup.py):

1. The purge of superseded records. A rewind, an edit or a retry supersedes a stretch of the record with a `revert`. The
   superseded records stay for a window (7 days) so the rewind can be looked at and, until the user sends another message,
   undone. After that they are purged: each one is replaced by a TOMBSTONE that keeps only what the log's own counters and
   the view need (seq, id, ts, turn, kind, subtype, execution id) and drops its content (canon, wire, blob references);
   a segment that is wholly superseded and is not the newest one is deleted; blobs nothing refers to any more are deleted.
   The `revert` records themselves are never purged (they are small and they are what keeps the tombstones superseded).
   A record is purged only when EVERY active revert that covers it is older than the window AND settled, and a revert is
   settled when a live user message follows it (after that an undo is no longer offered). Nothing live is ever touched, so
   the message list, the history the model reads and the export are the same before and after.

2. The restore points go on the same clock (spec decision 24: the record and its restore points are one unit). When a turn's
   records are purged, the captures anchored at that turn are dropped; the safety copies a rewind took (so the rewind could
   be undone) are dropped when that rewind is purged; the content nothing refers to is deleted. Restore points of LIVE turns
   live as long as the conversation.

3. Daemon runs: the newest N run folders of each daemon are kept (50); a run that failed or was gated is kept longer (30 days).

Why tombstones and not removal: SegmentLog derives the next sequence number and the turn counter from the newest segment
(max seq, header turn + user records in it). Removing records from it would repeat a sequence number or a turn.

The newest segment is rewritten under the writer's lock, so an append can never be lost to the rewrite.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from core.record import layout
from core.record import store as record_store
from core.record.store import NON_TURN_SUBTYPES, _atomic_write, _dumps, segment_files
from core.record.view import _range, _Superseded

logger = logging.getLogger(__name__)

# what a purged record keeps
_TOMBSTONE_KEYS = ("seq", "id", "ts", "turn", "kind", "subtype", "execution_id")
_HASH = re.compile(rb'"hash"\s*:\s*"([0-9a-f]{64})"')


@dataclass
class PurgeResult:
    records_purged: int = 0
    segments_deleted: int = 0
    segments_rewritten: int = 0
    blobs_deleted: int = 0
    bytes_freed: int = 0
    restore_captures_dropped: int = 0
    restore_safety_copies_dropped: int = 0
    purged_user_seqs: List[int] = field(default_factory=list)

    def changed(self) -> bool:
        return bool(self.records_purged or self.segments_deleted or self.blobs_deleted
                    or self.restore_captures_dropped or self.restore_safety_copies_dropped)

    def add(self, other: "PurgeResult") -> None:
        for name in ("records_purged", "segments_deleted", "segments_rewritten", "blobs_deleted", "bytes_freed",
                     "restore_captures_dropped", "restore_safety_copies_dropped"):
            setattr(self, name, getattr(self, name) + getattr(other, name))


def _parse_ts(value: Any) -> Optional[datetime]:
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


class _Scan(_Superseded):
    """
    _Superseded (the view's own rule for what a revert covers) that also remembers, for each active revert, whether it is
    old enough and settled. Fed newest record first, so when a revert is fed, ``live_user_after`` already says whether a
    live user message follows it.
    """

    def __init__(self, cutoff: datetime) -> None:
        super().__init__()
        self.cutoff = cutoff
        self.live_user_after = False
        self.info: List[Tuple[int, int, bool, Optional[str]]] = []      # (from, to, purgeable, restore_id)

    def feed_revert(self, rec: Dict[str, Any]) -> None:
        if self.covers(rec["seq"]):
            return
        rng = _range(rec)
        if not rng:
            return
        self.ranges.append(rng)
        ts = _parse_ts(rec.get("ts"))
        purgeable = bool(self.live_user_after and ts is not None and ts <= self.cutoff)
        self.info.append((rng[0], rng[1], purgeable, (rec.get("canon") or {}).get("restore_id")))

    def purgeable(self, rec: Dict[str, Any]) -> bool:
        """Superseded, and every revert that covers it is old enough and settled."""
        if not self.covers_record(rec):
            return False
        to_seq = (rec.get("canon") or {}).get("covers_to_seq") if rec.get("kind") == "compaction" else None
        for a, b, ok, _rid in self.info:
            if rec["seq"] < a or rec["seq"] > b:
                continue
            if isinstance(to_seq, int) and not (a <= to_seq):
                continue
            if not ok:
                return False
        return True


def _plan(records: List[Dict[str, Any]], cutoff: datetime) -> Tuple[Set[int], List[str]]:
    """The seqs to purge, and the restore ids of the rewinds that are purgeable."""
    scan = _Scan(cutoff)
    purge: Set[int] = set()
    for rec in reversed(records):
        if rec.get("kind") == "revert":
            scan.feed_revert(rec)
            continue
        if rec.get("purged"):
            continue
        if scan.covers_record(rec):
            if scan.purgeable(rec):
                purge.add(rec["seq"])
            continue
        if rec.get("kind") == "user" and rec.get("subtype") not in NON_TURN_SUBTYPES:
            scan.live_user_after = True
    return purge, [rid for _a, _b, ok, rid in scan.info if ok and rid]


def _tombstone(rec: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: rec[k] for k in _TOMBSTONE_KEYS if k in rec and rec[k] is not None}
    out["purged"] = True
    return out


def _rewrite_segment(path: pathlib.Path, purge: Set[int]) -> Tuple[int, bool, int]:
    """
    Replace the records of ``purge`` in one segment by tombstones. Returns (records purged, segment now holds nothing but
    tombstones, bytes freed). The segment is written to a temporary file and moved over the old one.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return 0, False, 0
    out: List[bytes] = []
    purged = 0
    only_tombstones = True
    for raw in data.splitlines(keepends=True):
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            out.append(raw)
            only_tombstones = False
            continue
        if not isinstance(obj, dict) or obj.get("header") or "seq" not in obj:
            out.append(raw)
            continue
        if obj["seq"] in purge and not obj.get("purged"):
            out.append((_dumps(_tombstone(obj)) + "\n").encode("utf-8"))
            purged += 1
        else:
            out.append(raw)
            if not obj.get("purged"):
                only_tombstones = False
    if not purged:
        return 0, only_tombstones, 0
    new = b"".join(out)
    _atomic_write(path, new)
    return purged, only_tombstones, max(0, len(data) - len(new))


def _referenced_hashes(folder: pathlib.Path) -> Set[str]:
    found: Set[str] = set()
    for path in segment_files(folder):
        try:
            found.update(m.decode() for m in _HASH.findall(path.read_bytes()))
        except OSError:
            pass
    return found


def _gc_blobs(folder: pathlib.Path) -> Tuple[int, int]:
    """Delete the record blobs no remaining record refers to. Returns (files deleted, bytes freed)."""
    root = folder / "blobs"
    if not root.is_dir():
        return 0, 0
    keep = _referenced_hashes(folder)
    deleted = freed = 0
    for sub in list(root.iterdir()):
        if not sub.is_dir():
            continue
        for blob in list(sub.iterdir()):
            if blob.is_file() and blob.name not in keep:
                try:
                    size = blob.stat().st_size
                    blob.unlink()
                    deleted += 1
                    freed += size
                except OSError:
                    logger.warning("Could not delete record blob %s", blob, exc_info=True)
        try:
            sub.rmdir()
        except OSError:
            pass                                                        # not empty
    return deleted, freed


def _has_reverts(folder: pathlib.Path) -> bool:
    for path in segment_files(folder):
        try:
            if b'"kind":"revert"' in path.read_bytes():
                return True
        except OSError:
            pass
    return False


def purge_conversation(folder: pathlib.Path, *, now: Optional[datetime] = None, days: Optional[int] = None) -> PurgeResult:
    """Purge the superseded records of ONE record folder (see the module docstring). Safe to repeat."""
    from config.settings import TRANSCRIPT_SUPERSEDED_RETENTION_DAYS  # noqa: PLC0415
    result = PurgeResult()
    folder = pathlib.Path(folder)
    if not folder.is_dir() or not _has_reverts(folder):
        return result
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=TRANSCRIPT_SUPERSEDED_RETENTION_DAYS if days is None else days)
    log = record_store.get_log(folder)
    with log._lock:                              # an append cannot slip in between the read and the replace
        records = list(record_store.iter_records(folder))
        purge, restore_ids = _plan(records, cutoff)
        if purge:
            files = segment_files(folder)
            for index, path in enumerate(files):
                in_segment = {rec["seq"] for rec in record_store.iter_records_in(path)} & purge
                if not in_segment:
                    continue
                purged, only_tombstones, freed = _rewrite_segment(path, purge)
                result.records_purged += purged
                result.bytes_freed += freed
                if purged:
                    result.segments_rewritten += 1
                if only_tombstones and index < len(files) - 1:
                    # wholly superseded, and not the newest segment (the writer reads its counters from the newest one)
                    size = path.stat().st_size if path.exists() else 0
                    path.unlink()
                    result.segments_deleted += 1
                    result.bytes_freed += size
            result.purged_user_seqs = sorted(
                rec["seq"] for rec in records
                if rec["seq"] in purge and rec.get("kind") == "user" and rec.get("subtype") not in NON_TURN_SUBTYPES)
        if purge or restore_ids:
            deleted, freed = _gc_blobs(folder)
            result.blobs_deleted += deleted
            result.bytes_freed += freed
        log._ready = False                       # the next append re-reads the folder
    _purge_restore_points(folder, result, restore_ids)
    if result.changed():
        logger.info("[RETENTION] Purged superseded records", extra={"folder": folder.name, **{
            k: v for k, v in result.__dict__.items() if k != "purged_user_seqs"}})
    return result


def _purge_restore_points(folder: pathlib.Path, result: PurgeResult, restore_ids: Iterable[str]) -> None:
    """The restore points that go with the purged turns, on the same clock (spec decision 24)."""
    try:
        from core.restore.store import store_for_folder  # noqa: PLC0415
        store = store_for_folder(folder)
        if not store.exists():
            return
        if result.purged_user_seqs:
            result.restore_captures_dropped += store.drop_captures(result.purged_user_seqs)
        for rid in restore_ids:
            if store.get_restore(rid) is not None:
                store.delete_restore(rid)
                result.restore_safety_copies_dropped += 1
        if result.restore_captures_dropped or result.restore_safety_copies_dropped:
            result.blobs_deleted += store.gc_blobs()
            store.vacuum()
    except Exception:
        logger.warning("Could not purge the restore points of %s", folder, exc_info=True)


# ---------------------------------------------------------------------------
# daemon runs
# ---------------------------------------------------------------------------

def _run_was_unhappy(folder: pathlib.Path) -> bool:
    """A run that ended in an error or was held at a gate (the user was asked)."""
    for path in segment_files(folder):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b'"kind":"error"' in data or b'"kind":"gate"' in data:
            return True
    return False


def prune_daemon_runs(runs_dir: pathlib.Path, *, now: Optional[float] = None, keep: Optional[int] = None,
                      protect_days: Optional[int] = None) -> int:
    """Keep the newest ``keep`` run folders of one daemon; older ones go, except a failed or gated run younger than ``protect_days``."""
    from config.settings import TRANSCRIPT_DAEMON_RUNS_KEEP, TRANSCRIPT_DAEMON_RUNS_PROTECT_DAYS  # noqa: PLC0415
    keep = TRANSCRIPT_DAEMON_RUNS_KEEP if keep is None else keep
    protect_days = TRANSCRIPT_DAEMON_RUNS_PROTECT_DAYS if protect_days is None else protect_days
    now = time.time() if now is None else now
    runs_dir = pathlib.Path(runs_dir)
    if not runs_dir.is_dir():
        return 0
    runs = []
    for p in runs_dir.iterdir():
        if p.is_dir():
            try:
                runs.append((p.stat().st_mtime, p))
            except OSError:
                pass
    runs.sort(key=lambda item: item[0], reverse=True)
    removed = 0
    for mtime, path in runs[keep:]:
        if now - mtime < protect_days * 86400 and _run_was_unhappy(path):
            continue
        record_store.close_folder(path)
        shutil.rmtree(path, ignore_errors=True)
        removed += 0 if path.exists() else 1
    return removed


def prune_one_daemon(user_id: str, daemon_id: str) -> int:
    """
    Trim ONE daemon's run folders right now. A daemon can run every minute, and the whole pass below runs once a day, so
    ``run_daemon`` calls this after each run: "keep the newest 50" is then true at all times, not once a day. Synchronous.
    """
    return prune_daemon_runs(layout.daemon_run_folder(user_id, daemon_id, "run").parent)      # the daemon's runs/ folder


# ---------------------------------------------------------------------------
# the whole pass
# ---------------------------------------------------------------------------

def _conversation_folders(user_dir: pathlib.Path) -> List[pathlib.Path]:
    places = [user_dir / "conversations"]
    try:
        places += [p / "conversations" for p in (user_dir / "projects").iterdir() if p.is_dir()]
    except OSError:
        pass
    out: List[pathlib.Path] = []
    for place in places:
        try:
            out += [p for p in place.iterdir() if p.is_dir()]
        except OSError:
            continue
    return out


def run_retention(now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass over every user's records. Synchronous; the cleanup task runs it in a thread."""
    total = PurgeResult()
    conversations = runs = 0
    try:
        users = [p for p in layout.root().iterdir() if p.is_dir()]
    except OSError:
        return {"conversations_scanned": 0}
    for user_dir in users:
        for folder in _conversation_folders(user_dir):
            conversations += 1
            try:
                total.add(purge_conversation(folder, now=now))
            except Exception:
                logger.warning("[RETENTION] Could not purge %s (skipped)", folder, exc_info=True)
        try:
            for daemon_dir in (user_dir / "daemons").iterdir():
                runs += prune_daemon_runs(daemon_dir / "runs", now=now.timestamp() if now else None)
        except OSError:
            pass
        except Exception:
            logger.warning("[RETENTION] Could not prune daemon runs of %s (skipped)", user_dir.name, exc_info=True)
    summary = {"conversations_scanned": conversations, "daemon_runs_removed": runs,
               **{k: v for k, v in total.__dict__.items() if k != "purged_user_seqs"}}
    logger.info("[RETENTION] Record retention pass complete: %s", summary)
    return summary
