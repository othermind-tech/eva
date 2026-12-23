# tests/test_orchestrator_skills_unit.py
"""
P-04: the orchestrator skills `debug-orchestrator` and `pr-review-orchestrator`.

A skill is text the model reads, so what can be tested is that the text is consistent with the product:

  * the SKILL.md loads through the real loader, with a keyword trigger that fires on the requests it is for and stays quiet on others
  * every tool it allows exists, every agent it names exists, every file it points to exists
  * every example call in its files uses argument names the real tools accept (the older sdlc-orchestrator documented
    arguments that do not exist, so a model following it would have had its calls rejected)
  * the rules that make the workflow what it is are there (the order, the stop conditions, the challenge step)
  * it is seeded for every new user

Run with:
    pytest tests/test_orchestrator_skills_unit.py -v
"""

from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from core.defaults import seeder

BACKEND = Path(__file__).resolve().parent.parent
SKILLS = BACKEND / "defaults" / "skills"
NAMES = ("debug-orchestrator", "pr-review-orchestrator")


def _load(name):
    from core.skills.loader import SkillLoader
    tmp = Path(tempfile.mkdtemp())
    try:
        shutil.copytree(SKILLS / name, tmp / "skills" / name)
        return SkillLoader(tmp / "skills").load_all()[name]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _files(name):
    return sorted((SKILLS / name).rglob("*.md"))


def _text(name):
    return "\n".join(p.read_text(encoding="utf-8") for p in _files(name))


def _agent_names():
    return {a.get("name") for a in seeder.list_default_agents()}


