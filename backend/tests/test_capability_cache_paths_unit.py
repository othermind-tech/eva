# tests/test_capability_cache_paths_unit.py
"""
The installed app's live test (2026-12-14) found two small backend problems, both covered here.

1. The provider capability caches (`models_cache.json`) were written into the program folder, which a machine-wide install does
   not let the user write ("Permission denied: C:\\Program Files\\EVA\\...\\openai\\models_cache.json"). The refresh was then lost on
   every start, and the first provider that failed stopped the others. Now a refresh is written under the data folder
   (EVA_CONFIG_DIR) when there is one; the copy shipped with the program is only read, and the later of the two (by
   `__meta__.last_updated`) is used, so a new program version's data is not hidden by an old refresh.
2. passlib 1.7.4 logs "(trapped) error reading bcrypt version" with a traceback on the first hash when bcrypt is 4.1 or later.
   Hashing works; only that one message is dropped, other passlib warnings still show.

Run with:
    pytest tests/test_capability_cache_paths_unit.py -v
"""

from __future__ import annotations

import json
import logging
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import core.providers.capability_registry as cr

BACKEND = pathlib.Path(__file__).resolve().parent.parent


def _cap(provider: str, model: str, ctx: int, tcr=None):
    return cr._make_capability(provider, model, {"max_context_tokens": ctx, "tool_call_reliability": tcr})


def _file(path: pathlib.Path, models: dict, when: str, provider: str = "openai") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"__meta__": {"provider": provider, "last_updated": when}, "__provider__": {}}
    body.update({name: {"max_context_tokens": ctx} for name, ctx in models.items()})
    path.write_text(json.dumps(body), encoding="utf-8")


