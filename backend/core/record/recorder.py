# core/record/recorder.py
"""
RecordWriter: what the rest of EVA calls to put a conversation (or a daemon run, or a subagent's lane) on the record.

The record is the ONLY transcript (decision 8 of the TR-07 spec): the id of a record is the id of the message it becomes,
and a failure to write the transcript itself (the user's message, a model call, tool results) is raised, so the turn
fails loudly instead of losing history. Side records that only audit (gates, plans, wakeups, background calls) are
best-effort: a failure is logged and the turn goes on.

The engine talks to a writer through two duck-typed methods, ``model_call(info)`` and ``tool_results(calls, results)``.

"""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
from typing import Any, Dict, List, Optional, Sequence

from core.record.backend import FileBackend, StreamRef, get_backend

logger = logging.getLogger(__name__)

KINDS = ("user", "model_call", "tool_result", "compaction", "plan", "wakeup", "retrieval", "gate", "effect", "error", "revert", "note", "delegation", "tasks")


class RecordWriteError(RuntimeError):
    """The transcript could not be written. The turn must not go on as if it had been."""


def _est_tokens(*parts: Any) -> int:
    total = 0
    for part in parts:
        if part is None:
            continue
        total += len(part) if isinstance(part, str) else len(json.dumps(part, default=str, ensure_ascii=False))
    return max(1, total // 4) if total else 0


def _jsonable(value: Any) -> Any:
    """Plain JSON data (tool arguments and results can hold anything)."""
    try:
        return json.loads(json.dumps(value, default=str, ensure_ascii=False))
    except (TypeError, ValueError):
        return str(value)


class RecordWriter:
    def __init__(self, ref: StreamRef, *, execution_id: Optional[str] = None, lane: Optional[str] = None):
        self.ref = ref
        self.user_id = ref.user_id
        self.conversation_id = ref.conversation_id
        self.execution_id = execution_id
        self.lane = lane
        self.first_tool_round_id: Optional[str] = None      # the first model call of this execution that used tools
        self.last_background_call_id: Optional[str] = None
        self.background_call_ids: Dict[str, str] = {}       # purpose -> id of its latest background call
        self.last_model_call_id: Optional[str] = None

    # -- construction -------------------------------------------------------
    @classmethod
    def for_conversation(cls, user_id: str, conversation_id: str, project_id: Optional[str] = None,
                         execution_id: Optional[str] = None) -> "RecordWriter":
        return cls(StreamRef.conversation(user_id, conversation_id, project_id), execution_id=execution_id)

    @classmethod
    def for_daemon_run(cls, user_id: str, daemon_id: str, run_id: str, execution_id: Optional[str] = None) -> "RecordWriter":
        return cls(StreamRef.daemon_run(user_id, daemon_id, run_id), execution_id=execution_id or run_id)

    def lane_writer(self, lane_id: str, execution_id: Optional[str] = None) -> "RecordWriter":
        """A writer for a subagent's work: its own stream and sequence under this writer's stream."""
        return RecordWriter(self.ref.lane(lane_id), execution_id=execution_id or self.execution_id, lane=lane_id)

    # -- basics -------------------------------------------------------------
    @property
    def backend(self):
        return get_backend()

    @property
    def folder(self) -> pathlib.Path:
        """The folder of this stream (file backend only; tests and tools that look at the files use it)."""
        backend = self.backend
        if not isinstance(backend, FileBackend):
            raise RuntimeError("this backend has no folders")
        return backend.folder(self.ref)

    def _base(self, kind: str, **fields: Any) -> Dict[str, Any]:
        rec: Dict[str, Any] = {"kind": kind, "execution_id": self.execution_id}
        if self.lane:
            rec["lane"] = self.lane
        rec.update({k: v for k, v in fields.items() if v is not None})
        return rec

    async def append(self, records: Sequence[Dict[str, Any]], *, sync: bool = False) -> List[Dict[str, Any]]:
        """Write a batch. Raises RecordWriteError when the transcript cannot be written."""
        if not records:
            return []
        try:
            return await asyncio.to_thread(self.backend.append, self.ref, list(records), sync=sync)
        except Exception as exc:
            logger.error("Could not write to the conversation record", exc_info=True,
                         extra={"conversation_id": self.conversation_id, "user_id": self.user_id})
            raise RecordWriteError(f"the conversation record could not be written: {exc}") from exc

    async def _best_effort(self, records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """For audit-only records: a failure is logged and the turn goes on."""
        try:
            return await self.append(records)
        except RecordWriteError:
            return []

    # -- the user's message ---------------------------------------------------
    async def user_message(self, content: str, *, attachments: Optional[List[Any]] = None,
                           subtype: Optional[str] = None, message: Optional[Dict[str, Any]] = None) -> str:
        """
        subtype: None (the user typed it), "wakeup" (a scheduled resume), "attachment_context" (added context), "chat_message" /
        "chat_message_wake" (P-30: from a parent or a child). message (P-30): that message's details for the reader (how it arrived, from
        whom); the model reads only ``content``.
        """
        canon: Dict[str, Any] = {"content": content}
        if attachments:
            canon["attachments"] = _jsonable(attachments)
        if message:
            canon["message"] = _jsonable(message)
        stored = await self.append([self._base("user", canon=canon, subtype=subtype, tokens_est=_est_tokens(content))],
                                   sync=True)
        return stored[0]["id"]

    # -- the main model --------------------------------------------------------
    async def model_call(self, info: Dict[str, Any]) -> str:
        """
        One model call of the agent loop: what it said, what it reasoned, the tool calls it made, its usage and the
        provider's own message (``wire``). Returns its id. The last call of a turn (no tool calls) is synced to disk.
        """
        text = info.get("text") or None
        reasoning = info.get("reasoning") or None
        tool_calls = [
            {"id": tc.get("id"), "name": tc.get("name"), "arguments": _jsonable(tc.get("arguments"))}
            for tc in (info.get("tool_calls") or [])
        ]
        canon: Dict[str, Any] = {"content": text, "reasoning": reasoning, "tool_calls": tool_calls or None,
                                 "usage": info.get("usage") or None,
                                 "finish": "tool_calls" if tool_calls else (info.get("finish") or "stop")}
        rec = self._base(
            "model_call", step=info.get("step"), provider=info.get("provider"), model=info.get("model"),
            purpose=info.get("purpose"),
            canon={k: v for k, v in canon.items() if v is not None},
            wire=_jsonable(info.get("wire")) if info.get("wire") is not None else None,
            tokens_est=_est_tokens(text, reasoning, tool_calls),
        )
        stored = await self.append([rec], sync=not tool_calls)
        self.last_model_call_id = stored[0]["id"]
        if tool_calls and self.first_tool_round_id is None and not info.get("purpose"):
            self.first_tool_round_id = self.last_model_call_id
        return self.last_model_call_id

    async def tool_results(self, tool_calls: Sequence[Any], results: Sequence[Any]) -> List[str]:
        """The results of one tool round. ``results`` is the engine's list of (tool call, payload). Returns their ids."""
        records = []
        for tc, payload in results:
            result = payload if isinstance(payload, dict) else {"output": str(payload)}
            records.append(self._base(
                "tool_result",
                canon={"call_id": getattr(tc, "call_id", None), "tool_name": getattr(tc, "tool_name", None),
                       "arguments": _jsonable(getattr(tc, "arguments", None)), "result": _jsonable(result)},
                tokens_est=_est_tokens(result),
            ))
        return [r["id"] for r in await self.append(records)]

    # -- background model calls ------------------------------------------------
    async def background_call(self, *, purpose: str, provider: Optional[str], model: Optional[str],
                              text: Optional[str], input_chars: int = 0, error: Optional[str] = None) -> Optional[str]:
        """A model call made on the side (summary, title, memory, project update). Never replayed to the main model."""
        canon: Dict[str, Any] = {"content": text, "input_chars": input_chars}
        if error:
            canon["error"] = error
        stored = await self._best_effort([self._base(
            "model_call", purpose=purpose or "background", provider=provider, model=model,
            canon={k: v for k, v in canon.items() if v is not None}, tokens_est=_est_tokens(text),
        )])
        self.last_background_call_id = stored[0]["id"] if stored else None
        if self.last_background_call_id:
            self.background_call_ids[purpose or "background"] = self.last_background_call_id
        return self.last_background_call_id

    # -- everything else -------------------------------------------------------
    async def compaction(self, *, summary_text: str, covers_from_seq: int, covers_to_seq: int,
                         model_call_id: Optional[str] = None, token_estimate: Optional[int] = None,
                         mode: Optional[str] = None, extra: Optional[Dict[str, Any]] = None) -> str:
        """
        A summary that stands for the records from ``covers_from_seq`` to ``covers_to_seq``. Raises on failure.
        ``mode`` "range" is "summarize from here" (TR-08): earlier records stay verbatim and the summary is read where the range
        began; no mode is the usual summary of everything up to ``covers_to_seq``.
        """
        canon = {"summary": summary_text, "covers_from_seq": covers_from_seq, "covers_to_seq": covers_to_seq,
                 "model_call_id": model_call_id, "mode": mode, **(extra or {})}
        stored = await self.append([self._base(
            "compaction", canon={k: v for k, v in canon.items() if v is not None},
            tokens_est=token_estimate or _est_tokens(summary_text),
        )], sync=True)
        return stored[0]["id"]

    async def event(self, kind: str, canon: Dict[str, Any], *, step: Optional[int] = None) -> Optional[str]:
        """gate, plan, wakeup, retrieval, effect, error: side records (best effort). The reader shows plans, gate decisions and errors."""
        if kind not in KINDS:
            raise ValueError(f"unknown record kind: {kind}")
        stored = await self._best_effort([self._base(kind, canon=_jsonable(canon), step=step)])
        record_id = stored[0]["id"] if stored else None
        if record_id and kind == "plan" and (canon or {}).get("event") == "executing" and self.first_tool_round_id is None:
            # A plan that starts running is the first record of this execution's work: a cancelled run takes it back
            # together with its tool rounds, so the model is never left reading a plan that did not happen.
            self.first_tool_round_id = record_id
        return record_id

    async def revert(self, *, from_seq: int, to_seq: int, reason: str, from_record_id: Optional[str] = None,
                     extra: Optional[Dict[str, Any]] = None) -> str:
        """Supersede the records from ``from_seq`` to ``to_seq``. ``extra`` is audit data kept on the revert (a rewind's mode and restore id). Raises on failure."""
        canon: Dict[str, Any] = {"supersedes": [from_seq, to_seq], "reason": reason, "from_record_id": from_record_id}
        if extra:
            canon.update(_jsonable(extra))
        stored = await self.append([self._base("revert", canon=canon)], sync=True)
        return stored[0]["id"]

    async def note(self, text: str) -> Optional[str]:
        """
        A neutral note the model reads on later turns (TR-08: what a "restore changes only" put back). It is a record of its
        own, not a message: the message list does not show it. Best effort.
        """
        stored = await self._best_effort([self._base("note", canon={"text": str(text)[:4000]})])
        return stored[0]["id"] if stored else None

    # -- reading ---------------------------------------------------------------
    def records(self, *, resolve: bool = True) -> List[Dict[str, Any]]:
        return list(self.backend.iter_records(self.ref, resolve=resolve))
