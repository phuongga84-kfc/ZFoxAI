import asyncio
import logging
import os
import re

import zalo_bot
from dotenv import load_dotenv
from google import genai
from google.genai import types

ZALO_MESSAGE_LIMIT = 2000

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


async def handle_message(bot, message, mention_pattern, gemini, model, generation_config=None):
    if not message or not message.text or not message.chat or message.chat.type != "GROUP":
        return
    if message.from_user and message.from_user.is_bot:
        return

    match = mention_pattern.match(message.text.strip())
    if not match:
        return

    try:
        response = await gemini.models.generate_content(
            model=model,
            contents=match.group(1),
            config=generation_config,
        )
        answer = (response.text or "").strip()
    except Exception as error:
        logging.warning("Lỗi gọi Gemini (%s).", type(error).__name__)
        answer = "Bot đang gặp lỗi khi gọi Gemini. Bạn thử lại sau nhé."

    if not answer:
        answer = "Gemini chưa có câu trả lời. Bạn thử diễn đạt lại nhé."

    for start in range(0, len(answer), ZALO_MESSAGE_LIMIT):
        chunk = answer[start:start + ZALO_MESSAGE_LIMIT].strip()
        if chunk:
            await bot.send_message(message.chat.id, chunk)


async def main():
    load_dotenv()
    config = {
        name: os.getenv(name, "").strip()
        for name in ("ZALO_BOT_TOKEN", "GEMINI_API_KEY", "GEMINI_MODEL")
    }
    missing = [name for name, value in config.items() if not value]
    if missing:
        raise SystemExit(f"Chưa cấu hình trong .env: {', '.join(missing)}")

    model = config["GEMINI_MODEL"]
    system_prompt = os.getenv("GEMINI_SYSTEM_PROMPT", "").strip()
    generation_config = (
        types.GenerateContentConfig(system_instruction=system_prompt) if system_prompt else None
    )
    bot = zalo_bot.Bot(config["ZALO_BOT_TOKEN"])
    gemini_client = genai.Client(
        api_key=config["GEMINI_API_KEY"],
        vertexai=False,
        http_options=types.HttpOptions(timeout=30000),
    )

    async with bot, gemini_client.aio as gemini:
        me = await bot.get_me()
        mention_name = (
            os.getenv("ZALO_BOT_MENTION_NAME", "").strip().removeprefix("@")
            or me.display_name
            or me.account_name
        )
        if not mention_name:
            raise SystemExit("Chưa xác định được tên tag. Hãy cấu hình ZALO_BOT_MENTION_NAME.")

        mention_pattern = re.compile(
            rf"@{re.escape(mention_name)}\s+(.+)", re.IGNORECASE | re.DOTALL
        )
        if me.can_join_groups is False:
            logging.warning("Bot chưa được phép tham gia nhóm. Kiểm tra quyền trong Zalo Bot Creator.")
        logging.info("Đang chờ tin nhắn nhóm dạng @%s <câu hỏi> với model %s.", mention_name, model)

        while True:
            try:
                update = await bot.get_update(timeout=30)
                if update:
                    await handle_message(
                        bot, update.message, mention_pattern, gemini, model, generation_config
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
