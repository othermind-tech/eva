"""
Reading the arguments of a model's tool call.

Providers send them as a JSON string the model wrote, and a model can write it badly (an unquoted command, a call cut
off at the token limit). That is a mistake the model can correct, so it is never raised: the call is handed to the
agent loop flagged, which answers it with a failed tool result (core/agent_engine.py). Nothing is repaired or guessed.
"""

import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.types import ToolCallChunk

# How much of a rejected argument string is kept, to show the model what it sent.
QUOTED_ARGUMENT_CHARS = 300

# The finish / stop reasons that mean the reply was cut off before the model finished writing it.
_CUT_OFF_REASONS = frozenset({"length", "max_tokens", "incomplete"})


def parse_tool_arguments(raw_args: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    """
    ``(arguments, error)``. ``error`` is None for usable arguments; otherwise it says what is wrong and ``arguments``
    is empty. No arguments at all (None, a blank string, ``null``, ``[]``) is a call without arguments, not an error.
    """
    if raw_args is None:
        return {}, None
    if isinstance(raw_args, dict):
        return raw_args, None
    if not isinstance(raw_args, str):
        return {}, f"they were of type {type(raw_args).__name__}, not a JSON object"
    if not raw_args.strip():
        return {}, None
    try:
        parsed = json.loads(raw_args)
    except (ValueError, RecursionError) as exc:
        return {}, f"they are not valid JSON ({exc})"
    if parsed is None or parsed == []:
        return {}, None
    if not isinstance(parsed, dict):
        return {}, "they are valid JSON but not a JSON object"
    return parsed, None


def is_cut_off(finish_reason: Optional[str]) -> bool:
    """True when the reply ended because it reached the output limit."""
    return finish_reason in _CUT_OFF_REASONS


def build_tool_call(call_id: str, tool_name: str, raw_args: Any,
                    finish_reason: Optional[str] = None) -> ToolCallChunk:
    """
    The chunk for one tool call as a provider sent it. ``finish_reason`` is given only for the call the reply may
    have been cut off in (the last one): there, arguments that never arrived are a failure, not "no arguments",
    so the tool is not run with its defaults.
    """
    arguments, error = parse_tool_arguments(raw_args)
    cut_off = is_cut_off(finish_reason)
    if error is None and cut_off and (raw_args is None or (isinstance(raw_args, str) and not raw_args.strip())):
        error = "they are missing or incomplete"
    if error is None:
        return ToolCallChunk(call_id=call_id, tool_name=tool_name, arguments=arguments)
    if cut_off:
        error += "; your reply was cut off at the output token limit, so send a shorter call"
    sent = str(raw_args or "")
    return ToolCallChunk(call_id=call_id, tool_name=tool_name, arguments={}, argument_error=error,
                         raw_arguments=sent[:QUOTED_ARGUMENT_CHARS] if sent.strip() else "")


def build_tool_calls(calls: Sequence[Tuple[str, str, Any]],
                     finish_reason: Optional[str] = None) -> List[ToolCallChunk]:
    """
    The chunks for the ``(call_id, tool_name, raw_arguments)`` calls of one reply, in order. Every handler that reads
    argument strings builds its tool calls here. Only the last call can be the one the output limit cut.
    """
    last = len(calls) - 1
    return [build_tool_call(call_id, name, raw, finish_reason if i == last else None)
            for i, (call_id, name, raw) in enumerate(calls)]


def history_arguments(raw_args: Any) -> str:
    """
    The argument string to send back to a provider as part of the conversation. A call that could not be read goes back
    as ``{}``: some providers refuse a history that holds invalid JSON, and the model is shown what it sent in the
    tool result instead.
    """
    arguments, _ = parse_tool_arguments(raw_args)
    return raw_args if arguments and isinstance(raw_args, str) else "{}"
