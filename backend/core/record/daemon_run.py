# core/record/daemon_run.py
"""
What one daemon run did, read back from the run's record (GET /daemons/{name}/runs/last).

A daemon run is its own small stream in the record store (``{user}/daemons/{daemon}/runs/{run}/``): the trigger, each model call,
each tool call with its result, gates, errors and, for a script run, a note with the exit code and what the script printed. This
module turns it into a short, bounded list of steps for a screen.

Bounded and careful, like the conversation tools (core/record/lookup.py, which it reuses): every text is clipped, the whole answer
has a size cap and says when it was cut, a tool result that touched a protected (secret-like) file is left out, and managed
credentials are masked again. Synchronous (callers use ``asyncio.to_thread``).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from core.record.backend import StreamRef, get_backend
from core.record.lookup import _clip, _mask, _touches_protected

MAX_TEXT_CHARS = 2000        # one text of one step
MAX_ARGS_CHARS = 400         # one tool call's arguments
MAX_TOTAL_CHARS = 24000      # the whole answer
MAX_STEPS = 200


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return str(value)


def _step(rec: Dict[str, Any], user_patterns: Sequence[str]) -> Optional[Dict[str, Any]]:
    kind = rec.get("kind")
    canon = rec.get("canon") or {}
    base = {"seq": rec.get("seq"), "at": rec.get("ts")}
    if kind == "user":
        text, _ = _clip(_mask(str(canon.get("content") or "")), MAX_TEXT_CHARS)
        return {**base, "type": "trigger", "text": text}
    if kind == "model_call":
        calls = []
        for call in canon.get("tool_calls") or []:
            args, _ = _clip(_mask(_as_text(call.get("arguments"))), MAX_ARGS_CHARS)
            calls.append({"tool": call.get("name"), "arguments": args})
        text, _ = _clip(_mask(str(canon.get("content") or "")), MAX_TEXT_CHARS)
        usage = canon.get("usage") or {}
        return {**base, "type": "model", "step": rec.get("step"), "model": rec.get("model"), "text": text, "tool_calls": calls,
                "tokens": {"prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens")}}
    if kind == "tool_result":
        args = canon.get("arguments")
        if _touches_protected(args, user_patterns):
            return {**base, "type": "tool", "tool": canon.get("tool_name"), "ok": None,
                    "result": "(output left out: the call touched a protected, secret-like file)"}
        result = canon.get("result")
        ok = result.get("ok") if isinstance(result, dict) and "ok" in result else None
        text, _ = _clip(_mask(_as_text(result)), MAX_TEXT_CHARS)
        arg_text, _ = _clip(_mask(_as_text(args)), MAX_ARGS_CHARS)
        return {**base, "type": "tool", "tool": canon.get("tool_name"), "arguments": arg_text, "ok": ok, "result": text}
    if kind == "note":
        text, _ = _clip(_mask(str(canon.get("text") or "")), MAX_TEXT_CHARS)
        return {**base, "type": "note", "text": text}
    if kind == "error":
        text, _ = _clip(_mask(str(canon.get("message") or canon.get("error") or _as_text(canon))), MAX_TEXT_CHARS)
        return {**base, "type": "error", "text": text}
    if kind == "gate":
        keep = {k: canon.get(k) for k in ("event", "tool_name", "scope", "approved", "timed_out", "cancelled", "note") if k in canon}
        return {**base, "type": "approval", **keep}
    if kind == "tasks":
        return {**base, "type": "tasks", "agent": canon.get("agent"), "parent_call_id": canon.get("parent_call_id"),
                "source": canon.get("source"), "final": bool(canon.get("final")), "tasks": canon.get("tasks") or []}
    return None


def describe(user_id: str, daemon_id: str, run_id: str, user_patterns: Sequence[str] = ()) -> Dict[str, Any]:
    """{record_available, steps, truncated, records_total} for one run. A run whose record is gone (pruned, never written) has none."""
    return describe_ref(StreamRef.daemon_run(user_id, daemon_id, run_id), user_patterns)


def describe_ref(ref: StreamRef, user_patterns: Sequence[str] = ()) -> Dict[str, Any]:
    """The same for any stream of the record: a daemon run, or a subagent's lane (core/record/delegations.py)."""
    backend = get_backend()
    if not backend.exists(ref):
        return {"record_available": False, "steps": [], "truncated": False, "records_total": 0}
    records = list(backend.iter_records(ref, resolve=True))
    steps: List[Dict[str, Any]] = []
    used = 0
    truncated = False
    for rec in records:
        step = _step(rec, user_patterns)
        if step is None:
            continue
        size = len(json.dumps(step, ensure_ascii=False, default=str))
        if len(steps) >= MAX_STEPS or used + size > MAX_TOTAL_CHARS:
            truncated = True
            break
        steps.append(step)
        used += size
    return {"record_available": True, "steps": steps, "truncated": truncated, "records_total": len(records)}
