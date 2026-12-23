# tests/test_event_stream_greeting_unit.py
"""
GET /events/stream says ": connected" as soon as the feed is subscribed (2026-12-15).

Found by the frontend on 2026-12-14: its `fetch` of the feed resolved only at the first heartbeat, up to 30 s after connecting. The
backend sends the response's headers at once; a proxy that copies the headers and pipes the body (the Vite dev proxy does) writes
them to the browser only with the first body byte, so a quiet feed looked closed for up to 30 s. Measured on a scratch server
(Starlette 1.9, uvicorn 0.54): headers after 6.0 s through such a proxy, 0.14 s once the stream greets first.

Covers: the first thing sent is a comment line, immediately and without any event; it is a comment (EventSource and the frontend's
reader ignore it), so nothing is dispatched for it; events and the heartbeat still follow; the subscription exists before the
greeting (an event published right after it is not lost); and the subscription is released when the client goes.

Run with:
    pytest tests/test_event_stream_greeting_unit.py -v
"""

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import api.events as events


class FakeBroker:
    def __init__(self):
        self.subs = []
        self.gone = []

    def subscribe_events(self, user_id):
        sub = SimpleNamespace(queue=asyncio.Queue())
        self.subs.append(sub)
        return sub

    def unsubscribe_events(self, user_id, sub):
        self.gone.append(sub)


class FakeRequest:
    def __init__(self):
        self.disconnected = False

    async def is_disconnected(self):
        return self.disconnected


class TestGreeting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.broker = FakeBroker()
        self.request = FakeRequest()
        for p in (patch.object(events, "_broker", self.broker),
                  patch.object(events, "_resolve_sse_auth", AsyncMock(return_value="u1"))):
            p.start()
            self.addCleanup(p.stop)

    async def open(self):
        response = await events.event_stream(self.request, "tok")
        self.assertEqual(response.media_type, "text/event-stream")
        return response.body_iterator

    async def test_the_first_thing_sent_is_a_comment_and_it_comes_at_once(self):
        it = await self.open()
        first = await asyncio.wait_for(it.__anext__(), timeout=1)             # no event, no heartbeat due: it must not wait for either
        self.assertEqual(first, ": connected\n\n")
        await it.aclose()

    async def test_the_greeting_is_a_comment_so_no_event_is_dispatched_for_it(self):
        it = await self.open()
        first = await it.__anext__()
        self.assertTrue(first.startswith(":"))
        self.assertNotIn("event:", first)
        self.assertNotIn("data:", first)
        await it.aclose()

    async def test_the_subscription_exists_before_the_greeting_so_an_event_right_after_it_is_not_lost(self):
        it = await self.open()
        await it.__anext__()                                                   # the greeting
        self.assertEqual(len(self.broker.subs), 1)
        self.broker.subs[0].queue.put_nowait({"event": "daemon.completed", "daemon_name": "d1"})
        frame = await asyncio.wait_for(it.__anext__(), timeout=2)
        self.assertTrue(frame.startswith("event: daemon.completed\n"))
        self.assertEqual(json.loads(frame.split("data: ", 1)[1])["daemon_name"], "d1")
        await it.aclose()

    async def test_the_heartbeat_still_follows(self):
        with patch.object(events, "_HEARTBEAT_SECONDS", 0.2):
            it = await self.open()
            self.assertEqual(await it.__anext__(), ": connected\n\n")
            self.assertEqual(await asyncio.wait_for(it.__anext__(), timeout=3), ": heartbeat\n\n")
            await it.aclose()

    async def test_the_subscription_is_released_when_the_client_goes(self):
        it = await self.open()
        await it.__anext__()
        await it.aclose()
        self.assertEqual(self.broker.gone, self.broker.subs)

    async def test_a_client_that_left_before_the_first_event_ends_the_stream(self):
        it = await self.open()
        await it.__anext__()
        self.request.disconnected = True
        with self.assertRaises(StopAsyncIteration):
            await asyncio.wait_for(it.__anext__(), timeout=3)
        self.assertEqual(self.broker.gone, self.broker.subs)


if __name__ == "__main__":
    unittest.main()
