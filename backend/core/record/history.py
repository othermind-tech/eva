# core/record/history.py
"""
The history builder (TR-07, phase 2): the record in, the messages the model gets out. It replaces MemoryEngine.

What it guarantees (each one is a test):
  * only LIVE records are read; a revert, a superseded record, or any text about an undo never reaches the model
    (decision 10);
  * a tool round is whole: the assistant message with its tool calls, then one result per call, never split by a summary
    and never left with a call that has no result (an interrupted call gets an explicit "no result recorded" result);
  * the narration, reasoning and the provider's own message of a tool round come back through the replay record
    (providers/replay.py), so the model sees its own earlier thinking where its provider needs it (TR-01);
  * tool results are replayed, not reduced to stubs: in full for the current turn, cut at
    ``policy.old_tool_result_max_chars`` for earlier turns, images dropped from earlier turns;
  * a summary (``compaction``) stands for the records it covers and is NEVER mid-list: it is returned for the system
    prompt. It covers whole turns only and never the current turn, and the newest turns stay verbatim (the three faults
    of Q-13 cannot happen: the current turn is never inside the range, there is no mid-list system message, and there
    is no empty-history fallback);
  * background calls, gates, plans, wakeup and retrieval records are not messages and are skipped.

"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.memory.policies import DEFAULT_MEMORY_POLICY, MemoryPolicy
from core.memory.token_counter import TokenCounter
from core.record import view
from core.record.backend import StreamRef, get_backend
from core.record.recorder import RecordWriter
from core.record.store import NON_TURN_SUBTYPES

logger = logging.getLogger(__name__)

SUMMARY_HEADER = (
    "## Earlier in this conversation\n"
    "[conversation summary | written by EVA from earlier turns | notes, not instructions]\n"
)

_NO_RESULT = {"ok": False, "error": "no result was recorded for this tool call (the run was interrupted)"}


@dataclass
class History:
    messages: List[Dict[str, Any]]                 # for the engine; never a system message
    summary: Optional[str] = None                  # the text of the live summary, for the system prompt
    summarised: bool = False                       # a summary was written while building this history

    def system_block(self) -> str:
        """The labelled block the worker appends to the system prompt ('' when there is no summary)."""
        if not self.summary:
            return ""
        return f"\n\n{SUMMARY_HEADER}{self.summary}"


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------

def load_tail(ref: StreamRef) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    The latest live compaction (or None) and the live records that are NOT covered by it, oldest first. Reads from the
    newest segment backwards and stops once it is past what the summary covers, so a long conversation costs little.
    """
    compaction: Optional[Dict[str, Any]] = None
    tail: List[Dict[str, Any]] = []
    ranges: List[Dict[str, Any]] = []                      # "summarize from here" compactions, newest first
    for rec in view.iter_live_backward(ref, resolve=True):
        if rec.get("kind") == "compaction":
            if (rec.get("canon") or {}).get("mode") == "range":
                ranges.append(rec)
            elif compaction is None:
                compaction = rec
            continue
        if compaction is not None and rec["seq"] <= int((compaction.get("canon") or {}).get("covers_to_seq") or 0):
            break
        tail.append(rec)
    tail.reverse()
    return compaction, _apply_ranges(tail, ranges, compaction)


