import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
SYSTEM_PROMPT_FILE = ROOT_DIR / "config" / "system_prompt.txt"
HISTORY_FILE = ROOT_DIR / "data" / "chat_history.sqlite3"
HISTORY_TURNS = 10


@dataclass(frozen=True)
class Settings:
    zalo_token: str = field(repr=False)
    gemini_api_key: str = field(repr=False)
    gemini_model: str
    mention_name: str
    system_prompt: str


def load_settings():
    load_dotenv(ROOT_DIR / ".env")
    values = {
        name: os.getenv(name, "").strip()
        for name in ("ZALO_BOT_TOKEN", "GEMINI_API_KEY", "GEMINI_MODEL")
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise SystemExit(f"Chưa cấu hình trong .env: {', '.join(missing)}")

    return Settings(
        zalo_token=values["ZALO_BOT_TOKEN"],
        gemini_api_key=values["GEMINI_API_KEY"],
        gemini_model=values["GEMINI_MODEL"],
        mention_name=os.getenv("ZALO_BOT_MENTION_NAME", "").strip().removeprefix("@"),
        system_prompt=SYSTEM_PROMPT_FILE.read_text(encoding="utf-8-sig").strip(),
    )
