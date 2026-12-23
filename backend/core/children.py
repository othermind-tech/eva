# core/children.py
"""
Removing a child once its work is done (P-29, decisions of 2026-12-07).

A child is a chat started for one job (from a task card of its parent, P-25). It is born, does its part, hands over; once the parent
has taken its results in, the child is removed. **Cleanup, not undo:** what the job produced stays (files, memory, project notes).
What goes:
  * the child chat (messages, record, working folders) to the trash, or deleted when too large for the trash;
  * its scratch (P-27) and its running background processes (stopped first, with their own scratch);
  * what it set up for its job: daemons and agent definitions it created (deleted), and a schedule, trigger or other setting it added to
    an existing one (only those fields are put back as they were).
Removing a child removes its own children (cascading, deepest first); any ancestor may remove any descendant. A chat with a run going is
left, with everything below it. What was set up is found in the rewind records (TR-09): "created daemon X", "changed daemon Y from A".

Safety: nothing here runs without the user's answer to the removal card (core/execution/removal_gate.py, or the user's own delete of a
parent). Everything is checked again when the user answers.

"""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_SCHEDULE_GROUP = {"run_interval_seconds", "schedule_cron", "schedule_timezone"}
MAX_CHATS = 200                       # a family larger than this is cut (the plan says so)
MAX_DEPTH = 20
ENTITY_TYPES = {"daemon": "daemon", "agent definition": "agent"}
_FIELD_WORDS = {
    "schedule_cron": "schedule", "schedule_timezone": "schedule", "run_interval_seconds": "schedule", "event_subscriptions": "trigger",
    "enabled": "on/off", "trigger_message": "trigger message", "system_prompt": "instructions", "tools": "tools", "model": "model",
    "provider": "model", "max_steps": "step limit", "project_id": "project", "description": "description", "kind": "kind",
    "retry_on_failure": "retries", "max_retries": "retries", "retry_delay_seconds": "retries", "execution_mode": "mode",
    "script_name": "script", "allowed_mcp_servers": "MCP servers", "is_default": "default",
}


@dataclass
class Node:
    id: str
    title: str
    parent_id: str
    parent_title: str
    depth: int
    project_id: Optional[str]
    last_activity: float
    children: List[str] = field(default_factory=list)


def _epoch(value: Optional[datetime]) -> float:
    if value is None:
        return 0.0
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()


def _iso(ts: float) -> Optional[str]:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


# ---------------------------------------------------------------------------------------------------------------------
# the family
# ---------------------------------------------------------------------------------------------------------------------

async def family(user_id: str, conversation_id: str) -> Dict[str, Node]:
    """Every descendant of a chat (children first, then theirs), keyed by id: the chats started from its task cards, and so on down."""
    from sqlalchemy import select  # noqa: PLC0415
    from core.db.models import Conversation, TaskSuggestion  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    out: Dict[str, Node] = {}
    titles: Dict[str, str] = {}
    frontier = [conversation_id]
    seen: Set[str] = {conversation_id}
    depth = 0
    async with AsyncSessionLocal() as db:
        root = await db.get(Conversation, conversation_id)
        titles[conversation_id] = (root.title if root else None) or "Untitled chat"
        while frontier and depth < MAX_DEPTH and len(out) < MAX_CHATS:
            depth += 1
            rows = (await db.execute(select(TaskSuggestion.conversation_id, Conversation.id, Conversation.title, Conversation.project_id,
                                            Conversation.updated_at, Conversation.created_at).join(
                Conversation, TaskSuggestion.started_conversation_id == Conversation.id).where(
                TaskSuggestion.user_id == user_id, Conversation.user_id == user_id,
                TaskSuggestion.conversation_id.in_(frontier)))).all()
            frontier = []
            for parent, cid, title, pid, updated, created in rows:
                if cid in seen or len(out) >= MAX_CHATS:
                    continue
                seen.add(cid)
                titles[cid] = title or "Untitled chat"
                out[cid] = Node(cid, titles[cid], parent, titles.get(parent, "a chat"), depth, pid, max(_epoch(updated), _epoch(created)))
                if parent in out:
                    out[parent].children.append(cid)
                frontier.append(cid)
    return out


