"""
Backend readiness for a packaged (MSIX) install, where the program folder is read-only (2026-12-14):
eva.env lives in the user's data folder, the custom tools folder moved there (loaded only if it exists, never writable by an agent),
and no path setting of a packaged configuration points into the program folder.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import shutil
import unittest
from types import SimpleNamespace
from unittest.mock import patch

BACKEND = pathlib.Path(__file__).resolve().parent.parent
NL = chr(10)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="eva_store_"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)


class TestEvaEnvLocation(Tmp):

    def test_without_a_data_folder_it_stays_beside_the_code(self):
        from config import env_file
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EVA_CONFIG_DIR", None)
            self.assertEqual(env_file.eva_env_path(), env_file._SHIPPED)

    def test_with_a_data_folder_the_shipped_file_seeds_it_once(self):
        from config import env_file
        shipped = self.dir / "program" / "eva.env"
        shipped.parent.mkdir()
        shipped.write_text("OLLAMA_HOST=http://127.0.0.1:11500" + NL, encoding="utf-8")
        data = self.dir / "data"
        with patch.object(env_file, "_SHIPPED", shipped), patch.dict(os.environ, {"EVA_CONFIG_DIR": str(data)}):
            path = env_file.eva_env_path()
            self.assertEqual(path, data / "eva.env")
            self.assertIn("OLLAMA_HOST", path.read_text(encoding="utf-8"))
            path.write_text("OLLAMA_HOST=changed" + NL, encoding="utf-8")        # the user's own copy is never overwritten
            shipped.write_text("OLLAMA_HOST=newer" + NL, encoding="utf-8")
            self.assertEqual(env_file.eva_env_path().read_text(encoding="utf-8"), "OLLAMA_HOST=changed" + NL)

    def test_a_data_folder_that_cannot_be_written_falls_back_to_the_shipped_file(self):
        from config import env_file
        shipped = self.dir / "eva.env"
        shipped.write_text("A=1" + NL, encoding="utf-8")
        with patch.object(env_file, "_SHIPPED", shipped), patch.dict(os.environ, {"EVA_CONFIG_DIR": str(self.dir / "ro")}), \
                patch("shutil.copy2", side_effect=PermissionError("read-only")):
            self.assertEqual(env_file.eva_env_path(), shipped)

    def test_saving_a_setting_writes_into_the_data_folder_not_the_program_folder(self):
        import api.secrets as secrets
        target = self.dir / "data" / "eva.env"
        target.parent.mkdir()
        with patch.object(secrets, "_ENV_FILE", target), patch.dict(os.environ, {}):
            secrets._write_config("OLLAMA_HOST", "http://127.0.0.1:1")
        self.assertIn("http://127.0.0.1:1", target.read_text(encoding="utf-8"))

    def test_every_user_of_eva_env_reads_and_writes_the_data_folders_copy(self):
        data = self.dir / "data"
        code = ("import config.settings as s, config.env_loader as l, api.secrets as k;"
                "print(s._EVA_ENV_FILE); print(l._EVA_ENV_PATH); print(k._ENV_FILE)")
        env = {**os.environ, "EVA_CONFIG_DIR": str(data), "EVA_LOG_DIR": str(data / "logs")}
        out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=180)
        lines = out.stdout.strip().splitlines()[-3:]
        self.assertEqual(len(lines), 3, out.stderr[-500:])
        for line in lines:
            self.assertEqual(pathlib.Path(line), data / "eva.env")


class TestCustomToolsFolder(Tmp):
    TOOL = NL.join([
        "from pydantic import BaseModel",
        "from core.tools.base import ToolBase, ToolAuthority, ToolResult",
        "from core.tools.registry import custom_tool",
        "class Args(BaseModel):",
        "    x: int = 1",
        "@custom_tool(name='{name}', description='test tool', args_schema=Args)",
        "class T(ToolBase):",
        "    async def run(self, args):",
        "        return ToolResult(result={{'ok': True}})",
        ""])

    def setUp(self):
        super().setUp()
        from core.tools.registry import CustomToolRegistry
        before = dict(CustomToolRegistry._registry)
        self.addCleanup(lambda: (CustomToolRegistry._registry.clear(), CustomToolRegistry._registry.update(before)))
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules) if k.startswith("eva_custom_tools.")])

    def test_a_missing_folder_is_normal_and_quiet(self):
        from core.tools import loader
        with self.assertNoLogs("core.tools.loader", level="WARNING"):
            loader.load_custom_tools_from_directory(self.dir / "nope")
        self.assertFalse((self.dir / "nope").exists())                          # never created

    def test_files_in_the_folder_are_loaded_by_path_and_a_broken_one_does_not_stop_the_rest(self):
        from core.tools import loader
        from core.tools.registry import CustomToolRegistry
        (self.dir / "a_tool.py").write_text(self.TOOL.format(name="store_test_tool_a"), encoding="utf-8")
        (self.dir / "broken.py").write_text("raise RuntimeError('boom')" + NL, encoding="utf-8")
        (self.dir / "_private.py").write_text(self.TOOL.format(name="store_test_tool_private"), encoding="utf-8")
        (self.dir / "z_tool.py").write_text(self.TOOL.format(name="store_test_tool_z"), encoding="utf-8")
        loader.load_custom_tools_from_directory(self.dir)
        names = set(CustomToolRegistry.all())
        self.assertIn("store_test_tool_a", names)
        self.assertIn("store_test_tool_z", names)                              # after the broken one
        self.assertNotIn("store_test_tool_private", names)                     # "_" files are not tools

    def test_the_switch_turns_loading_off(self):
        from core.tools import loader
        calls = []
        with patch("config.settings.CUSTOM_TOOLS_ENABLED", False), patch.object(loader, "load_tools_from_directory"), \
                patch.object(loader, "load_custom_tools_from_directory", side_effect=lambda d: calls.append(d)):
            loader.load_all_tools()
        self.assertEqual(calls, [])
        with patch("config.settings.CUSTOM_TOOLS_ENABLED", True), patch("config.settings.CUSTOM_TOOLS_DIR", str(self.dir)), \
                patch.object(loader, "load_tools_from_directory"), \
                patch.object(loader, "load_custom_tools_from_directory", side_effect=lambda d: calls.append(d)):
            loader.load_all_tools()
        self.assertEqual(calls, [self.dir])

    def test_the_folder_follows_the_data_folder_and_the_overrides(self):
        def setting(env, expr):
            full = {**os.environ, **env}
            for k in ("EVA_CONFIG_DIR", "EVA_CUSTOM_TOOLS_DIR", "EVA_CUSTOM_TOOLS"):
                if k not in env:
                    full.pop(k, None)
            return subprocess.run([sys.executable, "-c", f"import config.settings as s; print({expr})"], cwd=str(BACKEND), env=full,
                                  capture_output=True, text=True, timeout=120).stdout.strip().splitlines()[-1]
        data = str(self.dir / "data")
        self.assertEqual(pathlib.Path(setting({"EVA_CONFIG_DIR": data}, "s.CUSTOM_TOOLS_DIR")), pathlib.Path(data) / "tools" / "custom")
        self.assertEqual(setting({}, "s.CUSTOM_TOOLS_DIR"), str(BACKEND / "tools" / "custom"))
        self.assertEqual(setting({"EVA_CUSTOM_TOOLS_DIR": "D:/my_tools"}, "s.CUSTOM_TOOLS_DIR"), "D:/my_tools")
        self.assertEqual(setting({"EVA_CUSTOM_TOOLS": "0"}, "s.CUSTOM_TOOLS_ENABLED"), "False")

    def test_an_agent_cannot_write_into_it_and_reading_is_free(self):
        from core.tools.base import ToolAuthority
        from core.tools.dispatcher import _defaults_write_denial
        writer = SimpleNamespace(protected_path_args=("path",), authority=ToolAuthority.MUTATING)
        reader = SimpleNamespace(protected_path_args=("path",), authority=ToolAuthority.READ_ONLY)
        inside = str(self.dir / "tools" / "custom" / "evil.py")
        execution = SimpleNamespace(project_workspace=None)
        with patch("config.settings.CUSTOM_TOOLS_DIR", str(self.dir / "tools" / "custom")):
            out = _defaults_write_denial(writer, "write_file", "c1", "u1", "conv", execution, {"path": inside})
            self.assertIn("custom tools folder", out.error_message)
            self.assertTrue(out.metadata["custom_tools_folder"])
            self.assertIsNone(_defaults_write_denial(reader, "read_file", "c1", "u1", "conv", execution, {"path": inside}))
            self.assertIsNone(_defaults_write_denial(writer, "write_file", "c1", "u1", "conv", execution,
                                                     {"path": str(self.dir / "tools" / "other" / "a.py")}))

    def test_a_shell_write_there_asks_as_a_protected_path(self):
        from core.security import protected_paths as pp
        with patch("config.settings.CUSTOM_TOOLS_DIR", str(self.dir / "tools" / "custom")):
            self.assertIn(str(self.dir / "tools" / "custom"), pp.builtin_patterns())
            self.assertIsNotNone(pp.check(str(self.dir / "tools" / "custom" / "x.py"), None))
            self.assertIsNone(pp.check(str(self.dir / "tools" / "other" / "x.py"), None))


class TestNoPathInTheProgramFolderWhenPackaged(Tmp):

    def test_with_a_data_folder_every_path_setting_lands_under_it(self):
        """The packaged app passes EVA_CONFIG_DIR, DATABASE_URL and EVA_LOG_DIR (build/main.js). Everything else must follow."""
        data = self.dir / "data"
        code = ("import config.settings as s, json;"
                "print(json.dumps({k: str(getattr(s, k)) for k in ('EXECUTION_RUNTIME_DIR','TRANSCRIPTS_DIR','LOG_DIR','CUSTOM_TOOLS_DIR')}))")
        env = {**os.environ, "EVA_CONFIG_DIR": str(data), "EVA_LOG_DIR": str(data / "logs"),
               "DATABASE_URL": "sqlite+aiosqlite:///" + str(data / "eva.db").replace("\\", "/")}
        for k in ("EVA_EXECUTION_RUNTIME_DIR", "EVA_TRANSCRIPTS_DIR", "EVA_CUSTOM_TOOLS_DIR"):
            env.pop(k, None)
        out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=120)
        import json
        paths = json.loads(out.stdout.strip().splitlines()[-1])
        for name, value in paths.items():
            self.assertTrue(pathlib.Path(value).resolve().is_relative_to(data.resolve()), f"{name} = {value} is not under the data folder")


class TestShellStartsInTheWorkspace(Tmp):

    def test_a_shell_with_no_folder_given_starts_in_the_workspace_never_the_program_folder(self):
        from core.shell.executor import ShellExecutor
        with patch("utils.workspace.get_user_workspace", return_value=str(self.dir)):
            self.assertEqual(ShellExecutor._resolve_cwd(explicit=None, session_cwd="", user_id="u", conversation_id=None,
                                                        project_workspace=None), str(self.dir))
        with patch("utils.workspace.get_conversation_dir", return_value=str(self.dir / "c")):
            self.assertEqual(ShellExecutor._resolve_cwd(explicit=None, session_cwd="", user_id="u", conversation_id="c1",
                                                        project_workspace=None), str(self.dir / "c"))
        self.assertEqual(ShellExecutor._resolve_cwd(explicit=None, session_cwd="", user_id="u", conversation_id="c1",
                                                    project_workspace=str(self.dir / "proj")), str(self.dir / "proj"))


if __name__ == "__main__":
    unittest.main()
