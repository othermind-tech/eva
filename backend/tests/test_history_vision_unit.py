# tests/test_history_vision_unit.py
"""
M-07 (chat-attachment half): a chat-attached image reaches a confirmed vision-capable model as
real image content, instead of only ever the "[IMAGE ATTACHMENT] ... refer to it" placeholder
note api/conversation_management.py injects -- which is ALL it ever became before, despite
that endpoint already gating the attach itself on supports_vision and its own comment claiming
"actual base64 is forwarded at inference time" (it never was).

TR-07 phase 2: the same behaviour, now in the history builder (core/record/history.py):
image_attachments_for_vision() (the DB/blob read, gated on a confirmed vision-capable model) and
records_to_messages() (turns the placeholder message into real multimodal content when this
conversation has one). The key is the id of the record, which is the id of the message.

Run with:
    pytest tests/test_history_vision_unit.py -v
"""

from __future__ import annotations

import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.record.history import image_attachments_for_vision, records_to_messages

_FAKE_BYTES = b"not a real png, just some bytes"
_FAKE_B64 = base64.b64encode(_FAKE_BYTES).decode()


def _link(message_id="msg1", attachment_id="att1", attachment_type="image"):
    return SimpleNamespace(message_id=message_id, attachment_id=attachment_id, attachment_type=attachment_type)


def _attachment(mime_type="image/png", blob_path="a.png", project_id=None):
    return SimpleNamespace(mime_type=mime_type, blob_path=blob_path, project_id=project_id)


class TestImageAttachmentsForVision(unittest.IsolatedAsyncioTestCase):

    async def _read(self):
        return await image_attachments_for_vision(AsyncMock(), conversation_id="c1", user_id="u1", provider="p", model_name="m")

    async def test_not_vision_capable_does_no_work_at_all(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=False), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation") as list_mock:
            out = await self._read()
        self.assertEqual(out, {})
        list_mock.assert_not_called()

    async def test_vision_capable_with_a_real_image_attachment_returns_it(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link()])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=_attachment())), \
             patch("utils.blob_store.read_file_blob", return_value=_FAKE_BYTES):
            out = await self._read()
        self.assertEqual(out, {"msg1": ("image/png", _FAKE_B64)})

    async def test_a_non_image_link_is_skipped(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link(attachment_type="file")])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock()) as get_mock:
            out = await self._read()
        self.assertEqual(out, {})
        get_mock.assert_not_called()

    async def test_a_link_with_no_message_id_is_skipped(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link(message_id=None)])):
            out = await self._read()
        self.assertEqual(out, {})

    async def test_a_missing_attachment_row_is_skipped(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link()])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=None)):
            out = await self._read()
        self.assertEqual(out, {})

    async def test_a_blob_read_failure_is_skipped_not_raised(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link()])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=_attachment())), \
             patch("utils.blob_store.read_file_blob", side_effect=OSError("gone")):
            out = await self._read()
        self.assertEqual(out, {})

    async def test_a_blob_that_no_longer_exists_on_disk_is_skipped(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link()])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=_attachment())), \
             patch("utils.blob_store.read_file_blob", return_value=None):
            out = await self._read()
        self.assertEqual(out, {})

    async def test_an_oversized_image_is_skipped(self):
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.providers.multimodal.within_inline_limit", return_value=False), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=[_link()])), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=_attachment())), \
             patch("utils.blob_store.read_file_blob", return_value=_FAKE_BYTES):
            out = await self._read()
        self.assertEqual(out, {})

    async def test_two_image_attachments_both_come_back(self):
        links = [_link(message_id="msg1", attachment_id="att1"), _link(message_id="msg2", attachment_id="att2")]
        with patch("core.providers.multimodal.is_vision_capable", return_value=True), \
             patch("core.db.repository.ConversationAttachmentRepo.list_for_conversation",
                   new=AsyncMock(return_value=links)), \
             patch("core.db.repository.AttachmentRepo.get", new=AsyncMock(return_value=_attachment())), \
             patch("utils.blob_store.read_file_blob", return_value=_FAKE_BYTES):
            out = await self._read()
        self.assertEqual(set(out.keys()), {"msg1", "msg2"})


def _user_record(id="msg1", content="[IMAGE ATTACHMENT]\nrefer to it"):
    return {"id": id, "seq": 1, "turn": 1, "kind": "user", "canon": {"content": content}}


class TestHistoryImageSubstitution(unittest.TestCase):

    def test_no_image_map_leaves_the_message_as_plain_text(self):
        out = records_to_messages([_user_record()], current_turn=1)
        self.assertEqual(out, [{"role": "user", "content": "[IMAGE ATTACHMENT]\nrefer to it"}])

    def test_a_matching_image_id_produces_multimodal_content(self):
        out = records_to_messages([_user_record()], current_turn=1, images_by_record_id={"msg1": ("image/png", _FAKE_B64)})
        self.assertEqual(out[0]["role"], "user")
        content = out[0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "[IMAGE ATTACHMENT]\nrefer to it"})
        self.assertEqual(content[1]["type"], "image_url")
        self.assertIn(_FAKE_B64, content[1]["image_url"]["url"])

    def test_a_non_matching_image_map_leaves_the_message_as_plain_text(self):
        out = records_to_messages([_user_record(id="msg1")], current_turn=1, images_by_record_id={"some-other-msg": ("image/png", "X")})
        self.assertEqual(out, [{"role": "user", "content": "[IMAGE ATTACHMENT]\nrefer to it"}])

    def test_a_normal_user_message_unrelated_to_any_attachment_is_unaffected(self):
        out = records_to_messages([_user_record(id="msg2", content="hello")], current_turn=1,
                                  images_by_record_id={"msg1": ("image/png", "X")})
        self.assertEqual(out, [{"role": "user", "content": "hello"}])

    def test_an_assistant_message_is_unaffected_by_the_image_map(self):
        records = [_user_record(id="m2", content="hello"),
                   {"id": "a1", "seq": 2, "turn": 1, "kind": "model_call", "canon": {"content": "hi there"}}]
        out = records_to_messages(records, current_turn=1, images_by_record_id={"msg1": ("image/png", "X")})
        self.assertEqual(out[1], {"role": "assistant", "content": "hi there"})


if __name__ == "__main__":
    unittest.main()
