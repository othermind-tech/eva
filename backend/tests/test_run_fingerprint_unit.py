"""
P-07: the run fingerprint on the ``execution.started`` log line: which provider, model, reasoning level and EVA version a run used and
hashes of its system prompt and the blocks it was made of, so two runs can be told apart without a prompt or a memory text ever reaching a log.
"""
from __future__ import annotations

import inspect
import logging
import unittest
from unittest.mock import patch

from core.events import ExecutionStarted
from observability import logger as obs_logger
from observability import run_fingerprint as rf

PROMPT = "You are EVA. Remember: the user's dog is called Biscuit."
SECRET = "Biscuit"


def _fp(**kw):
    args = dict(provider="deepseek", model="deepseek-flash", reasoning="high", execution_mode="conversational", fallback_count=2,
                system_prompt=PROMPT, blocks={"memory": rf.sha12("m")}, tool_names=["shell", "read_file"])
    args.update(kw)
    return rf.build_fingerprint(**args)


class TestHashes(unittest.TestCase):

    def test_a_hash_is_short_stable_and_tells_texts_apart(self):
        self.assertEqual(rf.sha12("a"), rf.sha12("a"))
        self.assertNotEqual(rf.sha12("a"), rf.sha12("b"))
        self.assertEqual(len(rf.sha12("a")), 12)

    def test_no_text_has_no_hash(self):
        self.assertEqual((rf.sha12(None), rf.sha12("")), ("", ""))

    def test_blocks_without_text_are_left_out(self):
        self.assertEqual(set(rf.block_hashes({"memory": "x", "skills": "", "project": None})), {"memory"})

    def test_the_hash_does_not_contain_the_text(self):
        self.assertNotIn(SECRET.lower(), rf.sha12(PROMPT))


class TestBuild(unittest.TestCase):

    def test_the_fields(self):
        fp = _fp()
        self.assertEqual((fp["provider"], fp["model"], fp["reasoning"], fp["mode"], fp["fallbacks"]),
                         ("deepseek", "deepseek-flash", "high", "conversational", 2))
        self.assertEqual((fp["prompt_chars"], fp["prompt_sha"], fp["tools_count"]), (len(PROMPT), rf.sha12(PROMPT), 2))
        self.assertEqual(fp["memory_sha"], rf.sha12("m"))
        self.assertTrue(fp["app_version"])

    def test_no_prompt_or_block_text_is_in_any_value(self):
        fp = _fp()
        for value in fp.values():
            self.assertNotIn(SECRET, str(value))
            self.assertNotIn(PROMPT, str(value))

    def test_only_the_known_fields_are_there_and_no_text_of_the_prompt_in_any_of_them(self):
        fp = _fp(blocks={"memory": rf.sha12("m"), "skills": rf.sha12("s")})
        allowed = {"app_version", "provider", "model", "reasoning", "mode", "fallbacks", "prompt_chars", "prompt_sha", "tools_count",
                   "tools_sha", "memory_sha", "skills_sha"}
        self.assertEqual(set(fp) - allowed, set())
        for value in fp.values():
            for start in range(0, len(PROMPT) - 9, 5):
                self.assertNotIn(PROMPT[start:start + 10], str(value))

    def test_the_date_and_time_block_does_not_change_the_prompt_hash(self):
        base = PROMPT + "\n\n"
        monday = "## Environment\n**Date:** Monday 10:41 UTC"
        tuesday = "## Environment\n**Date:** Tuesday 09:07 UTC"
        a = _fp(system_prompt=base + monday, volatile=[monday])
        b = _fp(system_prompt=base + tuesday, volatile=[tuesday])
        self.assertEqual((a["prompt_sha"], a["prompt_chars"]), (b["prompt_sha"], b["prompt_chars"]))
        self.assertEqual(a["prompt_sha"], rf.sha12(base))

    def test_without_that_the_hash_would_change_every_minute(self):
        a = _fp(system_prompt=PROMPT + " 10:41")
        b = _fp(system_prompt=PROMPT + " 10:42")
        self.assertNotEqual(a["prompt_sha"], b["prompt_sha"])

    def test_a_real_change_next_to_the_time_block_still_shows(self):
        env = "## Environment\n**Date:** Monday 10:41 UTC"
        a = _fp(system_prompt=PROMPT + "\n\n" + env, volatile=[env])
        b = _fp(system_prompt=PROMPT + " Changed.\n\n" + env, volatile=[env])
        self.assertNotEqual(a["prompt_sha"], b["prompt_sha"])

    def test_a_changed_prompt_changes_the_hash_and_nothing_else_does(self):
        a, b = _fp(), _fp(system_prompt=PROMPT + " More.")
        self.assertNotEqual(a["prompt_sha"], b["prompt_sha"])
        self.assertEqual({k: v for k, v in a.items() if k not in ("prompt_sha", "prompt_chars")},
                         {k: v for k, v in b.items() if k not in ("prompt_sha", "prompt_chars")})

    def test_the_tool_list_hash_ignores_order_and_repeats_but_sees_a_change(self):
        self.assertEqual(_fp(tool_names=["a", "b"])["tools_sha"], _fp(tool_names=["b", "a", "a"])["tools_sha"])
        self.assertNotEqual(_fp(tool_names=["a", "b"])["tools_sha"], _fp(tool_names=["a", "c"])["tools_sha"])

    def test_reasoning_off_is_said_so(self):
        for off in (None, False, ""):
            self.assertEqual(_fp(reasoning=off)["reasoning"], "off")

    def test_a_block_that_was_not_in_the_prompt_has_no_field(self):
        self.assertNotIn("skills_sha", _fp())

    def test_it_never_raises(self):
        class Bad:
            def __iter__(self):
                raise RuntimeError("boom")
        self.assertEqual(rf.build_fingerprint(provider="p", model="m", reasoning=None, execution_mode="x", fallback_count=0,
                                              system_prompt="s", tool_names=Bad()), {})

    def test_the_temperature_and_token_limit_are_not_invented(self):
        fp = _fp()
        for key in ("temperature", "max_tokens"):
            self.assertNotIn(key, fp)


class TestLogLine(unittest.TestCase):
    """The handler swallows its own errors, so the tests read the record the log really received."""

    def _emit(self, **kw):
        with self.assertLogs("eva.observability", "INFO") as cm:
            obs_logger._on_execution_started(ExecutionStarted(execution_id="e1", conversation_id="c1", user_id="u1", **kw))
        return cm.records[0]

    def test_the_line_carries_the_fingerprint_flat(self):
        r = self._emit(fingerprint=_fp())
        self.assertEqual((r.event, r.execution_id, r.provider, r.model, r.reasoning), ("execution.started", "e1", "deepseek", "deepseek-flash", "high"))
        self.assertEqual(r.prompt_sha, rf.sha12(PROMPT))
        self.assertEqual(r.memory_sha, rf.sha12("m"))

    def test_a_run_without_a_fingerprint_is_logged_as_before(self):
        r = self._emit()
        self.assertEqual((r.event, r.execution_id, r.conversation_id, r.user_id), ("execution.started", "e1", "c1", "u1"))
        self.assertFalse(hasattr(r, "prompt_sha"))

    def test_a_key_that_is_a_log_record_name_cannot_lose_the_line(self):
        r = self._emit(fingerprint={"name": "x", "module": "y", "created": 1, "model": "m"})
        self.assertEqual((r.event, r.model), ("execution.started", "m"))
        self.assertNotEqual(r.name, "x")                       # the LogRecord's own field is untouched

    def test_the_fingerprint_cannot_overwrite_the_identity_fields(self):
        r = self._emit(fingerprint={"execution_id": "other", "user_id": "other", "model": "m"})
        self.assertEqual((r.execution_id, r.user_id), ("e1", "u1"))

    def test_the_text_is_not_in_the_formatted_line(self):
        r = self._emit(fingerprint=_fp())
        self.assertNotIn(SECRET, str(vars(r)))


class TestWiring(unittest.TestCase):
    """Both runners publish the fingerprint the worker built; the worker builds it from the real prompt and the blocks it hashed."""

    def test_both_runners_pass_the_fingerprint_on(self):
        from core.execution import pev_runner, runner
        for module in (runner, pev_runner):
            self.assertIn('fingerprint=getattr(execution, "run_fingerprint", None)', inspect.getsource(module))

    def test_the_worker_builds_it_and_hashes_the_blocks(self):
        from core.execution import worker
        src = inspect.getsource(worker)
        self.assertIn("execution.run_fingerprint = build_fingerprint(", src)
        for block in ('"project"', '"memory"', '"skills"', '"manifest"', '"preamble"', '"conversation"'):
            self.assertIn("_prompt_blocks[" + block + "]" if block in ('"project"', '"memory"', '"skills"', '"manifest"') else block, src)
        self.assertIn("remember_blocks(execution_id, _prompt_blocks, volatile=_volatile_texts)", src)
        self.assertIn("_kept_blocks, _kept_volatile = take_blocks(execution_id)", src)
        self.assertIn("blocks=_kept_blocks, volatile=_kept_volatile,", src)       # the builder hands the time block on, or the hash changes every minute

    def test_the_block_hashes_are_kept_for_one_take_only(self):
        rf.remember_blocks("e-a", {"memory": "m", "skills": ""})
        self.assertEqual(rf.take_blocks("e-a"), ({"memory": rf.sha12("m")}, []))
        self.assertEqual(rf.take_blocks("e-a"), ({}, []))
        self.assertEqual(rf.take_blocks("never-seen"), ({}, []))

    def test_the_volatile_texts_are_kept_with_the_hashes_and_empty_ones_dropped(self):
        rf.remember_blocks("e-b", {"memory": "m"}, volatile=["Date: Monday 10:41", ""])
        self.assertEqual(rf.take_blocks("e-b")[1], ["Date: Monday 10:41"])

    def test_the_kept_hashes_are_bounded(self):
        rf._pending.clear()
        for i in range(rf._PENDING_MAX + 40):
            rf.remember_blocks(f"e{i}", {"memory": "m"})
        self.assertLessEqual(len(rf._pending), rf._PENDING_MAX)
        self.assertEqual(rf.take_blocks("e0"), ({}, []))              # the oldest went
        self.assertNotEqual(rf.take_blocks(f"e{rf._PENDING_MAX + 39}"), ({}, []))
        rf._pending.clear()


if __name__ == "__main__":
    unittest.main()
