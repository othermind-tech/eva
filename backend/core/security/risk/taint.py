# core/security/risk/taint.py
"""
S-18: a record, per run, of what it has read from outside EVA.

When a tool returns text that somebody else wrote, such as a web page or an external MCP server's answer, instructions planted in
it may steer the model (S-16 measured that a source label alone does not stop a compliant model). EVA cannot read the model's mind,
but it can remember that this run has read such content, and let the risk scorer treat outward-acting calls after that as riskier
(core/security/risk/scorer.py).

Untrusted origins are the ones in ``UNTRUSTED_ORIGINS`` (core/security/provenance.py names the origin of every tool result): the web
and external MCP servers. The user's own documents (RAG), local files, command output and EVA's own memory are not marked: a file the
run downloaded and reads later is therefore a known gap (S-12 lists it).

The record lives on the run's execution object (``untrusted_origins``). A subagent that shares the run's execution shares the record;
a background subagent starts with a copy and gives its record back to its parent when it finishes, so reading a page inside a
subagent taints the parent's next actions too.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any, Dict, Iterable, Optional, Set

from core.security import provenance

logger = logging.getLogger(__name__)

UNTRUSTED_ORIGINS = frozenset({provenance.ORIGIN_WEB, provenance.ORIGIN_MCP})
DOWNLOADED = "downloaded file"          # the origin a command that names or runs a file downloaded earlier carries (core/security/risk/files.py)

# What shell commands downloaded to a file, per conversation, as normalised absolute paths. In the process, bounded, forgotten on restart.
_MAX_CONVERSATIONS = 256
_MAX_PATHS = 200
_DOWNLOADS: "OrderedDict[str, Set[str]]" = OrderedDict()


def origins_of(execution: Any) -> Set[str]:
    """What this run has read from outside EVA (a copy)."""
    return set(getattr(execution, "untrusted_origins", None) or ())


def mark_result(execution: Any, tool_name: str, tool_cls: Any = None) -> None:
    """Call after a tool returned successfully: the run is tainted when the result came from an untrusted origin."""
    if execution is None:
        return
    try:
        origin = provenance.origin_for_tool(tool_name, tool_cls)
    except Exception:  # noqa: BLE001
        return
    if origin in UNTRUSTED_ORIGINS:
        bucket = getattr(execution, "untrusted_origins", None)
        if bucket is None:
            bucket = set()
            try:
                execution.untrusted_origins = bucket
            except Exception:  # noqa: BLE001
                return
        if origin not in bucket:
            bucket.add(origin)
            logger.info("Run tainted by untrusted content", extra={"origin": origin, "tool_name": tool_name})


def inherit(parent: Any, child: Any) -> None:
    """A child execution starts with what its parent has read."""
    _merge(child, origins_of(parent))


def merge_back(parent: Any, child: Any) -> None:
    """A finished child gives what it read to its parent."""
    _merge(parent, origins_of(child))


def _merge(target: Any, origins: Iterable[str]) -> None:
    origins = set(origins)
    if not origins or target is None:
        return
    bucket = getattr(target, "untrusted_origins", None)
    if bucket is None:
        try:
            target.untrusted_origins = set(origins)
        except Exception:  # noqa: BLE001
            pass
        return
    bucket |= origins


def remember_downloads(conversation_id: Optional[str], paths: Iterable[str]) -> None:
    """Remember files a command downloaded, so a later command that uses one counts as acting on outside content."""
    if not conversation_id:
        return
    bucket = _DOWNLOADS.pop(conversation_id, set())
    bucket |= set(paths)
    while len(bucket) > _MAX_PATHS:
        bucket.pop()
    _DOWNLOADS[conversation_id] = bucket
    while len(_DOWNLOADS) > _MAX_CONVERSATIONS:
        _DOWNLOADS.popitem(last=False)


def downloaded_paths(conversation_id: Optional[str]) -> Set[str]:
    return set(_DOWNLOADS.get(conversation_id or "", ()))