def subtree(nodes: Dict[str, Node], root_id: str) -> List[str]:
    """``root_id`` and everything below it (in ``nodes``), parents before children."""
    out, stack = [], [root_id]
    while stack:
        cid = stack.pop(0)
        if cid in nodes and cid not in out:
            out.append(cid)
            stack.extend(nodes[cid].children)
    return out


async def is_descendant(user_id: str, ancestor_id: str, conversation_id: str) -> bool:
    return conversation_id in await family(user_id, ancestor_id)


async def chats_with_a_run_going(ids: Iterable[str]) -> Set[str]:
    from core.scratch import _has_run_going  # noqa: PLC0415
    out: Set[str] = set()
    for cid in ids:
        if await _has_run_going(cid):
            out.add(cid)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# where a chat's things are, and how big
# ---------------------------------------------------------------------------------------------------------------------

def chat_places(user_id: str, conversation_id: str, project_id: Optional[str], project_folder: Optional[str]) -> List[pathlib.Path]:
    """Every folder of one chat on disk: its record folders, its working folders, and its scratch in its project's folder."""
    from core import scratch  # noqa: PLC0415
    from core.record import layout  # noqa: PLC0415
    from utils.workspace import _is_real_dir, get_user_root  # noqa: PLC0415
    places = [layout.flat_conversation_folder(user_id, conversation_id), get_user_root(user_id) / "conversations" / conversation_id]
    if project_id:
        places += [layout.project_conversation_folder(user_id, project_id, conversation_id),
                   get_user_root(user_id) / "projects" / project_id / "conversations" / conversation_id]
    if project_folder:
        places.append(scratch.chat_dir(user_id, conversation_id, project_folder))
    out: List[pathlib.Path] = []
    for p in places:
        if _is_real_dir(p) and all(not _within(p, q) for q in out):
            out.append(p)
    return out


def _within(path: pathlib.Path, folder: pathlib.Path) -> bool:
    from core.scratch import _inside  # noqa: PLC0415
    return _inside(path, folder)


def measure(places: Iterable[pathlib.Path]) -> Tuple[int, int]:
    from core.storage import trash  # noqa: PLC0415
    size = files = 0
    for p in places:
        try:
            b, f = trash.measure(p)
        except OSError:
            continue
        size, files = size + b, files + f
    return size, files


def destination(user_id: str, size: int, trash_used: int = 0) -> str:
    """``trash``, or ``deleted`` when the item is too large for the trash or the trash has no room left for it (the existing limits)."""
    from core.storage.expiry import _trash_limits  # noqa: PLC0415
    largest, room = _trash_limits(user_id)
    return "deleted" if size > largest or size + trash_used > room else "trash"


# ---------------------------------------------------------------------------------------------------------------------
# what the children set up (from the rewind records)
# ---------------------------------------------------------------------------------------------------------------------

@dataclass
class SetUp:
    kind: str                         # daemon | agent
    name: str
    action: str                       # delete (a child created it) | restore (a child changed an existing one)
    chat_id: str
    chat_title: str
    before: Optional[Dict[str, Any]] = None
    set_fields: Optional[Dict[str, Any]] = None       # what the children set last (None: older records that do not say)
    touched_at: float = 0.0
    flag: Optional[str] = None
    flag_note: Optional[str] = None
    current: Optional[Dict[str, Any]] = None

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.name}"


def _effects_of(user_id: str, node: Node) -> List[Dict[str, Any]]:
    from core.record.backend import StreamRef  # noqa: PLC0415
    from core.restore import effects  # noqa: PLC0415
    try:
        return effects.live_effects(StreamRef.conversation(user_id, node.id, node.project_id))
    except Exception:  # noqa: BLE001
        logger.debug("Could not read a chat's change records", exc_info=True)
        return []


