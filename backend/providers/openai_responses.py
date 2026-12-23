# providers/openai_responses.py
"""
TR-03: the pure parts of the OpenAI handler's move from chat completions to the Responses API.

Why the move: OpenAI recommends the Responses API for new work, and its newest models are designed around it (their reasoning items
and tool calls travel as typed "items"). EVA keeps its own record of a conversation, so the handler is STATELESS towards OpenAI
(``store=False``) and hands back, on the next step, exactly the items the model produced. This module holds what can be written and
tested without a network or an account:

  * ``convert_messages``: EVA's chat-style history  ->  Responses ``input`` items
  * ``convert_tools``: chat-style function tools  ->  Responses function tools (strict mode OFF: EVA's tool schemas are not strict)
  * ``output_to_wire`` / ``replayable_items``: the model's output items, kept verbatim as the replay record, and what is safe to send
    back
  * ``usage_view``: Responses usage  ->  the OpenAI-shaped usage object EVA's accounting reads

The facts used (OpenAI Responses API reference):
  * input items: messages ``{"role", "content"}`` (content a string or typed parts), ``{"type": "function_call", "call_id", "name",
    "arguments"}`` and ``{"type": "function_call_output", "call_id", "output"}``; a model's own output items (``reasoning``,
    ``message``, ``function_call``) may be sent back as they came;
  * with ``store=False`` a reasoning item can only be replayed together with its ``encrypted_content`` (request it with
    ``include=["reasoning.encrypted_content"]``), and a reasoning item must stay with the output item that followed it;
  * function tools are strict by default in this API (a schema must then list every property and forbid extras), so EVA sends
    ``strict: false``;
  * usage is ``input_tokens``, ``output_tokens``, ``input_tokens_details.cached_tokens``, ``output_tokens_details.reasoning_tokens``.

NOT verified against the live API (no OpenAI key was available when this was written): see tests/test_openai_responses_unit.py for
what is pinned and for what a live run has to confirm.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

# Private keys of EVA's history that must never reach a provider (providers/replay.py owns them).
_REPLAY_KEY = "_replay"
_REASONING_KEY = "reasoning"


def _text_of(content: Any) -> str:
    """The plain text of a chat-style content value (a string, or a list of typed parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part.get("type") in (None, "text", "input_text", "output_text"):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False, default=str)
    return str(content)


def _image_parts(content: Any) -> List[Dict[str, Any]]:
    """Responses ``input_image`` parts for the image parts of a chat-style content list."""
    out: List[Dict[str, Any]] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                image = part.get("image_url")
                url = image.get("url") if isinstance(image, dict) else image
                if isinstance(url, str) and url:
                    detail = image.get("detail") if isinstance(image, dict) else None
                    out.append({"type": "input_image", "image_url": url, "detail": detail or "auto"})
    return out


def _user_content(content: Any) -> Any:
    """A user (or system) message's content as Responses input: a string, or typed parts when it carries images."""
    images = _image_parts(content)
    if not images:
        return _text_of(content)
    parts: List[Dict[str, Any]] = []
    text = _text_of(content)
    if text:
        parts.append({"type": "input_text", "text": text})
    parts.extend(images)
    return parts


def _tool_output(content: Any) -> str:
    """A tool result as the string a ``function_call_output`` carries."""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    text = _text_of(content)
    return text if text else json.dumps(content, ensure_ascii=False, default=str)


def _arguments_string(arguments: Any) -> str:
    if isinstance(arguments, str):
        return arguments or "{}"
    if arguments is None:
        return "{}"
    return json.dumps(arguments, ensure_ascii=False, default=str)


def replayable_items(output: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    The model's output items as they can be sent back on the next step (a deep copy; the record is never changed).

    With ``store=False`` OpenAI cannot look an item up by id, so a ``reasoning`` item is only usable with its
    ``encrypted_content``. When ANY reasoning item lacks it (the include was not honoured, or the record came from a call made
    without it), all reasoning items are dropped and the remaining items lose their ids: an item that keeps an id which points at
    a dropped reasoning item is rejected ("provided without its required reasoning item").
    """
    items = copy.deepcopy([i for i in output if isinstance(i, dict)])
    reasoning = [i for i in items if i.get("type") == "reasoning"]
    if any(not i.get("encrypted_content") for i in reasoning):
        items = [i for i in items if i.get("type") != "reasoning"]
        for item in items:
            item.pop("id", None)
    return items


def without_reasoning(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``input`` items with every reasoning item removed and the ids of the items that remain dropped (see ``replayable_items``)."""
    out = []
    for item in items:
        if isinstance(item, dict) and item.get("type") == "reasoning":
            continue
        if isinstance(item, dict) and "id" in item:
            item = {k: v for k, v in item.items() if k != "id"}
        out.append(item)
    return out


def _wire_output(msg: Dict[str, Any], model: str) -> Optional[List[Dict[str, Any]]]:
    """The recorded output items of an assistant message, when this same provider and model made it."""
    record = msg.get(_REPLAY_KEY)
    if not isinstance(record, dict) or record.get("provider") != "openai":
        return None
    if record.get("model") and model and record.get("model") != model:
        return None                       # another model's reasoning items are not valid for this one
    wire = record.get("wire")
    output = wire.get("output") if isinstance(wire, dict) else None
    return output if isinstance(output, list) and output else None


def convert_messages(messages: List[Dict[str, Any]], *, model: str = "") -> List[Dict[str, Any]]:
    """
    EVA's chat-style history  ->  Responses ``input`` items. Builds every item from known fields only, so a private key of the
    history (``_replay``, ``reasoning``) can never reach OpenAI. Never changes the caller's list or dicts.
    """
    items: List[Dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")

        if role in ("system", "developer"):
            text = _text_of(msg.get("content"))
            if text:
                items.append({"role": "system", "content": text})

        elif role == "user":
            content = _user_content(msg.get("content"))
            if content:
                items.append({"role": "user", "content": content})

        elif role == "assistant":
            wire = _wire_output(msg, model)
            if wire is not None:
                items.extend(replayable_items(wire))
                continue
            text = _text_of(msg.get("content"))
            if text:
                items.append({"role": "assistant", "content": text})
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                name = fn.get("name") or call.get("name")
                if not name:
                    continue
                items.append({
                    "type": "function_call",
                    "call_id": call.get("id") or call.get("call_id") or "",
                    "name": name,
                    "arguments": _arguments_string(fn.get("arguments", call.get("arguments"))),
                })

        elif role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": msg.get("tool_call_id") or "",
                "output": _tool_output(msg.get("content")),
            })
            images = _image_parts(msg.get("content"))
            if images:    # a function_call_output carries text; an image a tool returned goes in as a user message that follows
                items.append({"role": "user", "content": images})
    return items


def convert_tools(provider_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Chat-style function tools ({"type": "function", "function": {name, description, parameters}})  ->  Responses function tools.
    ``strict`` is sent as false on purpose: in this API it defaults to true, and EVA's schemas are not strict-compatible.
    """
    out: List[Dict[str, Any]] = []
    for tool in provider_tools or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if tool.get("type") == "function" else None
        if isinstance(fn, dict):
            out.append({
                "type": "function",
                "name": fn.get("name"),
                "description": fn.get("description") or "",
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
                "strict": False,
            })
        elif tool.get("type") == "function" and tool.get("name"):          # already in the Responses shape
            out.append({**tool, "strict": tool.get("strict", False)})
        else:
            out.append(tool)                                                 # a built-in tool: passed through unchanged
    return out


def output_to_wire(output: Any) -> List[Dict[str, Any]]:
    """The SDK's output items as plain JSON dicts (the replay record). Items that carry no value are left out."""
    wire: List[Dict[str, Any]] = []
    for item in output or []:
        if isinstance(item, dict):
            wire.append(copy.deepcopy(item))
        elif hasattr(item, "model_dump"):
            wire.append(item.model_dump(mode="json", exclude_none=True))
    return wire


def usage_view(usage: Any) -> Optional[Any]:
    """Responses usage  ->  the chat-shaped usage object ``providers.usage.make_usage_chunk`` reads. None when there is none."""
    if usage is None:
        return None

    def get(obj: Any, name: str) -> Any:
        if obj is None:
            return None
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    prompt = get(usage, "input_tokens") or 0
    completion = get(usage, "output_tokens") or 0
    total = get(usage, "total_tokens") or (prompt + completion)
    return SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        prompt_tokens_details=SimpleNamespace(cached_tokens=get(get(usage, "input_tokens_details"), "cached_tokens")),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=get(get(usage, "output_tokens_details"), "reasoning_tokens")),
    )


def summarise_output(output: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    What a finished response holds, in EVA's terms: ``text`` (the assistant message text, refusals included), ``reasoning`` (the
    reasoning summary text), and ``calls`` (the function calls, in order: call_id, name, arguments as a string).
    """
    text_parts: List[str] = []
    reasoning_parts: List[str] = []
    calls: List[Dict[str, str]] = []
    for item in output or []:
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text" and part.get("text"):
                    text_parts.append(part["text"])
                elif part.get("type") == "refusal" and part.get("refusal"):
                    text_parts.append(part["refusal"])
        elif kind == "reasoning":
            for part in item.get("summary") or []:
                if part.get("text"):
                    reasoning_parts.append(part["text"])
            for part in item.get("content") or []:
                if part.get("text"):
                    reasoning_parts.append(part["text"])
        elif kind == "function_call":
            calls.append({"id": item.get("call_id") or item.get("id") or "", "name": item.get("name") or "",
                          "arguments": item.get("arguments") or ""})
    return {"text": "".join(text_parts), "reasoning": "\n\n".join(reasoning_parts), "calls": calls}
