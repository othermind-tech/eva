# core/record/summarize_from.py
"""
"Summarize from here" (TR-08): replace the turns from a chosen message to the end of the conversation by one summary, to free
room in the context. The turns stay on the record (and in the message list); only what the MODEL reads changes: the records
before the chosen turn stay verbatim, and the summary is read where the range began (history.py, a range compaction).
No file or other change is touched.

An earlier turn already covered by a usual summary cannot be summarised again from here (that summary already stands for it).

"""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.record import history, view
from core.record.backend import StreamRef, get_backend
from core.record.recorder import RecordWriter


class SummarizeError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


async def summarize_from(ref: StreamRef, *, user_id: str, from_message_id: str, session: Dict[str, Any]) -> Dict[str, Any]:
    """Write the range compaction. Returns {summary, covers_from_seq, covers_to_seq, records}. Raises SummarizeError."""
    import asyncio  # noqa: PLC0415
    from core.memory.summarizer import CALLER_TAG, summarise  # noqa: PLC0415
    from core.memory.token_counter import TokenCounter  # noqa: PLC0415
    from core.restore import service  # noqa: PLC0415
    from core.restore.rewind import stop_running_work  # noqa: PLC0415

    start = await asyncio.to_thread(service.turn_start_of, ref, from_message_id)
    if start is None:
        raise SummarizeError("message_not_found", "that message is not in this conversation")
    provider, model = session.get("provider"), session.get("model")
    if not provider or not model:
        raise SummarizeError("no_model", "choose a provider and model first (the summary is written by a model)")
    await stop_running_work(ref.conversation_id)

    compaction, _tail = await asyncio.to_thread(history.load_tail, ref)
    prefix_end = int(((compaction or {}).get("canon") or {}).get("covers_to_seq") or 0)
    if prefix_end >= int(start["seq"]):
        raise SummarizeError("already_summarised", "that part of the conversation is already covered by a summary; choose a later message")
    live = await asyncio.to_thread(view.live_records, ref, resolve=True)
    covered = [r for r in live if r["seq"] >= start["seq"] and r.get("kind") != "compaction"]
    if not covered:
        raise SummarizeError("nothing_to_summarise", "there is nothing from that message on")
    text = await summarise(previous_summary=None, transcript=history.render_for_summary(covered), user_id=user_id,
                           provider=provider, model_name=model, api_key=session.get("api_key"),
                           fallback_chain=session.get("fallback_chain"))
    if not (text or "").strip():
        raise SummarizeError("empty_summary", "the model returned no summary")
    writer = RecordWriter(ref)
    to_seq = int(covered[-1]["seq"])
    covered_messages = sum(1 for r in covered for row in view.rows_for_record(r, ref.conversation_id or "")
                           if row.type not in view.NOTICE_TYPES)
    comp_id = await writer.compaction(summary_text=text, covers_from_seq=int(start["seq"]), covers_to_seq=to_seq,
                                      model_call_id=writer.background_call_ids.get(CALLER_TAG),
                                      token_estimate=TokenCounter.estimate(text, model), mode="range",
                                      extra={"messages_covered": covered_messages})
    comp = await asyncio.to_thread(get_backend().find, ref, comp_id, resolve=True)
    row = view.summary_row(comp, start, ref.conversation_id or "") if comp else None
    return {"summary": text, "covers_from_seq": int(start["seq"]), "covers_to_seq": to_seq, "records": len(covered),
            "from_message_id": start["id"], "row": row, "row_id": comp_id}