def _ts(rec: Dict[str, Any]) -> float:
    try:
        value = datetime.fromisoformat(str(rec.get("ts")))
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def collect_set_up(user_id: str, nodes: Iterable[Node]) -> List[SetUp]:
    """What the given chats created or changed (daemons, agent definitions), merged per thing. Blocking (reads records)."""
    seen: Dict[Tuple[str, str], List[Tuple[float, Node, Dict[str, Any]]]] = {}
    for node in nodes:
        for rec in _effects_of(user_id, node):
            canon = rec.get("canon") or {}
            entity = canon.get("entity") or {}
            kind = ENTITY_TYPES.get(entity.get("type"))
            if canon.get("kind") != "entity" or not kind or not entity.get("name"):
                continue
            seen.setdefault((kind, entity["name"]), []).append((_ts(rec), node, entity))
    out: List[SetUp] = []
    for (kind, name), changes in seen.items():
        changes.sort(key=lambda c: c[0])
        modes = [c[2].get("mode") for c in changes]
        last_ts, last_node, last_entity = changes[-1]
        if modes[-1] == "delete":
            continue                                                     # the children deleted it themselves: nothing left to remove
        known = all("set" in c[2] for c in changes if c[2].get("mode") in ("create", "edit"))
        merged: Dict[str, Any] = {}
        for _ts_, _n, ent in changes:
            merged.update(ent.get("set") or {})
        if "create" in modes:
            first_create = modes.index("create")
            creator = changes[first_create][1]
            out.append(SetUp(kind, name, "delete", creator.id, creator.title, None, merged if known else None, last_ts))
        else:
            first = changes[0]
            out.append(SetUp(kind, name, "restore", first[1].id, first[1].title, first[2].get("before"), merged if known else None, last_ts))
    return out


