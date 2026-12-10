import logging

from google.genai import types

from bot.images import DEFAULT_IMAGE_QUESTION, ImageReadError, load_image_part

ZALO_MESSAGE_LIMIT = 2000


async def handle_message(bot, message, mention_pattern, gemini, model, generation_config, history, classes=None):
    if not message or not message.chat or message.chat.type not in ("GROUP", "PRIVATE"):
        return

    sender = message.from_user
    if not sender or sender.is_bot or not sender.id:
        return

    photo_url = getattr(message, "photo_url", None)
    is_photo = bool(photo_url) or getattr(message, "message_type", None) == "CHAT_PHOTO"
    text = (getattr(message, "caption", None) or message.text) if is_photo else message.text
    prompt = (text or "").strip()
    if message.chat.type == "GROUP":
        match = mention_pattern.match(prompt)
        if not match:
            return
        prompt = (match.group(1) or "").strip()
    if not prompt and not is_photo:
        return
    chat_id = message.chat.id
    async def reply(text):
        for start in range(0, len(text), ZALO_MESSAGE_LIMIT):
            chunk = text[start:start + ZALO_MESSAGE_LIMIT].strip()
            if chunk:
                await bot.send_message(chat_id, chunk, reply_to_message_id=message.message_id)

    if not is_photo and prompt.casefold() == "/clear":
        history.clear(chat_id, sender.id)
        await reply("Đã xóa lịch sử của bạn trong cuộc trò chuyện này.")
        return

    recent_turns = history.get(chat_id, sender.id)
    if classes is not None and not is_photo:
        try:
            result = await classes.dispatch(
                message, prompt,
                recent_turns=recent_turns[-4:] if message.chat.type == "PRIVATE" else (),
            )
        except Exception as error:
            logging.warning("Lỗi phân loại yêu cầu (%s).", type(error).__name__)
            await reply("Bot chưa xử lý được yêu cầu. Bạn thử lại nhé.")
            return
        if result is not None:
            await reply(result)
            return

    contents = []
    for previous_prompt, previous_answer in recent_turns:
        contents.append(types.UserContent(parts=[types.Part(text=previous_prompt)]))
        contents.append(types.ModelContent(parts=[types.Part(text=previous_answer)]))
    current_parts = []
    display_name = " ".join((sender.display_name or "").split())
    if display_name:
        current_parts.append(types.Part(text=f"Tên hiển thị của người nhắn trên Zalo: {display_name}"))
    if is_photo:
        try:
            current_parts.append(await load_image_part(photo_url))
        except ImageReadError as error:
            await reply(str(error))
            return
        current_parts.append(types.Part(text=prompt or DEFAULT_IMAGE_QUESTION))
    else:
        current_parts.append(types.Part(text=prompt))
    contents.append(types.UserContent(parts=current_parts))

    try:
        response = await gemini.models.generate_content(
            model=model, contents=contents, config=generation_config
        )
        answer = (response.text or "").strip()
    except Exception as error:
        logging.warning("Lỗi gọi Gemini (%s).", type(error).__name__)
        await reply("Méo nghe rõ nói lại đê")
        return

    if not answer:
        await reply("Méo nghe rõ diễn đạt lại đê")
        return

    await reply(answer)
    history.add(chat_id, sender.id, ("[Ảnh gửi qua Zalo] " + prompt).strip() if is_photo else prompt, answer)
