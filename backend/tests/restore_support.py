# tests/restore_support.py
"""Shared setup for the TR-09 tests: a real conversation record, the real dispatcher and the real default tools on real files."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from config.settings import _USER_SESSIONS, set_user_session
from core.record import view
from core.record.backend import StreamRef
from core.record.recorder import RecordWriter
from core.restore import service
from core.tools.dispatcher import ToolDispatcher
from core.tools.user_registry import UserToolRegistry


def seq_of(ref, record_id):
    from core.record.backend import get_backend
    return get_backend().seq_of(ref, record_id)


class RestoreEnv(unittest.IsolatedAsyncioTestCase):
    """One user, one conversation, a scratch folder as the project workspace, auto approval."""

    protected_paths: list = []

    @classmethod
    def setUpClass(cls):
        from core.tools.loader import load_all_tools
        load_all_tools()

    async def asyncSetUp(self):
        self.root = tempfile.mkdtemp(prefix="eva-rs-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.user = f"rs-{uuid.uuid4().hex[:8]}"
        self.conv = f"conv-{uuid.uuid4().hex[:6]}"
        set_user_session(self.user, provider="p", model="m", tool_approval_mode="auto", protected_paths=list(self.protected_paths))
        self.addCleanup(_USER_SESSIONS.pop, self.user, None)
        self.ref = StreamRef.conversation(self.user, self.conv)
        self.writer = RecordWriter.for_conversation(self.user, self.conv)
        self.reg = UserToolRegistry(default_tools=True, execution_mode="conversational", progressive=False)
        self.n = 0

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def write(self, rel, text="x", binary=False):
        path = self.p(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as fh:
            fh.write(text)
        return path

    def read(self, rel):
        with open(self.p(rel), encoding="utf-8") as fh:
            return fh.read()

    def execution(self, **over):
        base = dict(execution_id=f"ex-{uuid.uuid4().hex[:6]}", user_id=self.user, conversation_id=self.conv,
                    project_workspace=self.root, execution_mode="conversational", user_registry=self.reg,
                    parent_project_id=None)
        base.update(over)
        return SimpleNamespace(**base)

    async def turn(self, text="go"):
        """A new user message: the turn's anchor. Returns (record id, seq)."""
        rid = await self.writer.user_message(text)
        return rid, seq_of(self.ref, rid)

    async def call(self, name, args, *, execution=None, answer=True):
        self.n += 1
        execution = execution or self.execution()
        with patch("core.tools.dispatcher.gate_approval", new=AsyncMock(return_value=answer)):
            return await ToolDispatcher.execute_tool(
                call_id=f"call-{self.n}", tool_name=name, arguments=args, tool_classes=self.reg.all_tools(),
                execution_metadata={"execution": execution})

    def effects(self, from_seq=None):
        from core.restore import effects
        return [r["canon"] for r in effects.live_effects(self.ref, from_seq)]

    def preview(self, from_seq):
        return service.preview(self.ref, from_seq)

    async def restore(self, from_seq, **kw):
        return await service.apply_restore(self.ref, from_seq, user_id=self.user, **kw)
