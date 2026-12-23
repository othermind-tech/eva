# core/restore/ledger.py
"""
"Already done outside this conversation" (TR-09, decisions 11 and 21 of the TR-07 spec).

A rewind removes the turns of the conversation, but not everything those turns did. An HTTP POST cannot be taken back, a git
commit stays in the repository, a protected file stays as it was written, and a change the owner chose to keep
("Conversation only") is still in place. If the model did not know, it would repeat the action or describe a world that does
not exist. So the actions that survive are carried forward as live ``effect`` records and shown to the model, as one neutral
section of the system prompt, rebuilt on every call (so a summary cannot lose it); it never mentions a rewind.

  collect_carryover(ref, from_seq, keep_changes)   BEFORE the cut: the canon of each effect that must survive
  write_carried(writer, canons)                    AFTER the cut: write them as live records (the cut would take earlier ones)
  ledger_lines(ref) / ledger_section(ref)          what the system prompt shows: newest first, capped, one neutral line each

Lines come from the tool's own template and structured fields only, values cut and quoted (effects.render_line), so a hostile
email subject or URL cannot become an instruction in a trusted position (S-16). The section is capped at ``MAX_LINES`` lines;
older ones fold into "and N earlier actions".

"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from core.record.backend import StreamRef
from core.restore import effects as _effects

logger = logging.getLogger(__name__)

MAX_LINES = 30
MAX_CARRIED = 200

HEADING = "Already done outside this conversation (these actions are not part of the conversation above and were not undone):"


def _date(ts: Any) -> str:
    text = str(ts or "")
    return text[:16].replace("T", " ")


def collect_carryover(ref: StreamRef, from_seq: int, *, keep_changes: bool = False) -> List[Dict[str, Any]]:
    """
    The effects of the turns from ``from_seq`` on that must still be known after those turns are removed.

    keep_changes=False  (the cut also restored the changes): only what the restore cannot or did not put back: external
                        actions, shell commands, calls to tools of unknown effect, entity changes that cannot be undone, and
                        files that were never restorable (protected, too large).
    keep_changes=True   ("Conversation only": nothing was restored): every change that stays in place, listed as it happened.
    """
    out: List[Dict[str, Any]] = []
    for rec in _effects.live_effects(ref, from_seq):
        canon = rec.get("canon") or {}
        kind = canon.get("kind")
        if not kind or not canon.get("line") or canon.get("from_stopped_run"):
            continue            # a stopped run's note: the action's own record is kept beside it, and decides
        carry = canon.get("event") == "carried" or kind in ("external", "unknown", "shell")
        paths = None
        if kind == "entity" and (keep_changes or not canon.get("undoable")):
            carry = True
        if kind == "file":
            if keep_changes:
                carry = True
            else:
                kept = [p for p in (canon.get("paths") or []) if p.get("before") == "no_image"]
                if kept:
                    carry, paths = True, kept
        if not carry:
            continue
        item = {
            "event": "carried", "carried_from": canon.get("carried_from") or rec["id"], "tool": canon.get("tool"),
            "kind": kind, "undoable": False, "line": canon["line"],
            "when": canon.get("when") or rec.get("ts"), "still_in_place": bool(keep_changes and kind in ("file", "entity")
                                                                                   and canon.get("undoable")),
        }
        if paths is not None:
            item["paths"] = paths
            item["line"] = "Changed " + ("a protected file" if len(paths) == 1 else f"{len(paths)} protected files") + " (not restored)"
        out.append(item)
    return out[-MAX_CARRIED:]


async def write_carried(writer, canons: List[Dict[str, Any]]) -> int:
    """Write the carried effects as live records (call after the cut). Best effort per record; returns how many were written."""
    written = 0
    for canon in canons:
        try:
            if await writer.event("effect", canon):
                written += 1
        except Exception:
            logger.warning("Could not carry an effect across a rewind", exc_info=True)
    return written


def ledger_lines(ref: StreamRef, limit: int = MAX_LINES) -> Tuple[List[str], int]:
    """The live carried effects, newest first: (the lines to show, the number of older ones left out)."""
    carried = [r for r in _effects.live_effects(ref) if (r.get("canon") or {}).get("event") == "carried"]
    carried.sort(key=lambda r: r["seq"], reverse=True)
    seen, lines = set(), []
    for rec in carried:
        canon = rec["canon"]
        text = canon["line"] + (" (changes still in place)" if canon.get("still_in_place") else "")
        if canon.get("from_stopped_run"):        # asked for here, in a response whose messages are gone
            text += " (done by a response to this conversation that was then stopped)"
        when = _date(canon.get("when"))
        key = (text, when)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"{text} [{when}]" if when else text)
    shown = lines[:limit]
    return shown, max(0, len(lines) - len(shown))


def ledger_section(ref: StreamRef) -> str:
    """The system-prompt section, or "" when nothing was carried. Never mentions a rewind."""
    try:
        lines, more = ledger_lines(ref)
    except Exception:
        logger.debug("Could not build the ledger", exc_info=True)
        return ""
    if not lines:
        return ""
    body = "\n".join(f"- {line}" for line in lines)
    if more:
        body += f"\n- and {more} earlier action{'s' if more != 1 else ''}"
    return f"{HEADING}\n{body}"
