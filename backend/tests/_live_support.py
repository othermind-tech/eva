# tests/_live_support.py
"""Helpers shared by the live (real-API) scripts. Not a test module: nothing here is collected by pytest."""

from __future__ import annotations

import asyncio
import copy
import json
import time

import httpx


class PacedRecordingTransport(httpx.AsyncBaseTransport):
    """
    An httpx transport for a handler that talks to a real API.

    * records the body of every chat-completions request (``bodies``; ``calls`` holds just the ``messages``),
      exactly as they leave the handler, so a live test can assert on what the provider was really sent;
    * spaces those requests at least ``min_gap`` seconds apart, so an account-level requests-per-minute limit
      (Moonshot's new accounts: 3) is never what fails a test. Other requests (model list, balance) are not paced.
    """

    def __init__(self, min_gap: float = 21.0):
        self._inner = httpx.AsyncHTTPTransport()
        self._min_gap = min_gap
        self._last = 0.0
        self.bodies: list = []
        self.calls: list = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/chat/completions"):
            wait = self._last + self._min_gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
            try:
                body = json.loads(request.content.decode())
                self.bodies.append(copy.deepcopy(body))
                self.calls.append(copy.deepcopy(body.get("messages")))
            except Exception:
                pass
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()
