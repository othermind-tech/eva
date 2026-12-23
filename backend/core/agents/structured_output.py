# core/agents/structured_output.py
"""
A helper's answer checked against a JSON Schema (A-07, 2026-12-09): delegate_to_agent(output_schema=...).

How others do it: CrewAI tasks can require their output to match a Pydantic model; the OpenAI Agents SDK has an ``output_type`` on an agent;
LangGraph shares a typed state between steps. EVA keeps it on the delegation's result: the helper is told to end its answer with one JSON
object matching the schema; EVA finds it, checks it (``jsonschema``) and, when it does not match, asks the helper again with the errors
(DELEGATE_OUTPUT_SCHEMA_RETRIES). Large content still goes by file (the helper's scratch); the object can name the file's path.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

_BLOCK = re.compile(r"```(?:json)?\s*\n(.*?)```", re.S)
NL = "\n"


def schema_problem(schema: Any) -> Optional[str]:
    """Why ``schema`` cannot be used, or None."""
    import config.settings as s  # noqa: PLC0415
    if not isinstance(schema, dict) or not schema:
        return 'output_schema must be a JSON Schema object (e.g. {"type": "object", "properties": {...}, "required": [...]})'
    if len(json.dumps(schema)) > s.DELEGATE_OUTPUT_SCHEMA_MAX_CHARS:
        return f"output_schema is larger than {s.DELEGATE_OUTPUT_SCHEMA_MAX_CHARS} characters; keep it to the fields you need"
    try:
        from jsonschema import Draft202012Validator  # noqa: PLC0415
        Draft202012Validator.check_schema(schema)
    except Exception as exc:  # noqa: BLE001
        return f"output_schema is not a valid JSON Schema: {str(exc).splitlines()[0][:300]}"
    return None


def instruction(schema: Dict[str, Any]) -> str:
    """What the helper is told, after its task."""
    return (NL + NL + "Answer format: end your answer with exactly one JSON object, in a ```json block, that matches this JSON Schema. "
            "Put long content in a file in your scratch folder and give its path in the object instead." + NL + "```json" + NL
            + json.dumps(schema, indent=1) + NL + "```")


def extract(text: str) -> Tuple[Optional[Any], Optional[str]]:
    """The JSON object at the end of an answer: the last ```json block, else the whole text, else the last {...}. (value, problem)."""
    text = text or ""
    candidates: List[str] = [m.group(1) for m in _BLOCK.finditer(text)][::-1] + [text.strip()]
    last_close = text.rfind("}")
    if last_close > -1:
        start = text.rfind(NL + "{", 0, last_close)
        first = (start + 1) if start > -1 else text.find("{")
        if first > -1:
            candidates.append(text[first: last_close + 1])
    for c in candidates:
        try:
            return json.loads(c), None
        except (ValueError, TypeError):
            continue
    return None, "the answer did not end with a JSON object (in a ```json block)"


def check(value: Any, schema: Dict[str, Any]) -> List[str]:
    """Where the value does not match the schema (at most 5 messages); [] when it matches."""
    from jsonschema import Draft202012Validator  # noqa: PLC0415
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: [str(p) for p in e.absolute_path])
    out = []
    for e in errors[:5]:
        where = "/".join(str(p) for p in e.absolute_path) or "(top level)"
        out.append(f"{where}: {e.message[:200]}")
    return out


def correction(previous: str, problems: List[str]) -> str:
    """The task for another attempt: what was wrong, and the previous answer (cut)."""
    return ("Your previous answer did not match the required JSON Schema:" + NL + "- " + (NL + "- ").join(problems)
            + NL + NL + "Your previous answer (cut to its end):" + NL + (previous or "")[-3000:]
            + NL + NL + "Give the corrected answer. End it with one JSON object in a ```json block that matches the schema.")
