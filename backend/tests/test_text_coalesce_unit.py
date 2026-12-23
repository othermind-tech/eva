"""
A subagent's streamed text reaches the stream in a few frames, not one per token (core/progress/coalesce.py, delegate_to_agent,
parallel_delegate). Found when the frontend noted that its activity card shows one row per `text` frame: about a hundred one-word rows
for two short delegations.

  1. the coalescer on its own, with a fake clock
  2. the real delegate_to_agent tool: few frames, nothing lost, text kept before a tool call and before the completion
  3. the real parallel_delegate child runner: the same
"""
from __future__ import annotations

import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from core.progress.coalesce import MAX_CHARS, MIN_INTERVAL_SECONDS, TextCoalescer


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestCoalescer(unittest.TestCase):

    def make(self, **kw):
        self.clock = Clock()
        return TextCoalescer(clock=self.clock, **kw)

    def test_pieces_wait_until_it_is_time(self):
        c = self.make()
        for piece in ("a", "b", "c"):
            self.assertIsNone(c.add(piece))
        self.clock.now += MIN_INTERVAL_SECONDS + 0.01
        self.assertEqual(c.add("d"), "abcd")
        self.assertIsNone(c.add("e"))

    def test_enough_text_goes_out_at_once(self):
        c = self.make()
        self.assertIsNone(c.add("x" * (MAX_CHARS - 1)))
        self.assertEqual(c.add("yy"), "x" * (MAX_CHARS - 1) + "yy")

    def test_flush_gives_the_rest_and_then_nothing(self):
        c = self.make()
        c.add("hello ")
        c.add("world")
        self.assertEqual(c.flush(), "hello world")
        self.assertIsNone(c.flush())

    def test_blank_frames_are_dropped(self):
        c = self.make()
        c.add("  \n ")
        self.assertIsNone(c.flush())
        self.assertIsNone(self.make().add(""))

    def test_nothing_is_lost_and_the_order_is_kept(self):
        c = self.make(max_chars=50)
        text = [f"piece{i} " for i in range(200)]
        sent = []
        for i, piece in enumerate(text):
            self.clock.now += 0.05
            out = c.add(piece)
            if out:
                sent.append(out)
        tail = c.flush()
        if tail:
            sent.append(tail)
        self.assertEqual("".join(sent), "".join(text))
        self.assertLess(len(sent), len(text) / 3)

    def test_a_slow_stream_is_not_held_back(self):
        c = self.make()
        self.clock.now += MIN_INTERVAL_SECONDS + 1
        self.assertEqual(c.add("first words"), "first words")


def _uid(p="tc"):
    return f"{p}-{uuid.uuid4().hex[:8]}"


class FakeShadow:
    def __init__(self):
        self.events = []

    async def append(self, payload):
        self.events.append(payload)


def chunks_with_a_tool_call():
    """A hundred pieces of 29 characters, a tool call after the sixtieth, then fifty more. 29 does not divide the frame size, so some
    text is always still waiting when the call comes (it must be sent before the call)."""
    out = [SimpleNamespace(type="text", content=f"{i:02d}" + "w" * 27) for i in range(100)]
    out.insert(60, SimpleNamespace(type="tool_call", tool_name="web_search", arguments={}))
    out += [SimpleNamespace(type="text", content=f"{i:02d}" + "z" * 27) for i in range(50)]
    return out


def check_frames(test, events, chunks):
    sub = [e for e in events if e["type"] == "subagent"]
    kinds = [e["event"] for e in sub]
    texts = [e for e in sub if e["event"] == "text"]
    wanted = "".join(c.content for c in chunks if c.type == "text")
    test.assertLess(len(texts), 30, "one frame per piece would be 150")
    test.assertGreater(len(texts), 2)
    test.assertEqual("".join(e["content"] for e in texts), wanted)                  # nothing lost, in order
    test.assertEqual(sub[-1]["event"], "completed")
    test.assertEqual(sub[-1]["content"], wanted)                                    # the completed frame still has the whole answer
    first_call = kinds.index("tool_call")
    before = "".join(e["content"] for e in sub[:first_call] if e["event"] == "text")
    test.assertEqual(before, "".join(c.content for c in chunks[:60]))               # everything said before the call was sent before it
    return kinds


class TestDelegateToAgent(unittest.IsolatedAsyncioTestCase):

    async def test_the_real_tool_sends_a_few_frames_in_order_and_loses_nothing(self):
        from config.settings import set_user_session
        from core.execution import execution_registry
        from tools.default.delegate_tool import DelegateToAgentTool
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        parent = await execution_registry.create_execution_record(conversation_id=_uid("conv"), user_id=user, session_id="",
                                                                   execution_mode="plan_execute", execution_id=_uid("ex"))
        shadow = FakeShadow()
        parent.shadow = shadow
        chunks = chunks_with_a_tool_call()

        class FakeEngine:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                for c in chunks:
                    yield c

        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])
        tool = DelegateToAgentTool()
        tool.execution = parent
        tool.call_id = "call-1"
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", FakeEngine):
            await tool.run({"agent_name": "scribe", "task": "write"})
        check_frames(self, shadow.events, chunks)

    async def test_a_failure_flushes_the_text_before_it(self):
        from config.settings import set_user_session
        from core.execution import execution_registry
        from tools.default.delegate_tool import DelegateToAgentTool
        user = _uid("u")
        set_user_session(user, provider="openai", model="gpt-x")
        parent = await execution_registry.create_execution_record(conversation_id=_uid("conv"), user_id=user, session_id="",
                                                                   execution_mode="plan_execute", execution_id=_uid("ex"))
        shadow = FakeShadow()
        parent.shadow = shadow

        class FakeEngine:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                yield SimpleNamespace(type="text", content="I was saying ")
                yield SimpleNamespace(type="text", content="something")
                yield SimpleNamespace(type="error", message="provider down")

        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])
        tool = DelegateToAgentTool()
        tool.execution = parent
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", FakeEngine):
            await tool.run({"agent_name": "scribe", "task": "write"})
        kinds = [(e["event"], e["content"]) for e in shadow.events if e["type"] == "subagent"]
        self.assertEqual(kinds[1:3], [("text", "I was saying something"), ("failed", "provider down")])


class TestParallelChild(unittest.IsolatedAsyncioTestCase):

    async def test_the_real_child_runner_sends_a_few_frames_in_order_and_loses_nothing(self):
        from tools.default import parallel_delegate_tool as pd
        shadow = FakeShadow()
        real = SimpleNamespace(execution_id="ex-1", shadow=shadow, blackboard=None, cancel_token=None, user_registry=None, session_id="s")
        view = pd._ExecutionView(real, "scribe", "call-5#0")
        chunks = chunks_with_a_tool_call()

        class FakeEngine:
            def __init__(self, **kw):
                pass

            async def call(self, messages, stream=True):
                for c in chunks:
                    yield c

        plan = SimpleNamespace(ok=True, primary={"provider": "openai", "model": "gpt-x"}, fallbacks=[])
        task = SimpleNamespace(agent_name="scribe", task="x", context=None)
        cfg = SimpleNamespace(max_steps=2, tools=[], system_prompt="s", provider=None, model=None)
        with patch("core.providers.usability.resolve_child_target", return_value=plan), patch("core.agent_engine.AgentEngine", FakeEngine):
            await pd._run_one(task=task, view=view, cfg=cfg, provider="openai", model="gpt-x", api_key="", write_to_blackboard=False)
        check_frames(self, shadow.events, chunks)
        self.assertEqual({e["parent_call_id"] for e in shadow.events}, {"call-5#0"})


if __name__ == "__main__":
    unittest.main()
