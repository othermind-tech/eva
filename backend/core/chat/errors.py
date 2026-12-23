# core/chat/errors.py
"""
The one exception the chat pipeline raises when a message (or a retry) must be refused.

core/chat knows nothing about HTTP; the route turns this into an ``HTTPException`` with the same status and detail.
"""

from __future__ import annotations

from typing import Any


class ChatRejected(Exception):
    """A submit that is refused. ``detail`` is a string, or a dict for the errors the frontend keys on (``error_code``)."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail
