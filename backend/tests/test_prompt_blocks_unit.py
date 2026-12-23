# tests/test_prompt_blocks_unit.py
"""
Q-07: a prompt block that fails must be loud, not silently missing.

  1. guarded_block (core/execution/prompt_blocks.py): the run goes on, the failure is logged at ERROR with its traceback, counted
     per block, and shown by GET /health/ready; a cancellation still propagates.
  2. THE WIRING of every block in the real ExecutionWorker._assemble_system_prompt: with the block working, its text is in the
     prompt and nothing is recorded as failed; with the block's builder raising, the prompt is still returned with all the other
     blocks, the failure is counted and logged at ERROR with the block's name.
  3. THE GUARD: the assembly function contains no try/except of its own, so a new block cannot go back to a quiet warning.

Run with:
    pytest tests/test_prompt_blocks_unit.py -v
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import pathlib
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.execution import prompt_blocks
from core.tools.dynamic_registry import DynamicToolRegistry
from core.tools.user_registry import UserToolRegistry


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _Clean(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        prompt_blocks.reset_for_tests()
        self.addCleanup(prompt_blocks.reset_for_tests)
        self.logs = _Records()
        self.logger = logging.getLogger(prompt_blocks.__name__)
        self.logger.addHandler(self.logs)
        self.addCleanup(self.logger.removeHandler, self.logs)

    def errors(self):
        return [r for r in self.logs.records if r.levelno >= logging.ERROR]


class TestGuardedBlock(_Clean):
    async def test_a_failure_is_swallowed_counted_and_logged_at_error_with_the_traceback(self):
        with prompt_blocks.guarded_block("environment", "e1"):
            raise RuntimeError("boom")
        info = prompt_blocks.failures()["environment"]
        self.assertEqual(info["count"], 1)
        self.assertIn("RuntimeError: boom", info["last_error"])
        self.assertTrue(info["last_at"])
        (record,) = self.errors()
        self.assertIn("environment", record.getMessage())
        self.assertIsNotNone(record.exc_info)
        self.assertEqual(record.execution_id, "e1")
        self.assertEqual(record.prompt_block, "environment")

    async def test_a_working_block_leaves_no_trace(self):
        with prompt_blocks.guarded_block("skills", "e1"):
            pass
        self.assertEqual(prompt_blocks.failures(), {})
        self.assertEqual(self.errors(), [])

    async def test_failures_are_counted_per_block_and_accumulate(self):
        for _ in range(3):
            with prompt_blocks.guarded_block("memory"):
                raise ValueError("x")
        with prompt_blocks.guarded_block("skills"):
            raise KeyError("k")
        out = prompt_blocks.failures()
        self.assertEqual((out["memory"]["count"], out["skills"]["count"]), (3, 1))

    async def test_a_cancellation_is_not_swallowed(self):
        with self.assertRaises(asyncio.CancelledError):
            with prompt_blocks.guarded_block("memory"):
                raise asyncio.CancelledError()
        self.assertEqual(prompt_blocks.failures(), {})

    async def test_work_after_a_failed_block_still_runs(self):
        ran = []
        with prompt_blocks.guarded_block("a"):
            raise RuntimeError("x")
        ran.append("after")
        self.assertEqual(ran, ["after"])

    async def test_the_returned_copy_cannot_change_the_counts(self):
        with prompt_blocks.guarded_block("a"):
            raise RuntimeError("x")
        prompt_blocks.failures()["a"]["count"] = 99
        self.assertEqual(prompt_blocks.failures()["a"]["count"], 1)

    async def test_a_long_error_text_is_cut(self):
        with prompt_blocks.guarded_block("a"):
            raise RuntimeError("y" * 5000)
        self.assertLessEqual(len(prompt_blocks.failures()["a"]["last_error"]), 300)


async def _assemble(**overrides):
    from core.execution import worker as worker_module
    from core.execution.worker import ExecutionWorker

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=MagicMock())
    cm.__aexit__ = AsyncMock(return_value=False)
    kwargs = dict(
        execution_id="e1", conversation_id="conv-blocks", user_id="blocks-user",
        execution_mode="plan_execute", resolved_project_id="p1", project_status="active",
        explicit_tools=[], session={"skills_mode": "auto", "pii_redaction_enabled": True}, preamble_is_progressive=True,
        user_tools=UserToolRegistry(default_tools=False, enabled_tools=[]),
        dynamic_registry=DynamicToolRegistry(), initial_message="hello",
    )
    kwargs.update(overrides)
    return await ExecutionWorker.__new__(ExecutionWorker)._assemble_system_prompt(**kwargs), worker_module


class _Wired(_Clean):
    """Every block returns a recognisable marker, unless the test breaks its builder."""

    MARKERS = {"project": "PROJECT-BLOCK", "memory": "MEMORY-BLOCK", "ledger": "LEDGER-BLOCK", "skills": "SKILLS-BLOCK",
               "tool_manifest": "MANIFEST-BLOCK", "environment": "**Date:**", "pii_notice": "personally identifiable"}

    async def assemble(self, broken=None):
        from core.execution import worker as w
        boom = RuntimeError("boom")
        injector = MagicMock()
        injector.build_memory_block = AsyncMock(side_effect=boom if broken == "memory" else None, return_value="MEMORY-BLOCK")
        registry = SimpleNamespace(build_available_skills_block=MagicMock(side_effect=boom if broken == "skills" else None,
                                                                          return_value="SKILLS-BLOCK"), count=3)
        patches = [
            patch("core.project.manager.ProjectManager.load_context",
                  side_effect=boom if broken == "project" else None, return_value="PROJECT-BLOCK"),
            patch.object(w, "LongTermMemoryInjector", return_value=injector),
            patch("core.restore.ledger.ledger_section", side_effect=boom if broken == "ledger" else None, return_value="LEDGER-BLOCK"),
            patch.object(w, "_build_environment_context", side_effect=boom if broken == "environment" else None,
                         return_value="## Environment\n**Date:** today"),
            patch("core.skills.registry.get_skill_registry", return_value=registry),
            patch.object(w, "_build_manifest", side_effect=boom if broken == "tool_manifest" else None, return_value="MANIFEST-BLOCK"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        prompt, _ = await _assemble()
        return prompt


class TestEveryBlockIsWired(_Wired):
    async def test_all_blocks_are_in_the_prompt_and_nothing_failed(self):
        prompt = await self.assemble()
        for name, marker in self.MARKERS.items():
            self.assertIn(marker, prompt, name)
        self.assertEqual(prompt_blocks.failures(), {})
        self.assertEqual(self.errors(), [])

    async def test_each_block_can_fail_alone_and_the_rest_is_still_there(self):
        for name in ("project", "memory", "ledger", "environment", "skills", "tool_manifest"):
            with self.subTest(block=name):
                prompt_blocks.reset_for_tests()
                self.logs.records.clear()
                prompt = await self.assemble(broken=name)
                self.assertNotIn(self.MARKERS[name], prompt)
                for other, marker in self.MARKERS.items():
                    if other != name:
                        self.assertIn(marker, prompt, f"{other} lost when {name} failed")
                self.assertEqual(list(prompt_blocks.failures()), [name])
                self.assertEqual(prompt_blocks.failures()[name]["count"], 1)
                (record,) = [r for r in self.errors() if getattr(r, "prompt_block", None) == name]
                self.assertIn(f"'{name}'", record.getMessage())

    async def test_the_conversation_system_prompt_block_is_guarded_too(self):
        from core.execution import worker as w
        with patch.object(w.DBRepo, "get_conversation", new=AsyncMock(side_effect=RuntimeError("db down"))):
            prompt = await self.assemble()
        self.assertIn("PROJECT-BLOCK", prompt)
        self.assertEqual(list(prompt_blocks.failures()), ["conversation_system_prompt"])

    async def test_a_conversation_system_prompt_is_used_when_it_works(self):
        from core.execution import worker as w
        convo = SimpleNamespace(system_prompt="You are a Python expert.")
        with patch.object(w.DBRepo, "get_conversation", new=AsyncMock(return_value=convo)):
            prompt = await self.assemble()
        self.assertIn("You are a Python expert.", prompt)
        self.assertEqual(prompt_blocks.failures(), {})


class TestBlockHashesForTheFingerprint(_Wired):
    """P-07: the real assembly leaves the hashes of its blocks for the run fingerprint, and a failure there is guarded like any block."""

    async def test_each_block_that_is_in_the_prompt_has_a_hash_and_no_block_failed(self):
        from observability import run_fingerprint as rf
        prompt = await self.assemble()
        hashes, volatile = rf.take_blocks("e1")
        self.assertEqual(set(hashes), {"preamble", "project", "memory", "skills", "manifest"})
        self.assertEqual(len(volatile), 1)                       # the environment block: date and time, left out of the prompt hash
        self.assertIn("**Date:**", volatile[0])
        self.assertIn(volatile[0], prompt)
        self.assertEqual(hashes["memory"], rf.sha12("MEMORY-BLOCK"))
        self.assertEqual(prompt_blocks.failures(), {})
        for text in hashes.values():
            self.assertNotIn("BLOCK", text)

    async def test_a_block_that_failed_has_no_hash_and_the_others_keep_theirs(self):
        from observability import run_fingerprint as rf
        await self.assemble(broken="memory")
        hashes, _ = rf.take_blocks("e1")
        self.assertNotIn("memory", hashes)
        self.assertIn("skills", hashes)

    async def test_a_failure_in_keeping_the_hashes_is_counted_and_the_prompt_is_still_returned(self):
        from observability import run_fingerprint as rf
        with patch.object(rf, "remember_blocks", side_effect=RuntimeError("boom")):
            prompt = await self.assemble()
        self.assertIn("MEMORY-BLOCK", prompt)
        self.assertEqual(list(prompt_blocks.failures()), ["prompt_hashes"])


class TestTheGuard(unittest.TestCase):
    def test_the_assembly_has_no_try_except_of_its_own(self):
        from core.execution.worker import ExecutionWorker
        source = textwrap.dedent(inspect.getsource(ExecutionWorker._assemble_system_prompt))
        tries = [n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Try)]
        self.assertEqual(tries, [], "a block in _assemble_system_prompt has its own try/except; wrap it in "
                                    "prompt_blocks.guarded_block so a failure is counted and logged at ERROR")

    def test_every_guarded_block_has_a_distinct_name(self):
        from core.execution.worker import ExecutionWorker
        source = textwrap.dedent(inspect.getsource(ExecutionWorker._assemble_system_prompt))
        names = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.With):
                for item in node.items:
                    call = item.context_expr
                    if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "guarded_block":
                        names.append(call.args[0].value)
        self.assertEqual(sorted(names), sorted(set(names)))
        self.assertEqual(set(names), {"conversation_system_prompt", "project", "memory", "ledger", "environment", "skills",
                                      "pii_notice", "tool_manifest", "prompt_hashes"})

    def test_no_non_fatal_skipping_warning_is_left_in_the_worker(self):
        text = (pathlib.Path(__file__).resolve().parent.parent / "core" / "execution" / "worker.py").read_text(encoding="utf-8")
        self.assertNotIn("injection failed (non-fatal)", text)


class TestHealth(_Clean):
    async def _ready(self):
        import json
        import main
        with patch("main.engine") as engine, patch("core.rag.client.get_chroma_client"),                 patch("core.broker.local_broker.client", create=True) as client:
            conn = MagicMock()
            conn.execute = AsyncMock()
            engine.begin.return_value.__aenter__ = AsyncMock(return_value=conn)
            engine.begin.return_value.__aexit__ = AsyncMock(return_value=False)
            client.ping = AsyncMock()
            client.get = AsyncMock(return_value=b"1")
            with patch("main.asyncio.to_thread", new=AsyncMock(return_value=[])):
                response = await main.health_ready(auth={"user_id": "u"})
        return response.status_code, json.loads(response.body)

    async def test_ready_shows_the_failures_and_does_not_change_the_status(self):
        before_status, before = await self._ready()
        self.assertEqual(before["prompt_blocks"], {"failures": {}})
        with prompt_blocks.guarded_block("skills"):
            raise RuntimeError("bad")
        after_status, after = await self._ready()
        self.assertEqual(after["prompt_blocks"]["failures"]["skills"]["count"], 1)
        self.assertEqual((after_status, after["status"], after["checks"]), (before_status, before["status"], before["checks"]))


if __name__ == "__main__":
    unittest.main()
