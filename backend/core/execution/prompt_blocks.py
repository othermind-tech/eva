# core/execution/prompt_blocks.py
"""
Q-07: a prompt block that fails must be loud, not silently missing.

The system prompt of a run is assembled from blocks (project context, memory, the actions-already-done ledger, environment,
skills, the PII notice, the tool manifest). One block failing must not stop the run: the run goes on without it. But it used to
be logged as a plain warning that nobody reads, so a bug turned into a silently missing feature (the Environment block was
gone from about 60 runs before anyone noticed).

``guarded_block`` keeps the run going and makes the failure visible:
  * it is logged at ERROR with the traceback (so it lands in errors.log, which is read after every restart),
  * it is counted per block since the server started, with the last error,
  * ``GET /health/ready`` shows the counts (``prompt_blocks``) without changing the readiness status.

Every block of ``worker._build_system_prompt`` goes through it, and a test fails if one is added that does not.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_failures: Dict[str, Dict[str, Any]] = {}


@contextmanager
def guarded_block(name: str, execution_id: Optional[str] = None, **context: Any) -> Iterator[None]:
    """Run one prompt block; if it raises, record it loudly and carry on without the block."""
    try:
        yield
    except Exception as exc:                                    # CancelledError is not an Exception: it still propagates
        record_failure(name, exc, execution_id=execution_id, **context)


def record_failure(name: str, exc: BaseException, execution_id: Optional[str] = None, **context: Any) -> None:
    with _lock:
        entry = _failures.setdefault(name, {"count": 0, "last_error": None, "last_at": None})
        entry["count"] += 1
        entry["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
        entry["last_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        count = entry["count"]
    logger.error(
        "Prompt block '%s' failed (failure #%d since start); the run goes on WITHOUT it: %s",
        name, count, exc, exc_info=exc, extra={"execution_id": execution_id, "prompt_block": name, **context},
    )


def failures() -> Dict[str, Dict[str, Any]]:
    """{block: {count, last_error, last_at}} since the server started (empty when nothing failed)."""
    with _lock:
        return {k: dict(v) for k, v in _failures.items()}


def reset_for_tests() -> None:
    with _lock:
        _failures.clear()
