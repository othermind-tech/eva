# observability/run_fingerprint.py
"""
P-07: what one run was made of, as a few short fields on the ``execution.started`` log line.

Not a way to re-run a run (a model's output is not repeatable, and EVA does not try). It answers "why did the same question behave
differently on Tuesday?": which provider, model and reasoning level, which version of EVA, and whether the system prompt, the memory
block, the skills block, the tool manifest or the tool list had changed since another run. Hashes only: no prompt or memory text ever
reaches a log, and a hash says that two runs differ, not how.

The temperature and the output-token limit are not here on purpose: EVA does not set them for the main model (the provider's own
defaults apply), so there is nothing to record.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from config.settings import EVA_VERSION

logger = logging.getLogger(__name__)

_HASH_CHARS = 12      # 48 bits: enough to tell two prompts apart in a log, short enough to read


def sha12(text: Optional[str]) -> str:
    """A short hash of a text, for telling versions apart. Empty/None hashes to the empty string."""
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:_HASH_CHARS]


def block_hashes(blocks: Mapping[str, Optional[str]]) -> Dict[str, str]:
    """name -> hash for every block that has text; a block that was not part of the prompt is left out."""
    return {name: h for name, text in blocks.items() if (h := sha12(text))}


# The hashes of one execution's prompt blocks, from where the prompt is assembled to where the run starts (the assembled string has no
# seams to hash). Taken once; bounded, so an execution that never reaches the second step cannot make it grow.
_pending: Dict[str, Any] = {}
_PENDING_MAX = 256


def remember_blocks(execution_id: str, blocks: Mapping[str, Optional[str]], volatile: Iterable[str] = ()) -> None:
    """
    Hash the blocks of this execution's system prompt and keep the hashes for ``take_blocks``, together with the parts of the prompt that
    change every minute (the date and time block): those are left out of the prompt's own hash, or it would differ on every run.
    """
    if len(_pending) >= _PENDING_MAX:
        _pending.pop(next(iter(_pending)), None)             # the oldest
    _pending[execution_id] = (block_hashes(blocks), [v for v in volatile if v])


def take_blocks(execution_id: str) -> Tuple[Dict[str, str], List[str]]:
    """(the block hashes, the volatile texts) kept for this execution (once), or ({}, [])."""
    return _pending.pop(execution_id, ({}, []))


def build_fingerprint(
    *,
    provider: Optional[str],
    model: Optional[str],
    reasoning: Any,
    execution_mode: Optional[str],
    fallback_count: int,
    system_prompt: Optional[str],
    blocks: Optional[Mapping[str, str]] = None,
    volatile: Iterable[str] = (),
    tool_names: Iterable[str] = (),
) -> Dict[str, Any]:
    """
    The fields for one run. ``blocks`` are already hashes (see ``block_hashes``). Never raises: a field that cannot be worked out is
    left out, because a log line must not cost a run.
    """
    try:
        names = sorted({str(n) for n in tool_names})
        stable = system_prompt or ""
        for part in volatile:                      # what changes every minute is not part of "did the prompt change"
            stable = stable.replace(part, "")
        fp: Dict[str, Any] = {
            "app_version": EVA_VERSION,
            "provider": provider or None,
            "model": model or None,
            "reasoning": str(reasoning) if reasoning else "off",
            "mode": execution_mode or None,
            "fallbacks": int(fallback_count or 0),
            "prompt_chars": len(stable),
            "prompt_sha": sha12(stable),
            "tools_count": len(names),
            "tools_sha": sha12(",".join(names)),
        }
        for name, h in (blocks or {}).items():
            if h:
                fp[f"{name}_sha"] = h
        return {k: v for k, v in fp.items() if v is not None}
    except Exception:  # noqa: BLE001 -- observability never costs a run
        logger.warning("Run fingerprint could not be built", exc_info=True)
        return {}