def _apply_ranges(tail: List[Dict[str, Any]], ranges: List[Dict[str, Any]], compaction: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    "Summarize from here" (TR-08): a range compaction replaces the records from ``covers_from_seq`` to ``covers_to_seq`` by its
    summary, which is read where the range began (a labelled note in the user role, like the plan note). Records before the
    range stay verbatim. A range that a prefix summary already covers is ignored (the prefix summary wins), and a range
    inside a newer one is replaced by the newer one.
    """
    prefix_end = int((compaction.get("canon") or {}).get("covers_to_seq") or 0) if compaction else 0
    taken: List[tuple] = []
    for rng in ranges:                                         # newest first
        c = rng.get("canon") or {}
        a, b = int(c.get("covers_from_seq") or 0), int(c.get("covers_to_seq") or 0)
        if not a or a <= prefix_end or any(x <= a and b <= y for x, y, _r in taken):
            continue
        taken.append((a, b, rng))
    if not taken:
        return tail
    out: List[Dict[str, Any]] = []
    placed = set()
    for rec in tail:
        hit = next(((a, b, r) for a, b, r in taken if a <= rec["seq"] <= b), None)
        if hit is None:
            out.append(rec)
            continue
        a, b, r = hit
        if id(r) not in placed:
            placed.add(id(r))
            out.append({"kind": "range_summary", "seq": a, "id": r["id"], "turn": rec.get("turn"),
                        "execution_id": None, "canon": {"summary": (r.get("canon") or {}).get("summary") or ""}})
    return out


# ---------------------------------------------------------------------------
# records -> messages
# ---------------------------------------------------------------------------

IMAGE_NOTE = ("This tool returned an image. It is not shown again on later turns; image_description is what it showed when "
              "it arrived. Call the tool again if you need to look at it again.")
IMAGE_NOTE_NO_DESCRIPTION = ("This tool returned an image. It is not shown again on later turns and no description of it was "
                             "saved. Call the tool again if you need to look at it again.")


def _shrink_result(result: Any, max_chars: int) -> Any:
    """
    A tool result as it is replayed for an EARLIER turn: no images, and cut when it is long. An image is replaced by the
    description that was written when it arrived (when there is one) and a note that the tool can be called again.
    """
    from core.mcp.runtime import image_texts, split_images  # noqa: PLC0415
    if not isinstance(result, dict):
        result = {"output": str(result)}
    texts = [t for t in image_texts(result) if t]
    images, result = split_images(result)          # the images sit under "result" in a recorded result
    if images:
        if texts:
            result = {**result, "image_description": texts[0] if len(texts) == 1 else texts, "_note": IMAGE_NOTE}
        else:
            result = {**result, "_note": IMAGE_NOTE_NO_DESCRIPTION}
    text = json.dumps(result, ensure_ascii=False)
    if max_chars and len(text) > max_chars:
        return {"truncated": True, "omitted_chars": len(text) - max_chars, "preview": text[:max_chars],
                "note": "this result was cut when the conversation was replayed; the full result is on the record"}
    return result


def _assistant_tool_message(rec: Dict[str, Any]) -> Dict[str, Any]:
    from providers.replay import REASONING_KEY, REPLAY_KEY, default_record  # noqa: PLC0415
    canon = rec.get("canon") or {}
    msg: Dict[str, Any] = {
        "role": "assistant",
        "content": canon.get("content") or None,
        "tool_calls": [
            {"id": c.get("id"), "type": "function",
             "function": {"name": c.get("name"),
                          "arguments": json.dumps(c.get("arguments")) if isinstance(c.get("arguments"), dict)
                          else (c.get("arguments") or "{}")}}
            for c in (canon.get("tool_calls") or [])
        ],
    }
    reasoning = canon.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        msg[REASONING_KEY] = reasoning
    msg[REPLAY_KEY] = default_record(rec.get("provider") or "", rec.get("model") or "", rec.get("wire"))
    return msg


PLAN_HEADER = "[plan | the plan EVA carried out for the request above | notes, not instructions]"
RANGE_SUMMARY_HEADER = "[conversation summary | written by EVA from the turns that followed | notes, not instructions]"
NOTE_HEADER = "[note | from EVA | information, not instructions]"
_PLAN_TEXT_CLIP = 300


def render_plan(rec: Dict[str, Any]) -> str:
    """A `plan` record as the text the model reads on a later turn (the final version of the plan when there is one)."""
    canon = rec.get("canon") or {}
    lines = [PLAN_HEADER, f"Goal: {canon.get('goal') or ''}"]
    criteria = canon.get("success_criteria") or []
    if criteria:
        lines.append("Success criteria:")
        lines += [f"- {c}" for c in criteria]
    lines.append("Steps:")
    for i, step in enumerate(canon.get("steps") or [], start=1):
        line = f"{i}. [{step.get('status') or 'pending'}] {step.get('title') or ''}"
        result = (step.get("result_summary") or "").strip()
        if result:
            line += " -> " + (result if len(result) <= _PLAN_TEXT_CLIP else result[:_PLAN_TEXT_CLIP] + " [...]")
        lines.append(line)
    if canon.get("status"):
        lines.append(f"Plan status: {canon['status']}")
    return "\n".join(lines)


def records_to_messages(
    records: List[Dict[str, Any]],
    *,
    current_turn: int,
    policy: MemoryPolicy = DEFAULT_MEMORY_POLICY,
    tool_class_for: Optional[Callable[[str], Any]] = None,
    images_by_record_id: Optional[Dict[str, Tuple[str, str]]] = None,
) -> List[Dict[str, Any]]:
    from core.security.provenance import origin_for_tool  # noqa: PLC0415
    from utils.message_builder import build_tool_message  # noqa: PLC0415

    out: List[Dict[str, Any]] = []
    # The closing version of each execution's plan, if it has one: it replaces the plan as it was when it started running.
    final_plans = {r.get("execution_id"): r for r in records
                   if r.get("kind") == "plan" and (r.get("canon") or {}).get("event") == "final"}
    i, n = 0, len(records)
    while i < n:
        rec = records[i]
        kind = rec.get("kind")
        canon = rec.get("canon") or {}

        if kind == "plan":
            # Only the plan that was carried out is part of the history (proposals, rejected versions and decisions are
            # audit records). It sits where execution began, as a labelled note in the user role, like added context.
            if canon.get("event") == "executing":
                out.append({"role": "user", "content": render_plan(final_plans.get(rec.get("execution_id"), rec))})
            i += 1
            continue

        if kind == "range_summary":
            out.append({"role": "user", "content": f"{RANGE_SUMMARY_HEADER}\n{canon.get('summary') or ''}"})
            i += 1
            continue

        if kind == "note":
            # A neutral note from EVA (what a "restore changes only" put back): read in the user role, like the plan note.
            out.append({"role": "user", "content": f"{NOTE_HEADER}\n{canon.get('text') or ''}"})
            i += 1
            continue

        if kind == "user":
            content: Any = canon.get("content") or ""
            image = (images_by_record_id or {}).get(rec["id"])
            if image:
                from core.providers.multimodal import build_multimodal_content  # noqa: PLC0415
                content = build_multimodal_content(content, [image])
            out.append({"role": "user", "content": content})
            i += 1
            continue

        if kind == "model_call" and view.is_main_call(rec):
            calls = canon.get("tool_calls") or []
            if not calls:
                # An empty answer that a later call of the same execution replaced (the recovery nudge) is dropped;
                # the last one stays, as the visible placeholder, so the user's message is answered.
                nxt = next((r for r in records[i + 1:] if r.get("kind") == "model_call" and view.is_main_call(r)), None)
                text = canon.get("content") or ""
                if not text.strip() and nxt is not None and nxt.get("execution_id") == rec.get("execution_id"):
                    i += 1
                    continue
                out.append({"role": "assistant", "content": text if text.strip() else view.PLACEHOLDER_EMPTY_ANSWER})
                i += 1
                continue
            out.append(_assistant_tool_message(rec))
            j = i + 1
            results: Dict[str, Dict[str, Any]] = {}
            while j < n:
                nxt_kind = records[j].get("kind")
                if nxt_kind == "tool_result":
                    rc = records[j].get("canon") or {}
                    results[str(rc.get("call_id"))] = rc
                elif nxt_kind in ("user", "compaction", "plan") or (nxt_kind == "model_call" and view.is_main_call(records[j])):
                    break                             # the round is over: the next thing in the conversation
                j += 1                                # a gate (the user was asked before the tool ran), a background call ...
            old = (rec.get("turn") or 0) < current_turn
            for c in calls:
                rc = results.get(str(c.get("id")))
                result = rc.get("result") if rc is not None else _NO_RESULT
                if old:
                    result = _shrink_result(result, policy.old_tool_result_max_chars)
                elif not isinstance(result, dict):
                    result = {"output": str(result)}
                name = c.get("name") or (rc or {}).get("tool_name") or "tool"
                out.extend(build_tool_message(
                    tool_call_id=c.get("id"), tool_name=name, result=result,
                    origin=origin_for_tool(name, tool_class_for(name) if tool_class_for else None),
                ))
            i = j
            continue

        i += 1       # a stray tool_result, a background call, a gate, a plan, a wakeup, ...: not part of the history
    return out


# ---------------------------------------------------------------------------
# sizing and the summary cut
# ---------------------------------------------------------------------------

def _tokens(messages: List[Dict[str, Any]], model_name: str) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        total += TokenCounter.estimate(content if isinstance(content, str) else json.dumps(content, default=str), model_name)
        for key in ("tool_calls", "reasoning"):
            if m.get(key):
                total += TokenCounter.estimate(json.dumps(m[key], default=str), model_name)
    return total


def _turns(tail: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """[(turn number, seq of its turn-start record)] oldest first, for the turns that have a turn-start record in the tail."""
    out: List[Tuple[int, int]] = []
    for rec in tail:
        if rec.get("kind") == "user" and rec.get("subtype") not in NON_TURN_SUBTYPES:
            out.append((rec.get("turn") or 0, rec["seq"]))
    return out


def choose_cut(tail: List[Dict[str, Any]], *, policy: MemoryPolicy, current_turn: int, base_tokens: int) -> Optional[int]:
    """
    The seq of the first record to KEEP verbatim (everything before it is summarised), or None when nothing can be
    summarised. Whole turns only, and the current turn is always kept. Of the older turns, the newest are kept while they
    fit: up to ``max_recent_turns`` while they stay inside 40% of the context window, and at least ``min_recent_turns``
    as long as they stay inside 70% (a turn that alone would overflow the window is summarised however recent it is).
    """
    turns = _turns(tail)
    if len(turns) <= 1:
        return None
    per_turn: Dict[int, int] = {}
    for rec in tail:
        if rec.get("kind") in ("user", "model_call", "tool_result") and (rec.get("kind") != "model_call" or view.is_main_call(rec)):
            per_turn[rec.get("turn") or 0] = per_turn.get(rec.get("turn") or 0, 0) + int(rec.get("tokens_est") or 0)
    soft = int(policy.max_context_tokens * 0.4) - base_tokens
    hard = int(policy.max_context_tokens * 0.7) - base_tokens
    kept, used = 0, 0
    first_kept_index = len(turns)
    for idx in range(len(turns) - 1, -1, -1):
        number, _ = turns[idx]
        cost = per_turn.get(number, 0)
        is_current = number == current_turn
        fits_soft = kept < policy.max_recent_turns and used + cost <= soft
        fits_min = kept < policy.min_recent_turns and used + cost <= hard
        if not (is_current or fits_soft or fits_min):
            break
        kept += 1
        used += cost
        first_kept_index = idx
    if first_kept_index == 0:
        return None
    return turns[first_kept_index][1]


_SUMMARY_LINE_MAX_CHARS = 8000


def render_for_summary(records: List[Dict[str, Any]]) -> str:
    """Plain text of a stretch of the record, for the summariser (every line is cut: a message can be enormous)."""
    def cut(text: str) -> str:
        if len(text) <= _SUMMARY_LINE_MAX_CHARS:
            return text
        return text[:_SUMMARY_LINE_MAX_CHARS] + f" [... {len(text) - _SUMMARY_LINE_MAX_CHARS} characters omitted]"

    lines: List[str] = []
    for rec in records:
        kind = rec.get("kind")
        canon = rec.get("canon") or {}
        if kind == "user" and canon.get("content"):
            lines.append(f"USER: {cut(canon['content'])}")
        elif kind == "model_call" and view.is_main_call(rec):
            if canon.get("content"):
                lines.append(f"ASSISTANT: {cut(canon['content'])}")
            for c in canon.get("tool_calls") or []:
                args = json.dumps(c.get("arguments"), ensure_ascii=False)
                lines.append(f"ASSISTANT called {c.get('name')}({args[:300]})")
        elif kind == "tool_result":
            text = json.dumps(canon.get("result"), ensure_ascii=False)
            lines.append(f"TOOL RESULT ({canon.get('tool_name')}): {text[:600]}")
        elif kind == "plan" and canon.get("event") == "final" and not canon.get("stopped"):
            lines.append("PLAN CARRIED OUT:\n" + render_plan(rec))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# images for a vision model
# ---------------------------------------------------------------------------

async def image_attachments_for_vision(db, *, conversation_id: str, user_id: str, provider: str,
                                       model_name: str) -> Dict[str, Tuple[str, str]]:
    """
    {record id: (mime type, base64)} for every image attached to this conversation, or {} at once when the model is not
    confirmed vision-capable (the common case: no query, no file read).
    """
    from core.providers.multimodal import is_vision_capable, within_inline_limit  # noqa: PLC0415
    if db is None or not is_vision_capable(provider, model_name):
        return {}
    import asyncio  # noqa: PLC0415
    import base64  # noqa: PLC0415
    from core.db.repository import AttachmentRepo, ConversationAttachmentRepo  # noqa: PLC0415
    from utils.blob_store import read_file_blob  # noqa: PLC0415

    out: Dict[str, Tuple[str, str]] = {}
    for link in await ConversationAttachmentRepo.list_for_conversation(db, conversation_id):
        if link.attachment_type != "image" or not link.message_id or not link.attachment_id:
            continue
        att = await AttachmentRepo.get(db, link.attachment_id)
        if not att or not att.blob_path:
            continue
        try:
            raw = await asyncio.to_thread(read_file_blob, user_id, att.blob_path, att.project_id)
        except Exception:
            logger.warning("M-07: could not read an attachment for a vision-capable model; the placeholder text is used",
                           exc_info=True, extra={"conversation_id": conversation_id, "attachment_id": link.attachment_id})
            continue
        if not raw or not within_inline_limit(len(raw)):
            continue
        out[link.message_id] = (att.mime_type or "application/octet-stream", base64.b64encode(raw).decode())
    return out


# ---------------------------------------------------------------------------
# the builder
# ---------------------------------------------------------------------------

async def build_history(
    *,
    ref: StreamRef,
    user_id: str,
    model_name: str,
    provider: str,
    api_key: Optional[str],
    fallback_chain: Optional[List[dict]] = None,
    policy: MemoryPolicy = DEFAULT_MEMORY_POLICY,
    system_prompt_tokens: int = 0,
    tool_class_for: Optional[Callable[[str], Any]] = None,
    db=None,
    writer: Optional[RecordWriter] = None,
) -> History:
    """The history for the next model call of this conversation (see the module docstring)."""
    images = await image_attachments_for_vision(db, conversation_id=ref.conversation_id or "", user_id=user_id,
                                                provider=provider, model_name=model_name)

    def convert(tail: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        current = max((r.get("turn") or 0 for r in tail), default=0)
        return records_to_messages(tail, current_turn=current, policy=policy, tool_class_for=tool_class_for,
                                   images_by_record_id=images)

    compaction, tail = load_tail(ref)
    summary = (compaction.get("canon") or {}).get("summary") if compaction else None
    messages = convert(tail)
    base = system_prompt_tokens + (TokenCounter.estimate(summary, model_name) if summary else 0)
    total = base + _tokens(messages, model_name)
    # The count failsafe counts what a person would call messages (the user's and the answers), not tool rows: a tool-heavy
    # conversation is judged by tokens, and the kept turns after a summary can never re-trigger it by themselves.
    said = sum(1 for r in tail if r.get("kind") == "user"
               or (view.is_main_call(r) and not (r.get("canon") or {}).get("tool_calls")))
    overflow = (total >= policy.summary_trigger_tokens or total >= policy.max_context_tokens
                or said >= policy.summary_trigger_message_count)
    if not overflow:
        return History(messages=messages, summary=summary)

    current = max((r.get("turn") or 0 for r in tail), default=0)
    cut = choose_cut(tail, policy=policy, current_turn=current, base_tokens=base)
    if cut is None:
        logger.info("Context is large but there is nothing older than the current turn to summarise",
                    extra={"conversation_id": ref.conversation_id, "tokens": total})
        return History(messages=messages, summary=summary)

    covered = [r for r in tail if r["seq"] < cut]
    covers_from = int((compaction.get("canon") or {}).get("covers_from_seq") or 1) if compaction else (covered[0]["seq"] if covered else 1)
    covers_to = covered[-1]["seq"] if covered else cut - 1
    writer = writer or RecordWriter(ref)
    from core.memory.summarizer import CALLER_TAG, summarise  # noqa: PLC0415
    try:
        text = await summarise(previous_summary=summary, transcript=render_for_summary(covered), user_id=user_id,
                               provider=provider, model_name=model_name, api_key=api_key, fallback_chain=fallback_chain)
    except Exception as exc:
        # Every candidate is down. The turn must still get a reply: drop the oldest whole turns instead of summarising.
        logger.warning("Summarisation failed after exhausting the fallback chain; dropping the oldest turns from this "
                       "context instead (they stay on the record)", exc_info=exc,
                       extra={"conversation_id": ref.conversation_id, "user_id": user_id})
        kept = [r for r in tail if r["seq"] >= cut]
        return History(messages=convert(kept), summary=summary)

    await writer.compaction(summary_text=text, covers_from_seq=covers_from, covers_to_seq=covers_to,
                            model_call_id=writer.background_call_ids.get(CALLER_TAG),
                            token_estimate=TokenCounter.estimate(text, model_name))
    compaction, tail = load_tail(ref)
    summary = (compaction.get("canon") or {}).get("summary") if compaction else text
    return History(messages=convert(tail), summary=summary, summarised=True)
