"""
The packaged-install switch (2026-12-18, P-31): the desktop app sets EVA_STORE_BUILD=1 in an MSIX package.
Two small differences only: user-added tools are off unless EVA_CUSTOM_TOOLS=1 says otherwise, and the agent's environment block
carries one line about what a tool installs for the user (a package redirects writes under AppData into its private storage).
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import unittest
from unittest.mock import patch

BACKEND = pathlib.Path(__file__).resolve().parent.parent
LINE = "Installing things"


def _settings(extra: dict) -> list:
    code = "import config.settings as s; print(s.STORE_BUILD, s.CUSTOM_TOOLS_ENABLED)"
    env = {k: v for k, v in os.environ.items() if k not in ("EVA_STORE_BUILD", "EVA_CUSTOM_TOOLS")}
    env.update(extra)
    out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=180)
    return out.stdout.split()[-2:]


class TestSettings(unittest.TestCase):
    def test_the_defaults_do_not_change_a_regular_build(self):
        self.assertEqual(_settings({}), ["False", "True"])

    def test_a_store_build_turns_user_added_tools_off(self):
        self.assertEqual(_settings({"EVA_STORE_BUILD": "1"}), ["True", "False"])

    def test_it_can_be_turned_back_on_explicitly(self):
        self.assertEqual(_settings({"EVA_STORE_BUILD": "1", "EVA_CUSTOM_TOOLS": "1"}), ["True", "True"])

    def test_the_value_zero_is_not_a_store_build(self):
        self.assertEqual(_settings({"EVA_STORE_BUILD": "0"}), ["False", "True"])


class TestPromptLine(unittest.TestCase):
    def _block(self, store: bool) -> str:
        from config import settings
        from core.execution.worker_context import _build_environment_context
        with patch.object(settings, "STORE_BUILD", store, create=True):
            return _build_environment_context({}, working_folder_kind="project")

    def test_a_regular_build_has_no_extra_line(self):
        self.assertNotIn(LINE, self._block(False))

    def test_a_store_build_tells_the_agent_to_install_into_the_project(self):
        block = self._block(True)
        self.assertIn(LINE, block)
        self.assertIn("virtual environment", block)
        self.assertIn("removed when EVA is uninstalled", block)

    def test_the_line_sits_inside_the_environment_block(self):
        block = self._block(True)
        self.assertTrue(block.startswith("---") and block.rstrip().endswith("---"))
        self.assertLess(block.index("**OS:**"), block.index(LINE))


if __name__ == "__main__":
    unittest.main()