class _Base:                                  # shared checks; not collected on its own
    NAME = ""

    @classmethod
    def setUpClass(cls):
        cls.meta = _load(cls.NAME)
        cls.skill_md = (SKILLS / cls.NAME / "SKILL.md").read_text(encoding="utf-8")
        cls.all_text = _text(cls.NAME)

    def test_it_loads_with_a_name_a_description_and_a_keyword_trigger(self):
        self.assertEqual(self.meta.name, self.NAME)
        self.assertGreater(len(self.meta.description), 150)
        self.assertEqual(self.meta.trigger.type, "keyword")

    def test_its_allowed_tools_are_real_tools(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        real = DefaultToolRegistry.all()
        self.assertTrue(self.meta.allowed_tools)
        for tool in self.meta.allowed_tools:
            self.assertIn(tool, real, tool)

    def test_it_allows_the_delegation_tools_it_uses(self):
        self.assertIn("delegate_to_agent", self.meta.allowed_tools)

    def test_every_agent_it_names_exists_among_the_default_agents(self):
        agents = _agent_names()
        named = set(re.findall(r'agent_name="([^"]+)"', self.all_text))
        named |= set(re.findall(r'"agent_name": "([^"]+)"', self.all_text))
        self.assertTrue(named)
        for name in named:
            self.assertIn(name, agents, name)
        for name in self.meta.metadata.get("subagents", []):
            self.assertIn(name, agents, name)

    def test_every_file_it_points_to_exists(self):
        for rel in set(re.findall(r"`((?:phases|templates|checklists)/[\w\-./]+\.md)`", self.skill_md)):
            self.assertTrue((SKILLS / self.NAME / rel).is_file(), rel)

    def test_every_phase_file_is_referenced_from_the_skill(self):
        for p in (SKILLS / self.NAME / "phases").glob("*.md"):
            self.assertIn(f"phases/{p.name}", self.skill_md, p.name)

    def test_the_example_calls_use_argument_names_the_tools_accept(self):
        from tools.default.delegate_tool import DelegateArgs
        from tools.default.parallel_delegate_tool import ParallelTask
        delegate_fields = set(DelegateArgs.model_fields)
        task_fields = set(ParallelTask.model_fields)
        text = self.all_text
        for call in re.findall(r"delegate_to_agent\((.*?)\n\)", text, flags=re.S):
            used = set(re.findall(r"^\s{2}(\w+)=", call, flags=re.M))
            self.assertTrue(used <= delegate_fields, used - delegate_fields)
            self.assertIn("agent_name", used)
            self.assertIn("task", used)
        for item in re.findall(r'\{"agent_name":.*?(?=\},\n|\}\]\))', text, flags=re.S):
            keys = set(re.findall(r'"(\w+)":', item))
            keys -= {"agent_name"} | {k for k in keys if k.isupper()}
            self.assertTrue(keys <= task_fields, keys - task_fields)
        self.assertNotIn("name=", re.sub(r"agent_name=", "", text), "an example uses the wrong argument name")

    def test_the_context_argument_is_text_not_an_object(self):
        # DelegateArgs.context is a string; an example that passes a dict would be rejected
        self.assertNotRegex(self.all_text, r"context=\{")
        self.assertNotRegex(self.all_text, r'"context": \{')

    def test_it_does_not_name_a_source_and_carries_the_owners_licence(self):
        # Written for EVA (owner confirmed 2026-12-14): the licence line is EVA's own MIT, like the other default skills.
        self.assertRegex(self.skill_md.split("---")[1], r"(?im)^license: MIT\s*$")
        for word in ("superpowers", "obra", "MIT License"):
            self.assertNotIn(word, self.all_text)

    def test_it_is_seeded_for_every_new_user(self):
        self.assertIn(self.NAME, seeder.list_default_skills())


class TestDebugOrchestrator(_Base, unittest.TestCase):
    NAME = "debug-orchestrator"

    def test_the_trigger_fires_on_a_failure_report(self):
        for msg in ("Debug this error for me", "I get a traceback when I run the tests", "the build is broken",
                    "why is this crashing", "here is the stack trace", "find the root cause", "the login is not working",
                    "I'm getting this error: KeyError", "there is a bug in the parser"):
            self.assertTrue(self.meta.matches_message(msg), msg)

    def test_the_trigger_stays_quiet_on_ordinary_work(self):
        for msg in ("Write a function that sorts a list", "Summarise this file", "What is the capital of France",
                    "Add a new endpoint for users", "Explain how decorators work"):
            self.assertFalse(self.meta.matches_message(msg), msg)

    def test_the_rules_that_define_it_are_stated(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        for phrase in ("No fix before the failure has been seen", "No fix before the cause is written down", "One change at a time",
                       "Two failed fixes end the run", "Say what you did not check"):
            self.assertIn(phrase, text)

    def test_it_has_a_short_path_for_a_plain_cause_and_never_for_a_repeat_failure(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        self.assertIn("Match the effort to the failure", text)
        self.assertIn("Plain cause", text)
        self.assertIn("Never take the short path for a failure you have already failed to fix once", text)

    def test_it_tells_the_model_to_spend_few_steps(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        self.assertIn("Steps are limited", text)
        self.assertIn("together, in one step", text)

    def test_the_phases_run_in_the_documented_order(self):
        order = re.findall(r"\| \d (?:Intake|Reproduce|Diagnose|Challenge|Fix|Verify|Close the loop) \|", self.skill_md)
        self.assertEqual(len(order), 7)
        files = sorted(p.name for p in (SKILLS / self.NAME / "phases").glob("*.md"))
        self.assertEqual(files, ["00-intake.md", "01-reproduce.md", "02-diagnose.md", "03-challenge.md", "04-fix.md",
                                 "05-verify.md", "06-close.md"])

    def test_it_uses_the_platforms_own_capabilities(self):
        text = self.all_text
        for word in ("memory_recall", "memory_store", "project_artifact_read", "project_artifact_write", "background_process",
                     "schedule_wakeup", "parallel_delegate", "blackboard_read", "daemon-builder", "`critic`", "error-diagnostician"):
            self.assertIn(word, text, word)

    def test_a_failed_attempt_is_taken_out_and_counted(self):
        verify = (SKILLS / self.NAME / "phases" / "05-verify.md").read_text(encoding="utf-8")
        self.assertIn("failed attempt", verify)
        self.assertIn("After the second failed attempt, stop", verify)

    def test_the_fix_phase_writes_the_failing_test_first_and_checks_the_diff(self):
        fix = (SKILLS / self.NAME / "phases" / "04-fix.md").read_text(encoding="utf-8")
        self.assertLess(fix.index("4a"), fix.index("4b"))
        self.assertIn("git_diff", fix)
        self.assertIn("weakens an assertion", fix)

    def test_a_refuted_cause_does_not_count_as_a_failed_fix(self):
        challenge = (SKILLS / self.NAME / "phases" / "03-challenge.md").read_text(encoding="utf-8")
        self.assertIn("does **not** count as a failed fix", challenge)

    def test_it_never_creates_a_daemon_or_commits_unasked(self):
        close = (SKILLS / self.NAME / "phases" / "06-close.md").read_text(encoding="utf-8")
        self.assertIn("Offer, do not do", close)
        self.assertIn("Only create it if the user agrees", close)

    def test_the_critic_model_is_not_claimed_to_be_a_call_argument(self):
        self.assertNotRegex(self.all_text, r'model="')


class TestPrReviewOrchestrator(_Base, unittest.TestCase):
    NAME = "pr-review-orchestrator"

    def test_the_trigger_fires_on_a_review_request(self):
        for msg in ("Please review this PR", "can you do a code review of my branch", "review the diff before I merge",
                    "is this ready to merge", "review my changes", "I opened a pull request, take a look"):
            self.assertTrue(self.meta.matches_message(msg), msg)

    def test_the_trigger_stays_quiet_on_ordinary_work(self):
        for msg in ("Write a function that sorts a list", "Summarise this file", "Fix the failing test",
                    "What is the capital of France", "Explain how decorators work"):
            self.assertFalse(self.meta.matches_message(msg), msg)

    def test_it_uses_parallel_reviewers_and_the_critic(self):
        self.assertIn("parallel_delegate", self.meta.allowed_tools)
        for agent in ("code-review-agent", "security-reviewer", "testing-agent", "critic"):
            self.assertIn(f"`{agent}`", self.all_text, agent)

    def test_the_rules_that_define_it_are_stated(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        for phrase in ("Review the change, not the whole codebase", "Every finding has a file, a line, a severity and evidence",
                       "Serious findings are challenged before they are reported", "No silent approval",
                       "Never post, push, merge or comment anywhere without being asked", "nobody in this workflow edits the code under review"):
            self.assertIn(phrase, text)

    def test_the_reviewers_are_told_not_to_edit_anything(self):
        review = (SKILLS / self.NAME / "phases" / "02-review.md").read_text(encoding="utf-8")
        self.assertGreaterEqual(review.count("Do not edit any file") + review.count("Do NOT write or change any file"), 3)

    def test_the_reply_format_has_every_field_the_report_needs(self):
        review = (SKILLS / self.NAME / "phases" / "02-review.md").read_text(encoding="utf-8")
        for field in ("file:", "line:", "severity:", "confidence:", "what:", "why:", "evidence:", "suggestion:"):
            self.assertIn(field, review, field)
        for level in ("blocker", "major", "minor", "nit", "question"):
            self.assertIn(level, review, level)

    def test_serious_findings_are_challenged_and_refuted_ones_dropped(self):
        verify = (SKILLS / self.NAME / "phases" / "03-verify.md").read_text(encoding="utf-8")
        for phrase in ("every `blocker` and `major`", "confidence below 70", "Remove it from the findings"):
            self.assertIn(phrase, verify)
        for verdict in ("holds", "weakened", "refuted", "unverifiable"):
            self.assertRegex(verify, rf"\|\s*`{verdict}`\s*\|")

    def test_the_parallel_calls_stay_within_the_platform_limit(self):
        from config.settings import MAX_PARALLEL_TASKS
        self.assertIn(f"at most {MAX_PARALLEL_TASKS} at a time", self.skill_md)

    def test_the_verdicts_are_defined(self):
        report = (SKILLS / self.NAME / "phases" / "04-report.md").read_text(encoding="utf-8")
        for verdict in ("Request changes", "Approve with comments", "Approve", "Cannot judge"):
            self.assertIn(verdict, report)

    def test_nothing_is_posted_or_set_up_unasked(self):
        report = (SKILLS / self.NAME / "phases" / "04-report.md").read_text(encoding="utf-8")
        self.assertIn("Offer, do not do", report)
        self.assertIn("only if the user asks", report)

    def test_it_has_a_short_path_for_a_small_low_risk_change(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        self.assertIn("Match the effort to the change", text)
        self.assertIn("Small and low-risk", text)
        self.assertIn("When in doubt, use the full workflow", text)

    def test_it_tells_the_model_to_spend_few_steps_and_fetch_the_diff_once(self):
        text = re.sub(r"\s+", " ", self.skill_md)
        self.assertIn("Steps are limited", text)
        self.assertIn("get the diff once", text)

    def test_the_risk_checklist_exists_and_is_used_by_triage(self):
        self.assertTrue((SKILLS / self.NAME / "checklists" / "risk-areas.md").is_file())
        triage = (SKILLS / self.NAME / "phases" / "01-triage.md").read_text(encoding="utf-8")
        self.assertIn("checklists/risk-areas.md", triage)


class TestTheDelegationToolsMayRunLongEnough(unittest.TestCase):
    """
    Found by the live check of the PR review skill: three reviewers in one parallel_delegate call hit the generic 300 s tool
    timeout, and the dispatcher then re-ran all of them from scratch. delegate_to_agent already had the long timeout for exactly
    this reason; parallel_delegate and coordinate run the same nested engines and need it too.
    """

    def test_every_tool_that_runs_nested_agents_has_the_delegate_timeout(self):
        from config.settings import DELEGATE_TOOL_EXECUTION_TIMEOUT_SECONDS, TOOL_EXECUTION_TIMEOUT_SECONDS
        from tools.default.coordinate_tool import CoordinateTool
        from tools.default.delegate_tool import DelegateToAgentTool
        from tools.default.parallel_delegate_tool import ParallelDelegateTool
        for tool in (DelegateToAgentTool, ParallelDelegateTool, CoordinateTool):
            self.assertEqual(tool.execution_timeout_seconds, DELEGATE_TOOL_EXECUTION_TIMEOUT_SECONDS, tool.__name__)
            self.assertGreater(tool.execution_timeout_seconds, TOOL_EXECUTION_TIMEOUT_SECONDS, tool.__name__)

    def test_the_other_default_tools_keep_the_generic_timeout(self):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        long_running = {"delegate_to_agent", "parallel_delegate", "coordinate",
                        "ask_user",          # UX-03: waits for the user, so its limit is the question's time-out plus a margin
                        "remove_children"}   # P-29: waits for the user's answer to the removal card, the same way
        for name, cls in DefaultToolRegistry.all().items():
            if name not in long_running:
                self.assertIsNone(getattr(cls, "execution_timeout_seconds", None), name)


class TestSeededForNewUsers(unittest.TestCase):
    def test_a_new_user_gets_both_from_the_pack_with_their_files(self):
        # ORG-01 (2026-12-08): default skills are read from the pack (phases included), never copied into the user's folder
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        from core.skills.registry import SkillRegistry
        reg = SkillRegistry(tmp, "u-orch")
        reg.load()
        for name in NAMES:
            meta = reg.get_skill(name)
            self.assertIsNotNone(meta, name)
            self.assertTrue((meta.path / "SKILL.md").is_file(), name)
            self.assertTrue((meta.path / "phases").is_dir(), name)
        self.assertEqual(list(tmp.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