def _norm(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


async def assess(user_id: str, items: List[SetUp], last_activity: Dict[str, float]) -> List[SetUp]:
    """Read each thing as it is now: gone (dropped), changed since the children (flag), run since (in use), or older records (unknown)."""
    from sqlalchemy import func, select  # noqa: PLC0415
    from core.agents.registry import subagent_registry  # noqa: PLC0415
    from core.daemons.registry import daemon_registry  # noqa: PLC0415
    from core.db.models import ExecutionMetrics  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.restore.undo import _DAEMON_FIELDS, _SUBAGENT_FIELDS, _row_dict  # noqa: PLC0415
    kept: List[SetUp] = []
    for item in items:
        registry, fields = (daemon_registry, _DAEMON_FIELDS) if item.kind == "daemon" else (subagent_registry, _SUBAGENT_FIELDS)
        row = await registry.get(user_id, item.name)
        if row is None:
            continue                                                     # already gone
        item.current = _row_dict(row, fields)
        if item.set_fields is None:
            item.flag, item.flag_note = "unknown", "An older chat: its records do not say what it set, so it may have been changed since."
        elif any(f in item.current and _norm(item.current[f]) != _norm(v) for f, v in item.set_fields.items()):
            item.flag, item.flag_note = "changed_since", "Changed after the chat set it up; it is never overwritten unless you tick it."
        else:
            since = max(item.touched_at, last_activity.get(item.chat_id, 0.0))
            column = ExecutionMetrics.daemon_name if item.kind == "daemon" else ExecutionMetrics.subagent_name
            async with AsyncSessionLocal() as db:
                ran = (await db.execute(select(func.count()).select_from(ExecutionMetrics).where(
                    ExecutionMetrics.user_id == user_id, column == item.name,
                    ExecutionMetrics.created_at > datetime.fromtimestamp(since, timezone.utc)))).scalar() or 0
            if ran:
                item.flag, item.flag_note = "in_use", f"It ran {ran} time{'s' if ran != 1 else ''} after the chat's last message, so something may rely on it."
        kept.append(item)
    return kept


def _detail(item: SetUp) -> str:
    if item.action == "delete":
        return f"Created by {item.chat_title}"
    words = sorted({_FIELD_WORDS.get(f, f) for f in (item.set_fields or {})})
    what = ", ".join(words) if words else "its settings"
    return f"Changed by {item.chat_title} ({what}); put back as it was"


# ---------------------------------------------------------------------------------------------------------------------
# the plan
# ---------------------------------------------------------------------------------------------------------------------

async def build_plan(user_id: str, asking_conversation_id: str, target_ids: Iterable[str], reason: str = "",
                     nodes: Optional[Dict[str, Node]] = None) -> Dict[str, Any]:
    """
    What removing ``target_ids`` (each with everything below it) would do, for the card. ``asking_conversation_id``: the chat that asks
    (its descendants are the only allowed targets). Raises ValueError naming a target that is not one of its descendants.
    """
    from config.settings import CLEANUP_TRASH_DAYS  # noqa: PLC0415
    from core import scratch  # noqa: PLC0415
    nodes = nodes if nodes is not None else await family(user_id, asking_conversation_id)
    targets = [t for t in dict.fromkeys(target_ids)]
    bad = [t for t in targets if t not in nodes]
    if bad:
        raise ValueError(f"not a chat started from this one (or from its children): {', '.join(bad)}")
    order: List[str] = []
    for t in targets:
        order.extend(c for c in subtree(nodes, t) if c not in order)
    running = await chats_with_a_run_going(order)
    skipped: Set[str] = set()
    for cid in order:
        if cid in running:
            skipped.update(subtree(nodes, cid))
    folders = {pid: await scratch.project_folder_of(user_id, pid) for pid in {nodes[c].project_id for c in order} if pid}
    chats, trash_used = [], 0
    for cid in order:
        n = nodes[cid]
        size, files = await asyncio.to_thread(measure, chat_places(user_id, cid, n.project_id, folders.get(n.project_id)))
        dest = destination(user_id, size, trash_used)
        if cid not in skipped and dest == "trash":
            trash_used += size
        chats.append({"id": cid, "title": n.title, "parent_id": n.parent_id, "parent_title": n.parent_title,
                      "depth": n.depth, "last_activity": _iso(n.last_activity), "bytes": size, "files": files,
                      "destination": "trash" if dest == "trash" else "deleted",
                      "skip": ("running" if cid in skipped else None)})
    removed_ids = [c for c in order if c not in skipped]
    processes = await _running_processes(user_id, removed_ids)
    items = await assess(user_id, await asyncio.to_thread(collect_set_up, user_id, [nodes[c] for c in removed_ids]),
                         {c: nodes[c].last_activity for c in removed_ids})
    set_up = [{"id": i.id, "kind": i.kind, "name": i.name, "action": i.action, "detail": _detail(i), "chat_id": i.chat_id,
               "chat_title": i.chat_title, "default": i.flag is None, "flag": i.flag, "flag_note": i.flag_note} for i in items]
    library = await _library_files(user_id, removed_ids)
    return {
        "reason": (reason or "").strip()[:300],
        "trash_days": CLEANUP_TRASH_DAYS,
        "chats": chats,
        "processes": [{"id": p.id, "command": " ".join(str(c) for c in (p.command or []))[:200], "chat_id": p.conversation_id,
                       "chat_title": nodes[p.conversation_id].title if p.conversation_id in nodes else ""} for p in processes],
        "set_up": set_up,
        "library_files": library,
        "totals": {"chats": len(removed_ids), "bytes": sum(c["bytes"] for c in chats if not c["skip"]),
                   "to_trash": sum(1 for c in chats if not c["skip"] and c["destination"] == "trash"),
                   "deleted": sum(1 for c in chats if not c["skip"] and c["destination"] == "deleted")},
    }


async def _running_processes(user_id: str, conversation_ids: List[str]) -> List[Any]:
    if not conversation_ids:
        return []
    from sqlalchemy import select  # noqa: PLC0415
    from core.db.models import BackgroundProcess  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    async with AsyncSessionLocal() as db:
        return list((await db.execute(select(BackgroundProcess).where(
            BackgroundProcess.user_id == user_id, BackgroundProcess.conversation_id.in_(conversation_ids),
            BackgroundProcess.status == "running"))).scalars().all())


async def _library_files(user_id: str, conversation_ids: List[str]) -> List[Dict[str, Any]]:
    if not conversation_ids:
        return []
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.files.attachment_cleanup import library_files_of  # noqa: PLC0415
    async with AsyncSessionLocal() as db:
        files = await library_files_of(db, user_id, conversation_ids)
    out = []
    for f in files:
        d = f.as_dict()
        out.append({"attachment_id": d.get("attachment_id"), "name": d.get("filename") or d.get("name"), "bytes": d.get("size_bytes"),
                    "chat_id": None, "removable": not f.shared})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# applying the user's answer
# ---------------------------------------------------------------------------------------------------------------------

async def apply(user_id: str, asking_conversation_id: str, plan: Dict[str, Any], *, remove_set_up: Iterable[str] = (),
                keep_chats: Iterable[str] = (), delete_attachment_ids: Iterable[str] = ()) -> Dict[str, Any]:
    """
    Remove what the user agreed to, checking everything again first. Raises ValueError for an id that is not in the plan. Order: running
    processes stopped; what the children set up (only the ticked items); the chats, deepest first; then the library files chosen.
    """
    plan_chats = {c["id"]: c for c in plan.get("chats") or []}
    plan_set_up = {i["id"]: i for i in plan.get("set_up") or []}
    plan_files = {f["attachment_id"]: f for f in plan.get("library_files") or []}
    for wanted, known, what in ((remove_set_up, plan_set_up, "set_up"), (keep_chats, plan_chats, "chat"),
                                (delete_attachment_ids, plan_files, "library file")):
        bad = [w for w in wanted if w not in known]
        if bad:
            raise ValueError(f"not in the plan ({what}): {', '.join(bad)}")
    nodes = await family(user_id, asking_conversation_id)
    keep: Set[str] = set()
    for cid in keep_chats:
        keep.update(subtree(nodes, cid) if cid in nodes else [cid])
    order = [cid for cid in plan_chats if cid in nodes and cid not in keep and not plan_chats[cid].get("skip")]
    running = await chats_with_a_run_going(order)
    now_skipped: Set[str] = set()
    for cid in order:
        if cid in running:
            now_skipped.update(subtree(nodes, cid))
    results: Dict[str, Any] = {"chats": [], "processes": [], "set_up": [], "library_files": {"deleted": 0}}
    for cid, c in plan_chats.items():
        if cid in keep:
            results["chats"].append({"id": cid, "title": c["title"], "outcome": "kept", "why": "you kept it"})
        elif c.get("skip") or cid in now_skipped:
            results["chats"].append({"id": cid, "title": c["title"], "outcome": "skipped", "why": "a run is going there"})
        elif cid not in nodes:
            results["chats"].append({"id": cid, "title": c["title"], "outcome": "skipped", "why": "it is no longer there"})
    removing = [cid for cid in order if cid not in now_skipped]

    # 1. processes of the chats being removed
    from core.shell.executor import ShellExecutor  # noqa: PLC0415
    for p in await _running_processes(user_id, removing):
        try:
            out = await ShellExecutor.stop_background(p.id, user_id)
            results["processes"].append({"id": p.id, "outcome": "stopped" if not (out or {}).get("error") else "already_ended"})
        except Exception:  # noqa: BLE001
            results["processes"].append({"id": p.id, "outcome": "already_ended"})

    # 2. what they set up (only what the user left ticked; read again, and never something changed since the plan was shown)
    wanted = set(remove_set_up)
    for item_id, shown in plan_set_up.items():
        if item_id not in wanted:
            results["set_up"].append({"id": item_id, "name": shown["name"], "outcome": "kept", "why": "you kept it"})
            continue
        results["set_up"].append(await _undo_set_up(user_id, nodes, shown, removing))

    # 3. the chats, deepest first
    trash_used = 0
    for cid in sorted(removing, key=lambda c: -nodes[c].depth):
        res = await _remove_chat(user_id, nodes[cid], trash_used)
        trash_used += res.pop("trash_bytes", 0)
        results["chats"].append(res)

    # 4. the library files chosen (after the chats' links are gone)
    if delete_attachment_ids:
        from core.db.session import AsyncSessionLocal  # noqa: PLC0415
        from core.files.attachment_cleanup import delete_library_files  # noqa: PLC0415
        removable = [a for a in delete_attachment_ids if plan_files.get(a, {}).get("removable")]
        async with AsyncSessionLocal() as db:
            results["library_files"]["deleted"] = await delete_library_files(db, user_id, removable)

    removed = [c["id"] for c in results["chats"] if c["outcome"] in ("trashed", "deleted")]
    if removed:
        await announce_removed(user_id, removed)
    return results


async def _undo_set_up(user_id: str, nodes: Dict[str, Node], shown: Dict[str, Any], removing: List[str]) -> Dict[str, Any]:
    from core.agents.registry import subagent_registry  # noqa: PLC0415
    from core.daemons.registry import daemon_registry  # noqa: PLC0415
    kind, name = shown["kind"], shown["name"]
    registry = daemon_registry if kind == "daemon" else subagent_registry
    # read it again from the records of the chats being removed: the plan may be minutes old
    fresh = [i for i in await assess(user_id, await asyncio.to_thread(collect_set_up, user_id, [nodes[c] for c in removing if c in nodes]),
                                     {c: nodes[c].last_activity for c in removing if c in nodes}) if i.id == shown["id"]]
    if not fresh:
        return {"id": shown["id"], "name": name, "outcome": "skipped", "why": "it is no longer there, or its chat is not being removed"}
    item = fresh[0]
    if item.flag and not shown.get("flag"):
        return {"id": item.id, "name": name, "outcome": "skipped", "why": f"it changed after you saw the card ({item.flag_note})"}
    try:
        if item.action == "delete":
            ok = await registry.delete(user_id, name)
            return {"id": item.id, "name": name, "outcome": "deleted" if ok else "skipped", "why": None if ok else "it was already gone"}
        before = item.before or {}
        fields = set(item.set_fields) if item.set_fields else set(before)
        if fields & _SCHEDULE_GROUP:                               # a schedule is put back whole, never half
            fields |= _SCHEDULE_GROUP
        await registry.upsert(user_id, {"name": name, **{f: before.get(f) for f in sorted(fields) if f in before}})
        return {"id": item.id, "name": name, "outcome": "restored", "why": None}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not undo what a child set up: %s %s", kind, name, exc_info=True)
        return {"id": item.id, "name": name, "outcome": "skipped", "why": f"it could not be changed ({type(exc).__name__})"}


async def _remove_chat(user_id: str, node: Node, trash_used: int) -> Dict[str, Any]:
    """One chat to the trash (restorable, its row included) or, too large for it, deleted outright. Never raises."""
    from core import scratch  # noqa: PLC0415
    from core.db.models import Conversation  # noqa: PLC0415
    from core.db.repository import DBRepo  # noqa: PLC0415
    from core.db.session import AsyncSessionLocal  # noqa: PLC0415
    from core.record import layout  # noqa: PLC0415
    from core.storage import trash  # noqa: PLC0415
    base = {"id": node.id, "title": node.title}
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(Conversation, node.id)
            if row is None or row.user_id != user_id:
                return {**base, "outcome": "skipped", "why": "it is no longer there"}
            snapshot = {"id": row.id, "title": row.title, "project_id": row.project_id, "system_prompt": row.system_prompt,
                        "created_at": row.created_at.isoformat() if row.created_at else None,
                        "updated_at": row.updated_at.isoformat() if row.updated_at else None}
            cards = await snapshot_cards(db, user_id, node.id)
        folder = await scratch.project_folder_of(user_id, node.project_id)
        places = chat_places(user_id, node.id, node.project_id, folder)
        size, files = await asyncio.to_thread(measure, places)
        await asyncio.to_thread(layout.release_conversation, user_id, node.id)
        if destination(user_id, size, trash_used) == "trash":
            entry = await asyncio.to_thread(lambda: trash.add(user_id, "conversation", node.title, places,
                                                              {"conversation": snapshot, "task_cards": cards,
                                                               "reason": "removed by its parent"}, None, None, True))
            try:
                async with AsyncSessionLocal() as db:
                    await DBRepo.delete_conversation_and_children(db, node.id)
            except Exception:  # noqa: BLE001 -- the rows could not go: put the files back so nothing is half done
                logger.warning("Removing a child: its rows could not be removed; its files are put back", exc_info=True)
                await asyncio.to_thread(trash.restore, user_id, entry.id, places_roots(places))
                return {**base, "outcome": "skipped", "why": "it could not be removed"}
            trash.log(user_id, "trashed", "conversation", bytes=size, files=files, note="removed by its parent")
            return {**base, "outcome": "trashed", "why": None, "trash_bytes": size}
        async with AsyncSessionLocal() as db:
            await DBRepo.delete_conversation_and_children(db, node.id)
        for p in places:
            await asyncio.to_thread(trash.remove_path, p)
        return {**base, "outcome": "deleted", "why": "too large for the trash"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Removing a child failed: %s", node.id, exc_info=True)
        return {**base, "outcome": "skipped", "why": f"it could not be removed ({type(exc).__name__})"}


async def snapshot_cards(db, user_id: str, conversation_id: str) -> List[Dict[str, Any]]:
    """The task cards a chat offered (they go with its rows), as plain values, so a restore can put them back."""
    from sqlalchemy import select  # noqa: PLC0415
    from core.db.models import TaskSuggestion  # noqa: PLC0415
    rows = (await db.execute(select(TaskSuggestion).where(TaskSuggestion.user_id == user_id,
                                                          TaskSuggestion.conversation_id == conversation_id))).scalars().all()
    out = []
    for r in rows:
        out.append({c.name: (v.isoformat() if isinstance(v, datetime) else v)
                    for c in TaskSuggestion.__table__.columns for v in [getattr(r, c.name)]})
    return out


async def cards_from_snapshot(db, user_id: str, cards: List[Dict[str, Any]]) -> List[Any]:
    """Rows to add back for the cards of a restored chat: only the user's own, and only those not already there."""
    from core.db.models import TaskSuggestion  # noqa: PLC0415
    names = {c.name for c in TaskSuggestion.__table__.columns}
    dates = {c.name for c in TaskSuggestion.__table__.columns if c.type.python_type is datetime} if names else set()
    out = []
    for card in cards:
        if not isinstance(card, dict) or card.get("user_id") != user_id or not card.get("id"):
            continue
        if await db.get(TaskSuggestion, card["id"]) is not None:
            continue
        values = {k: v for k, v in card.items() if k in names}
        for k in dates:
            if isinstance(values.get(k), str):
                values[k] = datetime.fromisoformat(values[k])
        out.append(TaskSuggestion(**values))
    return out


def places_roots(places: Iterable[pathlib.Path]) -> List[pathlib.Path]:
    return [p.parent for p in places]


async def announce_removed(user_id: str, conversation_ids: List[str]) -> None:
    """``conversations.removed`` on the app-wide feed, so every open window drops them from its list. Never raises."""
    try:
        from core.events_publisher import publish_user_event  # noqa: PLC0415
        n = len(conversation_ids)
        await publish_user_event(user_id, "conversations.removed", "", summary=f"{n} chat{'s' if n != 1 else ''} removed.",
                                 extra={"conversation_ids": list(conversation_ids)})
    except Exception:  # noqa: BLE001
        logger.debug("Could not publish conversations.removed", exc_info=True)


def summary_line(plan: Dict[str, Any], results: Optional[Dict[str, Any]], outcome: str) -> str:
    """"Removed 2 chats and 1 daemon" / "Asked to remove 2 chats (declined)"."""
    def count(n: int, word: str) -> str:
        return f"{n} {word}{'s' if n != 1 else ''}"
    if outcome == "removed" and results:
        chats = sum(1 for c in results.get("chats", []) if c["outcome"] in ("trashed", "deleted"))
        daemons = sum(1 for i in results.get("set_up", []) if i["outcome"] in ("deleted", "restored") and i["id"].startswith("daemon:"))
        agents = sum(1 for i in results.get("set_up", []) if i["outcome"] in ("deleted", "restored") and i["id"].startswith("agent:"))
        parts = [count(chats, "chat")] + ([count(daemons, "daemon")] if daemons else []) + ([count(agents, "agent")] if agents else [])
        return "Removed " + (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0])
    n = (plan.get("totals") or {}).get("chats", 0)
    why = {"declined": "declined", "timed_out": "no answer in time", "cancelled": "stopped"}.get(outcome, outcome)
    return f"Asked to remove {count(n, 'chat')} ({why})"