def _tree(root: pathlib.Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class Tmp(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = pathlib.Path(td.name)
        self.shipped = self.dir / "program" / "providers" / "capability"
        self.data = self.dir / "userdata"
        saved_registry, saved_caps = dict(cr._registry), dict(cr._provider_caps)
        self.addCleanup(lambda: (cr._registry.clear(), cr._registry.update(saved_registry),
                                 cr._provider_caps.clear(), cr._provider_caps.update(saved_caps)))
        cr._registry.clear()
        cr._provider_caps.clear()
        patcher = patch.object(cr, "_CAPABILITY_BASE_PATH", self.shipped)
        patcher.start()
        self.addCleanup(patcher.stop)

    def with_data_folder(self, value):
        p = patch("config.settings.EVA_CONFIG_DIR", value)
        p.start()
        self.addCleanup(p.stop)


class TestRefreshIsWrittenUnderTheDataFolder(Tmp):

    def test_with_a_data_folder_nothing_is_written_into_the_program_folder(self):
        _file(self.shipped / "openai" / "models_cache.json", {"gpt-a": 1000}, "2026-01-01T00:00:00+00:00")
        before = _tree(self.shipped.parent.parent)
        self.with_data_folder(str(self.data))
        cr._register(_cap("openai", "gpt-a", 5000))
        cr._register(_cap("groq", "llama-a", 7000))
        cr._write_json_caches()
        self.assertEqual(_tree(self.shipped.parent.parent), before)                      # the program folder is untouched
        for provider in ("openai", "groq"):
            written = json.loads((self.data / "capability" / provider / "models_cache.json").read_text(encoding="utf-8"))
            self.assertEqual(written["__meta__"]["provider"], provider)

    def test_without_a_data_folder_it_is_written_beside_the_code_as_before(self):
        self.with_data_folder(None)
        cr._register(_cap("openai", "gpt-a", 5000))
        cr._write_json_caches()
        self.assertTrue((self.shipped / "openai" / "models_cache.json").exists())
        self.assertFalse(self.data.exists())

    def test_one_provider_that_cannot_be_written_does_not_stop_the_others(self):
        self.with_data_folder(str(self.data))
        for provider in ("anthropic", "groq", "openai"):
            cr._register(_cap(provider, "m", 100))
        real = pathlib.Path.write_text

        def flaky(path, *a, **k):
            if "groq" in path.parts:
                raise PermissionError(13, "Permission denied")
            return real(path, *a, **k)

        with patch.object(pathlib.Path, "write_text", flaky), self.assertLogs("core.providers.capability_registry", level="WARNING"):
            cr._write_json_caches()
        self.assertTrue((self.data / "capability" / "anthropic" / "models_cache.json").exists())
        self.assertTrue((self.data / "capability" / "openai" / "models_cache.json").exists())     # after the failed one
        self.assertFalse((self.data / "capability" / "groq" / "models_cache.json").exists())

    def test_the_first_refresh_keeps_a_hand_set_flag_from_the_shipped_copy(self):
        path = self.shipped / "openai" / "models_cache.json"
        _file(path, {"gpt-a": 1000}, "2026-01-01T00:00:00+00:00")
        body = json.loads(path.read_text(encoding="utf-8"))
        body["gpt-a"]["tool_call_reliability"] = "low"
        path.write_text(json.dumps(body), encoding="utf-8")
        self.with_data_folder(str(self.data))
        cr._register(_cap("openai", "gpt-a", 5000, tcr=None))                              # LiteLLM knows nothing of the flag
        cr._write_json_caches()
        written = json.loads((self.data / "capability" / "openai" / "models_cache.json").read_text(encoding="utf-8"))
        self.assertEqual(written["gpt-a"]["tool_call_reliability"], "low")


class TestTheNewerCopyIsRead(Tmp):

    def load(self):
        cr._build_from_local()
        return cr.get_model("openai", "gpt-a")

    def test_a_refresh_in_the_data_folder_wins_over_the_older_shipped_copy(self):
        _file(self.shipped / "openai" / "models_cache.json", {"gpt-a": 1000}, "2026-01-01T00:00:00+00:00")
        _file(self.data / "capability" / "openai" / "models_cache.json", {"gpt-a": 2000}, "2026-06-01T00:00:00+00:00")
        self.with_data_folder(str(self.data))
        self.assertEqual(self.load().max_context_tokens, 2000)

    def test_a_newer_program_copy_wins_over_an_old_refresh(self):
        _file(self.shipped / "openai" / "models_cache.json", {"gpt-a": 3000}, "2027-01-01T00:00:00+00:00")
        _file(self.data / "capability" / "openai" / "models_cache.json", {"gpt-a": 2000}, "2026-06-01T00:00:00+00:00")
        self.with_data_folder(str(self.data))
        self.assertEqual(self.load().max_context_tokens, 3000)

    def test_a_broken_data_copy_falls_back_to_the_shipped_one(self):
        _file(self.shipped / "openai" / "models_cache.json", {"gpt-a": 1000}, "2026-01-01T00:00:00+00:00")
        broken = self.data / "capability" / "openai" / "models_cache.json"
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json", encoding="utf-8")
        self.with_data_folder(str(self.data))
        with self.assertLogs("core.providers.capability_registry", level="WARNING"):
            self.assertEqual(self.load().max_context_tokens, 1000)

    def test_only_a_data_copy_is_enough(self):
        _file(self.data / "capability" / "openai" / "models_cache.json", {"gpt-a": 2000}, "2026-06-01T00:00:00+00:00")
        self.with_data_folder(str(self.data))
        self.assertEqual(self.load().max_context_tokens, 2000)

    def test_a_file_with_no_timestamp_loses_to_one_with_a_timestamp(self):
        stamped = self.shipped / "openai" / "models_cache.json"
        _file(stamped, {"gpt-a": 1000}, "2026-01-01T00:00:00+00:00")
        bare = self.data / "capability" / "openai" / "models_cache.json"
        bare.parent.mkdir(parents=True)
        bare.write_text(json.dumps({"gpt-a": {"max_context_tokens": 9}}), encoding="utf-8")
        self.with_data_folder(str(self.data))
        self.assertEqual(self.load().max_context_tokens, 1000)


class TestPasslibVersionNoise(unittest.TestCase):

    def test_only_the_bcrypt_version_message_is_dropped(self):
        import core.auth.security  # noqa: F401  (installs the filter)
        log = logging.getLogger("passlib.handlers.bcrypt")
        with self.assertNoLogs(log, level="WARNING"):
            log.warning("(trapped) error reading bcrypt version", exc_info=False)
        with self.assertLogs(log, level="WARNING"):
            log.warning("some other passlib bcrypt warning")

    def test_a_real_hash_on_this_install_logs_no_version_error(self):
        import bcrypt
        if hasattr(bcrypt, "__about__"):
            self.skipTest("this bcrypt still has __about__, so passlib has nothing to trap")
        code = ("import logging, sys; logging.basicConfig(stream=sys.stdout, level=logging.WARNING);"
                "from core.auth.security import hash_password, verify_password;"
                "h = hash_password('a-test-password'); print('OK', verify_password('a-test-password', h))")
        out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), capture_output=True, text=True, timeout=180)
        self.assertIn("OK True", out.stdout, out.stderr[-500:])
        self.assertNotIn("error reading bcrypt version", out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
