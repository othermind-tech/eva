# core/restore/effects.py
"""
Effects (TR-09): what a tool call changed, declared by the tool and written to the conversation record.

  * ``check_declaration(tool_cls)`` is the registry check: a tool whose authority is not READ_ONLY must declare its effects
    (``ToolBase.effects``); registration fails otherwise, and a test enforces it for every registered tool.
  * ``render_line`` builds the neutral line a rewind dialog and the "Already done outside this conversation" section show
    for an action. Lines come from the tool's own template and its structured arguments only; every value is cleaned and cut
    to about 80 characters and quoted (S-16: it is data, and the system prompt is a trusted position).
  * ``record_effect`` writes the ``effect`` record (best effort: a failure is logged and never blocks the tool).

"""

from __future__ import annotations

import logging
import re
import string
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

EFFECT_KINDS = ("file", "entity", "external", "shell", "none", "unknown")
MAX_VALUE_CHARS = 80


class EffectDeclarationError(ValueError):
    """A tool that changes state did not say what it changes (or said it wrongly)."""


def declared(tool_cls) -> tuple:
    return tuple(getattr(tool_cls, "effects", ()) or ())


def check_declaration(tool_cls, *, name: Optional[str] = None) -> None:
    """
    Raise EffectDeclarationError when ``tool_cls`` cannot be rewound or listed. Called at registration (both decorators).
    READ_ONLY tools need nothing. Everything else needs at least one kind, valid kinds, and what the kind needs.
    """
    from core.tools.base import ToolAuthority  # noqa: PLC0415 (base imports nothing from here)
    label = name or getattr(tool_cls, "name", "") or tool_cls.__name__
    authority = getattr(tool_cls, "authority", ToolAuthority.READ_ONLY)
    kinds = declared(tool_cls)
    if authority == ToolAuthority.READ_ONLY:
        return
    if not kinds:
        raise EffectDeclarationError(
            f"tool '{label}' changes state (authority {getattr(authority, 'value', authority)}) but declares no effects; "
            "set ToolBase.effects to what it changes: file, entity, external, shell, none or unknown")
    bad = [k for k in kinds if k not in EFFECT_KINDS]
    if bad:
        raise EffectDeclarationError(f"tool '{label}' declares unknown effect kind(s) {bad}; allowed: {EFFECT_KINDS}")
    if "file" in kinds and not getattr(tool_cls, "effect_path_args", ()) and \
            getattr(tool_cls, "effect_paths").__func__ is _base_effect_paths():
        raise EffectDeclarationError(
            f"tool '{label}' declares a 'file' effect but names no effect_path_args and does not override effect_paths()")
    needs_line = [k for k in kinds if k in ("external", "unknown", "entity", "shell")]
    if needs_line and not getattr(tool_cls, "effect_line", None):
        raise EffectDeclarationError(
            f"tool '{label}' declares effects {needs_line} but no effect_line (the neutral sentence the rewind dialog shows)")


def _base_effect_paths():
    from core.tools.base import ToolBase  # noqa: PLC0415
    return ToolBase.effect_paths.__func__


# -- lines ----------------------------------------------------------------------

_WS = re.compile(r"\s+")


def clean_value(value: Any, limit: int = MAX_VALUE_CHARS) -> str:
    """One value for a line: a single line of text, no control characters, cut to ``limit`` characters, in double quotes."""
    text = "" if value is None else str(value)
    text = "".join(ch for ch in text if ch.isprintable() or ch in "\t\n")
    text = _WS.sub(" ", text).strip().replace('"', "'")
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return f'"{text}"'


def render_line(template: Optional[str], arguments: Optional[Dict[str, Any]], *, tool_name: str = "") -> str:
    """Fill a tool's ``effect_line`` from its arguments. A field the arguments lack reads as "?"; nothing else is read."""
    args = arguments or {}
    if not template:
        return f"Called {tool_name}" if tool_name else "A change was made"
    out: List[str] = []
    for literal, field, _spec, _conv in string.Formatter().parse(template):
        out.append(literal)
        if field:
            value = args.get(field.split(".")[0].split("[")[0])
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v) for v in value[:5])
            out.append(clean_value(value) if value not in (None, "") else "?")
    return "".join(out)


# -- the record ---------------------------------------------------------------------

async def record_effect(execution, canon: Dict[str, Any]) -> Optional[str]:
    """Write an ``effect`` record for the running execution's conversation. Best effort; returns the record id."""
    try:
        from core.record.context import writer_for  # noqa: PLC0415
        user_id = getattr(execution, "user_id", None)
        conversation_id = getattr(execution, "conversation_id", None)
        if not user_id or not conversation_id:
            return None
        writer = writer_for(user_id, conversation_id)
        payload = {"execution_id": getattr(execution, "execution_id", None), **canon}
        return await writer.event("effect", payload)
    except Exception:
        logger.debug("Could not record an effect", exc_info=True)
        return None


def live_effects(ref, from_seq: Optional[int] = None) -> List[Dict[str, Any]]:
    """The live ``effect`` records of a conversation, oldest first (optionally only those at or after ``from_seq``)."""
    from core.record import view  # noqa: PLC0415
    out = []
    for rec in view.live_records(ref, resolve=True):
        if rec.get("kind") != "effect":
            continue
        if from_seq is not None and rec["seq"] < from_seq:
            continue
        out.append(rec)
    return out


def summarise_lines(effects: Iterable[Dict[str, Any]]) -> List[str]:
    """Lines for a list of effect records, MCP-style unknown tools folded into one line per tool with a count."""
    lines: List[str] = []
    unknown: Dict[str, int] = {}
    for rec in effects:
        canon = rec.get("canon") or {}
        if canon.get("kind") == "unknown":
            unknown[canon.get("tool") or "?"] = unknown.get(canon.get("tool") or "?", 0) + 1
            continue
        line = canon.get("line")
        if line:
            lines.append(line)
    for tool, count in unknown.items():
        lines.append(f"Called the external tool {clean_value(tool)}" + (f" ({count} times)" if count > 1 else ""))
    return lines
