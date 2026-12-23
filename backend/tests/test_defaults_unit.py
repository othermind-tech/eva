"""
EVA's defaults (ORG-01, decisions of 2026-12-08): one pack (backend/defaults/ with its manifest), internal ids with plain names,
a per-user registry that keeps a deleted default deleted, the sync (install, update keeping the user's settings, retire, clashes, and the
conversion of earlier copies), read-only defaults with a few settings, copy to edit, delete and restore, reserved names, the API, the
model's tools, delegation to a turned-off agent, and writes into the pack refused.

On the real test database and a real user folder; a modified pack is a real pack folder in a temporary directory.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import tempfile
import time
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from core.defaults import pack as P
from core.defaults import rules as R
from core.defaults import state as S
from core.defaults import sync as Y
from utils.workspace import get_user_skills_dir

BACKEND = pathlib.Path(__file__).resolve().parent.parent


async def new_user(prefix="df"):
    from core.db.models import User
    from core.db.session import AsyncSessionLocal
    user = f"{prefix}{uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as db:
        db.add(User(id=user, email=f"{user}@t.local", username=user, password_hash="x"))
        await db.commit()
    return user


def make_pack(root: pathlib.Path, *, agents=(), skills=(), mcps=()) -> P.Pack:
    """A real pack folder: agents and mcps as (name, yaml text), skills as (name, SKILL.md text[, zipped])."""
    items = []
    (root / "agents").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(exist_ok=True)
    (root / "mcps").mkdir(exist_ok=True)
    for name, text in agents:
        (root / "agents" / f"{name}.yaml").write_text(text, encoding="utf-8")
        items.append({"kind": "agent", "name": name, "path": f"agents/{name}.yaml"})
    for entry in skills:
        name, text = entry[0], entry[1]
        if len(entry) > 2 and entry[2]:
            with zipfile.ZipFile(root / "skills" / f"{name}.skill", "w") as z:
                z.writestr("SKILL.md", text)
                z.writestr("phases/one.md", "step one")
            items.append({"kind": "skill", "name": name, "path": f"skills/{name}.skill"})
        else:
            (root / "skills" / name).mkdir(exist_ok=True)
            (root / "skills" / name / "SKILL.md").write_text(text, encoding="utf-8")
            items.append({"kind": "skill", "name": name, "path": f"skills/{name}"})
    for name, text in mcps:
        (root / "mcps" / f"{name}.yaml").write_text(text, encoding="utf-8")
        items.append({"kind": "mcp", "name": name, "path": f"mcps/{name}.yaml"})
    (root / "manifest.json").write_text(json.dumps({"format": 1, "items": items}), encoding="utf-8")
    return P.load(root)


def agent_yaml(name, prompt="Do the job.", tools=("read_file",), max_steps=6, description="A helper."):
    L = chr(10)
    return (f"name: {name}" + L + f"description: {description}" + L + f"max_steps: {max_steps}" + L + "tools:" + L
            + "".join(f"  - {t}" + L for t in tools) + "system_prompt: |" + L + f"  {prompt}" + L)


def skill_md(name, body="Use it well."):
    L = chr(10)
    return "---" + L + f"name: {name}" + L + f'description: "The {name} skill."' + L + "---" + L + L + body + L


class Env(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.user = await new_user()
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-pack-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.events = []

        async def publish(user_id, payload):
            if user_id == self.user:
                self.events.append(payload)
        from core.broker import local_broker
        p = patch.object(local_broker, "publish_event", new=publish)
        p.start()
        self.addCleanup(p.stop)

    def use(self, pack):
        p = patch.object(P, "current", return_value=pack)
        p.start()
        self.addCleanup(p.stop)
        return pack

    async def agent(self, name):
        from core.agents.registry import subagent_registry
        return await subagent_registry.get(self.user, name)

    def entry(self, kind, name):
        return S.entry(self.user, P.item_id(kind, name)) or {}


# ---------------------------------------------------------------------------------------------------------------------
# 1. the shipped pack
# ---------------------------------------------------------------------------------------------------------------------

class TestTheShippedPack(unittest.TestCase):

    def test_it_loads_whole_with_every_default(self):
        pack = P.load()
        self.assertEqual(pack.problems, [])
        self.assertEqual((len(pack.of("agent")), len(pack.of("skill")), len(pack.of("mcp"))), (14, 19, 1))
        self.assertEqual(pack.get("agent", "critic").id, "eva-default:agent:critic")
        self.assertEqual(pack.get("mcp", "playwright").data["transport"], "stdio")

    def test_the_manifest_and_the_folders_agree(self):
        manifest = json.loads((BACKEND / "defaults" / "manifest.json").read_text(encoding="utf-8"))
        listed = {i["path"] for i in manifest["items"]}
        on_disk = ({f"agents/{f.name}" for f in (BACKEND / "defaults" / "agents").glob("*.yaml")}
                   | {f"skills/{d.name}" for d in (BACKEND / "defaults" / "skills").iterdir() if d.is_dir() or d.suffix == ".skill"}
                   | {f"mcps/{f.name}" for f in (BACKEND / "defaults" / "mcps").glob("*.yaml")})
        self.assertEqual(listed, on_disk)

    def test_plain_names_and_eva_is_reserved(self):
        for item in P.load().items:
            self.assertIsNone(P.name_problem(item.name), item.name)
            self.assertFalse(item.name.startswith("eva-"))
        self.assertIn("reserved", P.name_problem("eva-mine"))
        for bad in ("Has-Caps", "under_score", "-start", "a", "x" * 65, None):
            self.assertIsNotNone(P.name_problem(bad), bad)

    def test_the_old_folders_are_gone(self):
        for old in ("default_agents", "default_mcps", "skills"):
            self.assertFalse((BACKEND / old).exists(), old)


class TestPackReading(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="eva-pack-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_version_is_the_content_and_line_endings_do_not_count(self):
        a_root, b_root = self.tmp / "a", self.tmp / "b"
        make_pack(a_root, agents=[("helper", agent_yaml("helper"))])
        make_pack(b_root, agents=[("helper", agent_yaml("helper"))])
        text = agent_yaml("helper").encode("utf-8")
        (a_root / "agents" / "helper.yaml").write_bytes(text)                                    # LF
        (b_root / "agents" / "helper.yaml").write_bytes(text.replace(b"\n", b"\r\n"))          # CRLF, as a Windows checkout
        a = P.load(a_root)
        self.assertEqual(a.get("agent", "helper").version, P.load(b_root).get("agent", "helper").version)
        c = make_pack(self.tmp / "c", agents=[("helper", agent_yaml("helper", prompt="Other."))])
        self.assertNotEqual(a.get("agent", "helper").version, c.get("agent", "helper").version)

    def test_a_wrong_item_is_named_and_the_rest_still_loads(self):
        root = self.tmp / "p"
        pack = make_pack(root, agents=[("good", agent_yaml("good")), ("bad", agent_yaml("not-bad"))], skills=[("eva-x", skill_md("eva-x"))])
        self.assertEqual([i.name for i in pack.items], ["good"])
        self.assertEqual(len(pack.problems), 2)

    def test_a_zipped_skill_is_opened_once_into_the_cache_never_over_the_pack(self):
        pack = make_pack(self.tmp / "p", skills=[("zipped", skill_md("zipped"), True)])
        item = pack.get("skill", "zipped")
        with patch.object(P, "cache_dir", return_value=self.tmp / "cache"):
            folder = P.skill_folder(item)
            self.assertTrue((folder / "phases" / "one.md").is_file())
            self.assertTrue(folder.is_relative_to(self.tmp / "cache"))
            self.assertEqual(P.skill_folder(item), folder)
        self.assertEqual(list((self.tmp / "p" / "skills").iterdir()), [self.tmp / "p" / "skills" / "zipped.skill"])

    def test_a_zip_that_writes_outside_its_folder_is_refused(self):
        root = self.tmp / "p"
        make_pack(root, skills=[("evil", skill_md("evil"), True)])
        with zipfile.ZipFile(root / "skills" / "evil.skill", "a") as z:
            z.writestr("../../escape.txt", "x")
        item = P.load(root).get("skill", "evil")
        with patch.object(P, "cache_dir", return_value=self.tmp / "cache"), self.assertRaises(ValueError):
            P.skill_folder(item)
        self.assertFalse((self.tmp / "escape.txt").exists())


# ---------------------------------------------------------------------------------------------------------------------
# 2. the registry
# ---------------------------------------------------------------------------------------------------------------------

class TestTheRegistry(unittest.TestCase):

    def test_entries_settings_merge_and_removal(self):
        user = f"st{uuid.uuid4().hex[:8]}"
        self.assertEqual(S.read(user), {})
        S.update(user, "eva-default:agent:a", state=S.INSTALLED, version="v1")
        S.update(user, "eva-default:agent:a", settings={"model": "m"})
        S.update(user, "eva-default:agent:a", settings={"enabled": False})
        self.assertEqual(S.entry(user, "eva-default:agent:a")["settings"], {"model": "m", "enabled": False})
        S.update(user, "eva-default:agent:a", settings=None)
        self.assertEqual(S.entry(user, "eva-default:agent:a")["settings"], {})
        S.update(user, "eva-default:skill:s", state=S.DELETED)
        S.update(user, "eva-default:skill:t", state=S.INSTALLED, settings={"enabled": False})
        S.update(user, "eva-default:skill:u", state=S.INSTALLED)
        self.assertEqual(S.hidden_skills(user), {"s", "t"})
        S.remove(user, "eva-default:skill:s")
        self.assertNotIn("eva-default:skill:s", S.read(user))

    def test_a_batch_writes_once_and_keeps_a_change_made_elsewhere(self):
        user = f"st{uuid.uuid4().hex[:8]}"
        S.update(user, "eva-default:agent:keep", state=S.INSTALLED)
        writes = []
        real_write = S.write
        with patch.object(S, "write", side_effect=lambda u, items: (writes.append(1), real_write(u, items))):
            with S.batch(user):
                S.update(user, "eva-default:agent:a", state=S.INSTALLED, version="v1")
                S.update(user, "eva-default:agent:b", state=S.DELETED)
                S.remove(user, "eva-default:agent:keep")
                self.assertEqual(set(S.read(user)), {"eva-default:agent:a", "eva-default:agent:b"})
                items = S._read_file(user)
                items["eva-default:skill:elsewhere"] = {"state": S.DELETED}
                real_write(user, items)                                          # someone else wrote meanwhile
                with S.batch(user):                                              # a nested batch joins the outer one
                    S.update(user, "eva-default:agent:c", state=S.INSTALLED)
        self.assertEqual(len(writes), 1)
        self.assertEqual(set(S.read(user)), {"eva-default:agent:a", "eva-default:agent:b", "eva-default:agent:c",
                                             "eva-default:skill:elsewhere"})

    def test_a_broken_file_reads_as_empty(self):
        user = f"st{uuid.uuid4().hex[:8]}"
        S._path(user).parent.mkdir(parents=True, exist_ok=True)
        S._path(user).write_text("{not json", encoding="utf-8")
        self.assertEqual(S.read(user), {})


# ---------------------------------------------------------------------------------------------------------------------
# 3. the sync: agents
# ---------------------------------------------------------------------------------------------------------------------

class TestSyncAgents(Env):

    async def test_a_new_user_gets_every_default_and_a_second_sync_changes_nothing(self):
        first = await Y.sync_user(self.user)
        self.assertEqual(first["errors"], [])
        self.assertEqual(sum(1 for x in first["installed"] if x.startswith("agent ")), 14)
        critic = await self.agent("critic")
        self.assertTrue(critic.is_default and critic.enabled)
        second = await Y.sync_user(self.user)
        self.assertEqual((second["installed"], second["updated"]), ([], []))

    async def test_a_pack_update_keeps_the_users_settings(self):
        self.use(make_pack(self.tmp / "v1", agents=[("helper", agent_yaml("helper"))]))
        await Y.sync_user(self.user)
        R.remember_settings(self.user, "agent", "helper", {"model": "cheap-model", "enabled": False})
        self.use(make_pack(self.tmp / "v2", agents=[("helper", agent_yaml("helper", prompt="Do it better.", tools=("read_file", "find_files")))]))
        res = await Y.sync_user(self.user)
        self.assertEqual(res["updated"], ["agent helper"])
        row = await self.agent("helper")
        self.assertEqual((row.system_prompt.strip(), sorted(row.tools), row.model, row.enabled),
                         ("Do it better.", ["find_files", "read_file"], "cheap-model", False))

    async def test_a_deleted_default_stays_deleted(self):
        self.use(make_pack(self.tmp / "v1", agents=[("helper", agent_yaml("helper"))]))
        await Y.sync_user(self.user)
        await R.delete_default(self.user, "agent", "helper")
        self.assertIsNone(await self.agent("helper"))
        self.use(make_pack(self.tmp / "v2", agents=[("helper", agent_yaml("helper", prompt="New."))]))
        await Y.sync_user(self.user)
        self.assertIsNone(await self.agent("helper"))
        self.assertEqual(self.entry("agent", "helper")["state"], S.DELETED)

    async def test_a_users_own_agent_with_the_name_is_kept_and_they_are_told(self):
        from core.agents.registry import subagent_registry
        self.use(make_pack(self.tmp / "v1", agents=[("helper", agent_yaml("helper"))]))
        await Y.sync_user(self.user)
        await subagent_registry.upsert(self.user, {"name": "pdf", "system_prompt": "mine"})
        self.use(make_pack(self.tmp / "v2", agents=[("helper", agent_yaml("helper")), ("pdf", agent_yaml("pdf"))]))
        res = await Y.sync_user(self.user)
        self.assertEqual(res["clashes"], ["agent pdf"])
        row = await self.agent("pdf")
        self.assertEqual((row.system_prompt, row.is_default), ("mine", False))
        self.assertEqual(self.entry("agent", "pdf")["state"], S.CLASH)
        [told] = [e for e in self.events if e["event"] == "defaults.clash"]
        self.assertIn("You have your own pdf", told["summary"])
        await subagent_registry.delete(self.user, "pdf")                        # they rename theirs away: the default arrives
        res = await Y.sync_user(self.user)
        self.assertEqual(res["installed"], ["agent pdf"])

    async def test_a_default_dropped_from_the_pack_is_retired_and_a_copy_stays(self):
        from core.agents.registry import subagent_registry
        self.use(make_pack(self.tmp / "v1", agents=[("helper", agent_yaml("helper")), ("old", agent_yaml("old"))]))
        await Y.sync_user(self.user)
        await subagent_registry.upsert(self.user, {"name": "old-copy", "system_prompt": "x"})
        self.use(make_pack(self.tmp / "v2", agents=[("helper", agent_yaml("helper"))]))
        res = await Y.sync_user(self.user)
        self.assertEqual(res["retired"], ["agent old"])
        self.assertIsNone(await self.agent("old"))
        self.assertIsNotNone(await self.agent("old-copy"))
        self.assertNotIn(P.item_id("agent", "old"), S.read(self.user))


class TestConvertingEarlierCopies(Env):
    """The first sync after this change: an earlier copy of a default becomes the default, or, if the user edited it, their own."""

    async def seed_old_row(self, name, *, prompt, updated_later=False, model=None):
        from sqlalchemy import update
        from core.agents.registry import subagent_registry
        from core.db.models import SubagentConfig
        from core.db.session import AsyncSessionLocal
        await subagent_registry.upsert(self.user, {"name": name, "system_prompt": prompt, "tools": ["read_file"], "max_steps": 6,
                                                   "description": "A helper.", "is_default": True, "model": model})
        if updated_later:
            async with AsyncSessionLocal() as db:
                row = (await db.execute(SubagentConfig.__table__.select().where(SubagentConfig.name == name,
                                                                                 SubagentConfig.user_id == self.user))).first()
                await db.execute(update(SubagentConfig).where(SubagentConfig.id == row.id).values(
                    updated_at=row.created_at + timedelta(minutes=5)))
                await db.commit()

    async def test_an_unedited_older_copy_becomes_the_default_and_its_model_choice_is_kept(self):
        self.use(make_pack(self.tmp / "p", agents=[("helper", agent_yaml("helper", prompt="Newer prompt."))]))
        await self.seed_old_row("helper", prompt="Older prompt.", model="my-model")
        res = await Y.sync_user(self.user)
        self.assertEqual(res["converted"], ["agent helper"])
        row = await self.agent("helper")
        self.assertEqual((row.system_prompt.strip(), row.model, row.is_default), ("Newer prompt.", "my-model", True))
        self.assertEqual(self.entry("agent", "helper")["settings"], {"model": "my-model"})

    async def test_an_edited_copy_becomes_the_users_own_and_the_default_is_put_back(self):
        self.use(make_pack(self.tmp / "p", agents=[("helper", agent_yaml("helper", prompt="Pack prompt."))]))
        await self.seed_old_row("helper", prompt="My own prompt.", updated_later=True)
        res = await Y.sync_user(self.user)
        self.assertEqual(res["kept_as_own"], ["agent helper -> helper-edited"])
        mine = await self.agent("helper-edited")
        self.assertEqual((mine.system_prompt, mine.is_default), ("My own prompt.", False))
        self.assertEqual((await self.agent("helper")).system_prompt.strip(), "Pack prompt.")

    async def test_skills_an_untouched_copy_goes_and_an_edited_one_is_kept_renamed(self):
        self.use(make_pack(self.tmp / "p", skills=[("plain", skill_md("plain")), ("tuned", skill_md("tuned"))]))
        user_dir = get_user_skills_dir(self.user)
        for name in ("plain", "tuned"):
            (user_dir / name).mkdir()
            (user_dir / name / "SKILL.md").write_text(skill_md(name, "An older text."), encoding="utf-8")
            old = time.time() - 3600
            os.utime(user_dir / name / "SKILL.md", (old, old))             # copied with its own (older) time, as copytree did
        (user_dir / "tuned" / "SKILL.md").write_text(skill_md("tuned", "My edit."), encoding="utf-8")   # edited after the copy
        future = time.time() + 60
        os.utime(user_dir / "tuned" / "SKILL.md", (future, future))
        res = await Y.sync_user(self.user, kinds=("skill",))
        self.assertEqual(res["converted"], ["skill plain"])
        self.assertEqual(res["kept_as_own"], ["skill tuned -> tuned-edited"])
        self.assertFalse((user_dir / "plain").exists())
        self.assertIn("name: tuned-edited", (user_dir / "tuned-edited" / "SKILL.md").read_text(encoding="utf-8"))
        from core.skills.registry import get_skill_registry, is_default
        reg = get_skill_registry(self.user)
        self.assertTrue(is_default(reg.get_skill("tuned")) and not is_default(reg.get_skill("tuned-edited")))


# ---------------------------------------------------------------------------------------------------------------------
# 4. skills from the pack
# ---------------------------------------------------------------------------------------------------------------------

class TestSkills(Env):

    def registry(self):
        from core.skills.registry import get_skill_registry, reset_skill_registry
        reset_skill_registry(self.user)
        return get_skill_registry(self.user)

    async def test_defaults_are_read_from_the_pack_and_never_copied(self):
        await Y.sync_user(self.user, kinds=("skill",))
        reg = self.registry()
        meta = reg.get_skill("adr-writer")
        self.assertTrue(meta.path.is_relative_to(P.PACK_DIR))
        self.assertEqual(list(get_user_skills_dir(self.user).iterdir()), [])

    async def test_turned_off_is_listed_but_never_offered_and_deleted_is_gone(self):
        await Y.sync_user(self.user, kinds=("skill",))
        S.update(self.user, P.item_id("skill", "adr-writer"), settings={"enabled": False})
        await R.delete_default(self.user, "skill", "python-helper")
        reg = self.registry()
        self.assertIsNotNone(reg.get_skill("adr-writer"))
        self.assertIsNone(reg.get_skill("python-helper"))
        block = reg.build_available_skills_block("")
        self.assertNotIn("adr-writer", block)
        self.assertIn("web-search-methodology", block)
        res = await Y.sync_user(self.user, kinds=("skill",))
        self.assertIsNone(self.registry().get_skill("python-helper"))       # stays deleted
        self.assertEqual(res["installed"], [])

    async def test_a_zipped_default_skill_is_served_from_the_cache(self):
        self.use(make_pack(self.tmp / "p", skills=[("zipped", skill_md("zipped"), True)]))
        with patch.object(P, "cache_dir", return_value=self.tmp / "cache"):
            await Y.sync_user(self.user, kinds=("skill",))
            meta = self.registry().get_skill("zipped")
        # the loader resolves the skill's folder; the temp folder may be reached through a link or a short name
        self.assertTrue(meta.path.is_relative_to((self.tmp / "cache").resolve()))


# ---------------------------------------------------------------------------------------------------------------------
# 5. the rules, the API and the model's tools
# ---------------------------------------------------------------------------------------------------------------------

class TestRules(Env):

    def test_names(self):
        self.assertIn("reserved for EVA", R.own_name_refusal("agent", "eva-helper"))
        self.assertIn("reserved for it", R.own_name_refusal("agent", "critic"))
        self.assertIsNone(R.own_name_refusal("agent", "my-critic"))
        self.assertIsNone(R.own_name_refusal("skill", "critic"))                 # names are per kind
        self.assertIsNone(R.own_name_refusal("mcp", "server_a"))                 # a kind keeps its own format for the user's items
        self.assertIn("reserved for it", R.own_name_refusal("agent", "Critic"))  # letter case does not matter
        self.assertIn("reserved for EVA", R.own_name_refusal("mcp", "EVA-tool"))
        with self.assertRaises(R.DefaultsError) as err:
            R.check_own_name("skill", "adr-writer")
        self.assertEqual(err.exception.status, 409)

    def test_settings_changes(self):
        current = {"name": "critic", "system_prompt": "p", "model": None, "tools": ["a", "b"], "max_steps": 6}
        self.assertEqual(R.settings_changes("agent", {"model": "m", "tools": ["b", "a"], "system_prompt": "p"}, current), {"model": "m"})
        with self.assertRaises(R.DefaultsError) as err:
            R.settings_changes("agent", {"system_prompt": "mine"}, current)
        self.assertIn("refused: system_prompt", str(err.exception))
        with self.assertRaises(R.DefaultsError):
            R.settings_changes("mcp", {"args": ["x"]}, {"name": "playwright", "args": []})
        self.assertEqual(R.settings_changes("mcp", {"enabled": True}, {"name": "playwright", "enabled": False}), {"enabled": True})

    async def test_restore_puts_a_deleted_default_back_and_clears_settings(self):
        await Y.sync_user(self.user, kinds=("agent",))
        R.remember_settings(self.user, "agent", "critic", {"model": "m"})
        await R.delete_default(self.user, "agent", "critic")
        out = await R.restore_default(self.user, "agent", "critic")
        self.assertEqual(out["state"], S.INSTALLED)
        row = await self.agent("critic")
        self.assertTrue(row.is_default and row.model is None)
        self.assertEqual(self.entry("agent", "critic")["settings"], {})
        with self.assertRaises(R.DefaultsError) as err:
            await R.restore_default(self.user, "agent", "no-such-default")
        self.assertEqual(err.exception.status, 404)


class TestAgentsApi(Env):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await Y.sync_user(self.user, kinds=("agent",))
        self.auth = {"user_id": self.user}

    def body(self, **over):
        from api.agents import SubagentConfigRequest
        return SubagentConfigRequest(**{"name": "critic", **over})

    async def test_reserved_names_are_refused_on_create_and_clone(self):
        from api import agents
        for name, code in (("eva-mine", 400), ("critic", 409), ("testing-agent", 409)):
            with self.subTest(name=name), self.assertRaises(HTTPException) as err:
                await agents.upsert_agent(self.body(name=name, system_prompt="x"), auth=self.auth)
            self.assertEqual(err.exception.status_code, code)
        with self.assertRaises(HTTPException) as err:
            await agents.clone_agent("critic", agents.CloneRequest(new_name="eva-critic"), auth=self.auth)
        self.assertEqual(err.exception.status_code, 400)
        out = await agents.clone_agent("critic", agents.CloneRequest(new_name="my-critic"), auth=self.auth)
        self.assertEqual((out.name, out.is_default, out.default_id), ("my-critic", False, None))

    async def test_a_default_takes_its_settings_and_nothing_else(self):
        from api import agents
        with self.assertRaises(HTTPException) as err:
            await agents.update_agent("critic", self.body(system_prompt="mine"), auth=self.auth)
        self.assertEqual(err.exception.status_code, 400)
        self.assertIn("clone", err.exception.detail)
        with patch.object(agents, "validate_provider_override", side_effect=lambda p, m, **k: p):
            out = await agents.update_agent("critic", self.body(max_steps=9, enabled=False), auth=self.auth)
        self.assertEqual((out.max_steps, out.enabled, out.is_default, out.default_id), (9, False, True, "eva-default:agent:critic"))
        self.assertEqual(self.entry("agent", "critic")["settings"], {"max_steps": 9, "enabled": False})
        await Y.sync_user(self.user, kinds=("agent",))
        self.assertEqual((await self.agent("critic")).max_steps, 9)

    async def test_delete_and_reset(self):
        from api import agents
        await agents.update_agent("critic", self.body(max_steps=9), auth=self.auth)
        out = await agents.reset_agent("critic", auth=self.auth)
        self.assertNotEqual(out.max_steps, 9)
        self.assertEqual((await agents.delete_agent("critic", auth=self.auth))["status"], "deleted")
        self.assertEqual(self.entry("agent", "critic")["state"], S.DELETED)
        await Y.sync_user(self.user, kinds=("agent",))
        self.assertIsNone(await self.agent("critic"))


class TestSkillsApi(Env):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        # a copy of the shipped pack: these tests try to write into a default skill, and a broken build must not damage the real one
        shutil.copytree(P.PACK_DIR, self.tmp / "pack")
        for patcher in (patch.object(P, "PACK_DIR", self.tmp / "pack"), patch.object(P, "current", return_value=P.load(self.tmp / "pack"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        await Y.sync_user(self.user, kinds=("skill",))
        from core.skills.registry import reset_skill_registry
        reset_skill_registry(self.user)
        self.auth = {"user_id": self.user}

    async def test_create_and_upload_with_a_reserved_name_are_refused(self):
        import io
        from api import skills
        with self.assertRaises(HTTPException) as err:
            await skills.create_skill(skills.SkillCreateRequest(name="adr-writer", content=skill_md("adr-writer")), auth=self.auth)
        self.assertEqual(err.exception.status_code, 409)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("SKILL.md", skill_md("eva-thing"))
        upload = SimpleNamespace(filename="eva-thing.skill", read=AsyncMock(return_value=buf.getvalue()))
        with self.assertRaises(HTTPException) as err:
            await skills.install_skill_zip(file=upload, auth=self.auth)
        self.assertEqual(err.exception.status_code, 400)
        self.assertFalse((get_user_skills_dir(self.user) / "eva-thing").exists())

    async def test_a_default_is_read_only_and_a_copy_is_the_users_own(self):
        from api import skills
        with self.assertRaises(HTTPException) as err:
            await skills.write_skill_file("adr-writer", "SKILL.md", skills.SkillFileWriteRequest(content="x"), auth=self.auth)
        self.assertEqual(err.exception.status_code, 403)
        with self.assertRaises(HTTPException):
            await skills.delete_skill_file("adr-writer", "SKILL.md", auth=self.auth)
        copy = await skills.copy_skill("adr-writer", skills.SkillCopyRequest(new_name="my-adr"), auth=self.auth)
        self.assertEqual((copy["name"], copy["is_default"]), ("my-adr", False))
        self.assertIn("name: my-adr", (get_user_skills_dir(self.user) / "my-adr" / "SKILL.md").read_text(encoding="utf-8"))
        await skills.write_skill_file("my-adr", "notes.md", skills.SkillFileWriteRequest(content="mine"), auth=self.auth)
        with self.assertRaises(HTTPException) as err:
            await skills.copy_skill("adr-writer", skills.SkillCopyRequest(new_name="python-helper"), auth=self.auth)
        self.assertEqual(err.exception.status_code, 409)

    async def test_deleting_a_default_leaves_the_pack_alone(self):
        from api import skills
        out = await skills.delete_skill("adr-writer", auth=self.auth)
        self.assertEqual(out["status"], "deleted")
        self.assertTrue((P.PACK_DIR / "skills" / "adr-writer" / "SKILL.md").is_file())
        self.assertEqual(self.entry("skill", "adr-writer")["state"], S.DELETED)


class TestDefaultsApi(Env):

    async def test_list_restore_settings_and_sync(self):
        from api import defaults
        auth = {"user_id": self.user}
        synced = await defaults.sync_defaults(auth=auth)
        self.assertEqual(synced["errors"], [])
        rows = {r["id"]: r for r in await defaults.list_defaults(auth=auth)}
        self.assertEqual(len(rows), 34)
        self.assertEqual(rows["eva-default:skill:adr-writer"]["state"], S.INSTALLED)
        self.assertTrue(rows["eva-default:skill:adr-writer"]["description"])
        out = await defaults.set_skill_settings("adr-writer", defaults.SkillSettings(enabled=False), auth=auth)
        self.assertEqual(out["settings"], {"enabled": False})
        await R.delete_default(self.user, "skill", "adr-writer")
        with self.assertRaises(HTTPException) as err:
            await defaults.set_skill_settings("adr-writer", defaults.SkillSettings(enabled=True), auth=auth)
        self.assertEqual(err.exception.status_code, 409)
        back = await defaults.restore_default("skill", "adr-writer", auth=auth)
        self.assertEqual(back["state"], S.INSTALLED)
        with self.assertRaises(HTTPException) as err:
            await defaults.restore_default("thing", "x", auth=auth)
        self.assertEqual(err.exception.status_code, 404)


class TestMcpApi(Env):

    async def test_a_default_mcp_takes_its_switch_only_and_names_are_reserved(self):
        from api import mcp
        from core.db.repository import MCPRepo
        from core.db.session import AsyncSessionLocal
        await Y.sync_user(self.user, kinds=("mcp",))
        async with AsyncSessionLocal() as db:
            cfg = await MCPRepo.get_config_by_name(db, self.user, "playwright")
        self.assertTrue(cfg.is_default)
        auth = {"user_id": self.user}
        with self.assertRaises(HTTPException) as err:
            await mcp.update_mcp_config(cfg.id, mcp.MCPConfigUpdate(args=["--other"]), auth=auth)
        self.assertEqual(err.exception.status_code, 400)
        with self.assertRaises(HTTPException) as err:
            await mcp.create_mcp_config(mcp.MCPConfigCreate(name="eva-tool", transport="http", url="http://x.test"), auth=auth)
        self.assertEqual(err.exception.status_code, 400)
        with self.assertRaises(HTTPException) as err:
            await mcp.create_mcp_config(mcp.MCPConfigCreate(name="playwright", transport="http", url="http://x.test"), auth=auth)
        self.assertEqual(err.exception.status_code, 409)
        await mcp.delete_mcp_config(cfg.id, auth=auth)
        self.assertEqual(self.entry("mcp", "playwright")["state"], S.DELETED)
        await Y.sync_user(self.user, kinds=("mcp",))
        async with AsyncSessionLocal() as db:
            self.assertIsNone(await MCPRepo.get_config_by_name(db, self.user, "playwright"))


class TestTheModelsTools(Env):

    def tool(self, name):
        from core.tools.loader import load_all_tools
        from core.tools.registry import DefaultToolRegistry
        load_all_tools()
        t = DefaultToolRegistry.all()[name]()
        t.execution, t.call_id = SimpleNamespace(user_id=self.user, conversation_id="c1", execution_mode="conversational",
                                                 user_registry=None), "call-1"
        return t

    async def test_create_edit_and_delete_follow_the_rules(self):
        await Y.sync_user(self.user, kinds=("agent",))
        out = (await self.tool("create_subagent_config").run({"name": "eva-x", "description": "d", "system_prompt": "p"})).result
        self.assertIn("reserved for EVA", out["error"])
        out = (await self.tool("edit_subagent_config").run({"name": "critic", "system_prompt": "mine"})).result
        self.assertIn("read-only", out["error"])
        out = (await self.tool("edit_subagent_config").run({"name": "critic", "max_steps": 8})).result
        self.assertEqual((out["updated"], out["changed_fields"]), (True, ["max_steps"]))
        self.assertEqual(self.entry("agent", "critic")["settings"], {"max_steps": 8})
        out = (await self.tool("delete_subagent_config").run({"name": "critic"})).result
        self.assertIn("Only the user can delete it", out["error"])
        self.assertIsNotNone(await self.agent("critic"))


class TestTurnedOffAgents(Env):

    async def test_delegation_refuses_a_turned_off_agent(self):
        from core.agents.registry import subagent_registry, turned_off
        await Y.sync_user(self.user, kinds=("agent",))
        await subagent_registry.upsert(self.user, {"name": "critic", "enabled": False})
        from sqlalchemy import update
        from core.db.models import SubagentConfig
        from core.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await db.execute(update(SubagentConfig).where(SubagentConfig.user_id == self.user, SubagentConfig.name == "critic").values(
                enabled=False))
            await db.commit()
        cfg = await self.agent("critic")
        self.assertIn("turned off", turned_off(cfg))
        self.assertIsNone(turned_off(await self.agent("testing-agent")))
        from tools.default.delegate_tool import DelegateToAgentTool
        tool = DelegateToAgentTool()
        tool.execution = SimpleNamespace(user_id=self.user, conversation_id="c1", execution_id="e1", execution_mode="conversational",
                                         parent_project_id=None, project_workspace=None)
        tool.call_id = "call-1"
        out = (await tool.run({"agent_name": "critic", "task": "check"})).result
        self.assertIn("turned off", out["error"])


class TestWritesIntoThePack(unittest.TestCase):

    def test_a_writing_tool_is_refused_and_reading_is_free(self):
        from core.tools.base import ToolAuthority
        from core.tools.dispatcher import _defaults_write_denial
        writer = SimpleNamespace(protected_path_args=("path",), authority=ToolAuthority.MUTATING)
        reader = SimpleNamespace(protected_path_args=("path",), authority=ToolAuthority.READ_ONLY)
        inside = str(P.PACK_DIR / "skills" / "adr-writer" / "SKILL.md")
        execution = SimpleNamespace(project_workspace=None)
        out = _defaults_write_denial(writer, "write_file", "c1", "u1", "conv", execution, {"path": inside})
        self.assertIn("read-only", out.error_message)
        self.assertIsNone(_defaults_write_denial(reader, "read_file", "c1", "u1", "conv", execution, {"path": inside}))
        elsewhere = str(BACKEND.parent / "somewhere" / "defaults" / "a.md")
        self.assertIsNone(_defaults_write_denial(writer, "write_file", "c1", "u1", "conv", execution, {"path": elsewhere}))


class TestProjectSync(unittest.TestCase):

    def test_the_project_context_skill_is_read_from_the_pack(self):
        from api.projects import _build_sync_trigger_message
        from core.skills.registry import reset_skill_registry
        reset_skill_registry("u-proj")
        self.assertIn(str(P.PACK_DIR / "skills" / "project-context" / "SKILL.md"), _build_sync_trigger_message("u-proj"))


if __name__ == "__main__":
    unittest.main()
