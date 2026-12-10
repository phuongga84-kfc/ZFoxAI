import base64
import re
import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import zalo_bot

from bot.history import ChatHistory
from bot.images import ImageReadError, load_image_part
from bot.messages import handle_message

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aL1sAAAAASUVORK5CYII="
)
URL = "https://photo.talk.zdn.vn/demo.png"


class ImageMessages(unittest.IsolatedAsyncioTestCase):
    async def respond(self, kind, caption, *, has_image=True):
        self.bot = AsyncMock()
        self.classes = AsyncMock()
        self.generate = AsyncMock(return_value=SimpleNamespace(text="Nội dung ảnh"))
        gemini = SimpleNamespace(models=SimpleNamespace(generate_content=self.generate))
        message = zalo_bot.Message.de_json({
            "message_id": "photo-id", "date": 1791900000000, "message_type": "CHAT_PHOTO",
            "from": {"id": "u"}, "chat": {"id": "c", "chat_type": kind},
            "photo_url": URL if has_image else None, "caption": caption,
        })
        client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, content=PNG
        ))
        with (
            closing(sqlite3.connect(":memory:")) as database,
            patch("bot.images.httpx.AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)) as download,
        ):
            history = ChatHistory(database, 10)
            await handle_message(self.bot, message, re.compile(r"@Bot(?:\s+(.+))?$"),
                                 gemini, "mock", None, history, self.classes)
            return history.get("c", "u"), download.call_count

    async def test_private_photo_without_caption(self):
        history, downloads = await self.respond("PRIVATE", None)
        self.assertEqual(downloads, 1)
        parts = self.generate.await_args.kwargs["contents"][-1].parts
        self.assertEqual(parts[0].inline_data.data, PNG)
        self.assertEqual(parts[0].inline_data.mime_type, "image/png")
        self.assertIn("Đọc ảnh", parts[1].text)
        self.bot.send_message.assert_awaited_once_with("c", "Nội dung ảnh", reply_to_message_id="photo-id")
        self.assertEqual(history, [("[Ảnh gửi qua Zalo]", "Nội dung ảnh")])
        self.classes.dispatch.assert_not_awaited()

    async def test_tagged_photo_in_group(self):
        for caption, expected in [("@Bot đọc chữ giúp", "đọc chữ giúp"), ("@Bot", "Đọc ảnh")]:
            await self.respond("GROUP", caption)
            self.assertIn(expected, self.generate.await_args.kwargs["contents"][-1].parts[-1].text)

    async def test_group_photo_without_tag_is_ignored(self):
        history, downloads = await self.respond("GROUP", "đọc chữ giúp")
        self.assertEqual((history, downloads), ([], 0))
        self.generate.assert_not_awaited()

    async def test_missing_image_and_untrusted_url(self):
        await self.respond("PRIVATE", None, has_image=False)
        self.assertIn("chưa gửi ảnh", self.bot.send_message.await_args.args[1])
        self.generate.assert_not_awaited()
        with self.assertRaises(ImageReadError):
            await load_image_part("https://photo.zdn.vn.example.com/demo.png")
