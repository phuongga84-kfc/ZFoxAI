import asyncio
import logging
import os
import re
import sqlite3
from contextlib import AsyncExitStack, closing

import zalo_bot
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from google import genai
from google.genai import types

from bot.history import ChatHistory
from bot.class_service import ClassService
from bot.messages import handle_message
from config.settings import HISTORY_FILE, HISTORY_TURNS, load_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


async def main():
    settings = load_settings()
    generation_config = (
        types.GenerateContentConfig(system_instruction=settings.system_prompt)
        if settings.system_prompt
        else None
    )
    bot = zalo_bot.Bot(settings.zalo_token)
    gemini_client = genai.Client(
        api_key=settings.gemini_api_key,
        vertexai=False,
        http_options=types.HttpOptions(timeout=30000),
    )

    async with bot, gemini_client.aio as gemini, AsyncExitStack() as resources:
        db = None
        if uri := os.getenv("MONGODB_URI", "").strip():
            try:
                client = AsyncMongoClient(uri, serverSelectionTimeoutMS=4000, tz_aware=True)
                resources.push_async_callback(client.close)
                db = client[os.getenv("MONGODB_DATABASE") or "foxlabs"]
            except (ValueError, PyMongoError) as error:
                logging.warning("Không thể cấu hình MongoDB (%s).", type(error).__name__)
        admins = set(filter(None, re.split(r"[,\s]+", os.getenv("ZALO_ADMIN_IDS", ""))))
        classes = ClassService(db, admins, gemini, settings.gemini_model)
        me = await bot.get_me()
        mention_name = settings.mention_name or me.display_name or me.account_name
        if not mention_name:
            raise SystemExit("Chưa xác định được tên tag. Hãy cấu hình ZALO_BOT_MENTION_NAME.")

        mention_pattern = re.compile(
            rf"@{re.escape(mention_name)}(?:\s+(.+))?$", re.IGNORECASE | re.DOTALL
        )
        if me.can_join_groups is False:
            logging.warning("Bot chưa được phép tham gia nhóm. Kiểm tra quyền trong Zalo Bot Creator.")

        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(HISTORY_FILE)) as database:
            history = ChatHistory(database, HISTORY_TURNS)
            logging.info(
                "Đang chờ tin nhắn nhóm dạng @%s <câu hỏi> với model %s.",
                mention_name,
                settings.gemini_model,
            )
            while True:
                try:
                    update = await bot.get_update(timeout=30)
                    if update:
                        await handle_message(
                            bot, update.message, mention_pattern, gemini,
                            settings.gemini_model, generation_config, history, classes,
                        )
                except Exception as error:
                    logging.warning("Lỗi xử lý tin nhắn Zalo (%s).", type(error).__name__)
                    await asyncio.sleep(3)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nBot đã dừng.")
    except Exception as error:
        raise SystemExit(f"Không thể khởi động bot ({type(error).__name__}).") from None
