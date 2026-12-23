# core/security/known_secrets.py
"""
Keep EVA-managed credentials out of what EVA stores and summarises (S-13, narrowed 2026-11-18).

EVA reads credentials from the OS credential store: provider API keys, the token-signing key, and the secrets
behind MCP server settings. A value it has read can end up somewhere it should not be kept: a provider's error
message echoed into a log, a tool result that printed a config, a summary built from either. This module keeps a
process-memory set of the values EVA has actually read or stored, and masks them wherever the storage and
summarising layers write text.

What it deliberately does NOT do:
  * It does not look at what users type. A secret a user pastes into a chat is theirs to manage (the model's
    preamble tells them not to), and no pattern matching is done, so nothing is guessed.
  * It does not touch what the model sees during a run; it protects the records (the database, the logs, the
    journal) and the background summariser, memory and project-updater calls.
  * It never writes a value anywhere: the set lives in memory only, and the masking marker carries a NAME
    (``***REDACTED:provider:groq***``), never a value.

Precision rules: exact substring match only, values shorter than MIN_SECRET_LENGTH are ignored (a short value
would corrupt ordinary text), the longest value is matched first, and a value with a scheme prefix
("Bearer abc...") is registered both whole and without the prefix, since a log line often carries only the token.

"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, Optional, Pattern

MIN_SECRET_LENGTH = 8
_SCHEME_PREFIXES = ("Bearer ", "Basic ", "Token ")

_lock = threading.Lock()
_secrets: Dict[str, str] = {}          # value -> name
_pattern: Optional[Pattern[str]] = None


def _rebuild_locked() -> None:
    global _pattern
    if not _secrets:
        _pattern = None
        return
    # longest first, so a value that contains a shorter registered value is masked as one piece
    ordered = sorted(_secrets, key=len, reverse=True)
    _pattern = re.compile("|".join(re.escape(v) for v in ordered))


def register(name: str, value: Any) -> None:
    """Remember a credential EVA has just read or stored. Cheap when the value is already known."""
    if not isinstance(value, str):
        return
    candidates = [value.strip()]
    for prefix in _SCHEME_PREFIXES:
        if candidates[0].startswith(prefix):
            candidates.append(candidates[0][len(prefix):].strip())
    changed = False
    for candidate in candidates:
        if len(candidate) < MIN_SECRET_LENGTH or "\n" in candidate or "\r" in candidate:
            continue
        if _secrets.get(candidate) == name:
            continue
        with _lock:
            if _secrets.get(candidate) != name:
                _secrets[candidate] = name
                changed = True
    if changed:
        with _lock:
            _rebuild_locked()


def forget(value: Any) -> None:
    """Stop masking a value (a credential that was deleted). Rarely needed: a deleted key may still sit in old logs."""
    if not isinstance(value, str):
        return
    with _lock:
        removed = False
        for candidate in [value.strip()] + [value.strip()[len(p):].strip() for p in _SCHEME_PREFIXES if value.strip().startswith(p)]:
            removed = _secrets.pop(candidate, None) is not None or removed
        if removed:
            _rebuild_locked()


def has_secrets() -> bool:
    return _pattern is not None


def registered_names() -> list:
    """The names (never the values) of what is being masked."""
    with _lock:
        return sorted(set(_secrets.values()))


def reset_for_tests() -> None:
    with _lock:
        _secrets.clear()
        _rebuild_locked()


def mask_text(text: Any) -> Any:
    """`text` with every known credential replaced by ``***REDACTED:<name>***``; other types come back unchanged."""
    pattern = _pattern
    if pattern is None or not isinstance(text, str) or len(text) < MIN_SECRET_LENGTH:
        return text
    names = _secrets
    return pattern.sub(lambda m: f"***REDACTED:{names.get(m.group(0), 'secret')}***", text)


def mask_obj(obj: Any) -> Any:
    """
    Mask every string inside a dict / list / tuple / string. Returns the SAME object when nothing needed masking
    (so a caller can tell nothing changed), and a new one otherwise; the input is never modified.
    """
    if _pattern is None:
        return obj
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        changed, out = False, {}
        for k, v in obj.items():
            nv = mask_obj(v)
            changed = changed or nv is not v
            out[k] = nv
        return out if changed else obj
    if isinstance(obj, list):
        items = [mask_obj(v) for v in obj]
        return items if any(a is not b for a, b in zip(items, obj)) else obj
    if isinstance(obj, tuple):
        items = tuple(mask_obj(v) for v in obj)
        return items if any(a is not b for a, b in zip(items, obj)) else obj
    return obj
