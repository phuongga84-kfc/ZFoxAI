from urllib.parse import urlsplit

import httpx
from google.genai import types

MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_IMAGE_QUESTION = "Đọc ảnh này. Nếu có chữ, hãy chép phần nhìn rõ và tóm tắt nội dung bằng tiếng Việt."


class ImageReadError(ValueError):
    pass


async def load_image_part(url):
    if not isinstance(url, str) or not url:
        raise ImageReadError("Zalo chưa gửi ảnh cho bot. Bạn thử gửi lại ảnh nhé.")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        trusted = (
            parsed.scheme == "https"
            and host.endswith((".zdn.vn", ".zadn.vn"))
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        trusted = False
    if not trusted:
        raise ImageReadError("Bot chỉ đọc ảnh được gửi trực tiếp qua Zalo.")

    data = bytearray()
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise ImageReadError("Ảnh lớn hơn 10 MB. Bạn gửi ảnh nhỏ hơn nhé.")
    except httpx.HTTPError as error:
        raise ImageReadError("Bot chưa tải được ảnh từ Zalo. Bạn thử gửi lại ảnh nhé.") from error

    if data.startswith(b"\xff\xd8\xff"):
        mime_type = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime_type = "image/png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime_type = "image/webp"
    else:
        raise ImageReadError("Bot đọc được ảnh JPG, PNG hoặc WebP.")
    return types.Part.from_bytes(data=bytes(data), mime_type=mime_type)
