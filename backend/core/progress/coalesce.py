# core/progress/coalesce.py
"""
Streamed text in a few frames instead of one per token.

A subagent's text arrives from its model one small piece at a time (a token or a few). Sending each piece as its own ``subagent`` ``text``
frame meant about a hundred frames for two short delegations, and a client that shows one row per frame showed a hundred one-word rows.
``TextCoalescer`` gathers the pieces and hands back a frame's worth when enough time has passed or enough text has gathered; the caller
flushes it before it sends anything that must come after the text (a tool call, a failure, the completion), so the order is kept and no
text is lost. The completed frame still carries the whole answer.
"""

from __future__ import annotations

import time
from typing import Callable, List, Optional

MIN_INTERVAL_SECONDS = 0.6          # at most about this many frames per second of streaming
MAX_CHARS = 600                     # a frame never holds much more than this


class TextCoalescer:
    def __init__(self, min_interval: float = MIN_INTERVAL_SECONDS, max_chars: int = MAX_CHARS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.min_interval = min_interval
        self.max_chars = max_chars
        self.clock = clock
        self._parts: List[str] = []
        self._chars = 0
        self._last = clock()

    def add(self, text: str) -> Optional[str]:
        """Take a piece; return a frame's worth of text when it is time to send one, else None."""
        if text:
            self._parts.append(text)
            self._chars += len(text)
        if self._chars >= self.max_chars or (self._chars and self.clock() - self._last >= self.min_interval):
            return self.flush()
        return None

    def flush(self) -> Optional[str]:
        """Everything gathered so far (None when there is nothing, or only blanks)."""
        text = "".join(self._parts)
        self._parts, self._chars = [], 0
        self._last = self.clock()
        return text if text.strip() else None
