from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _integer(value: str | None, name: str) -> int:
    try:
        result = int(value or "")
    except ValueError as exc:
        raise ValueError(f"{name} must be a numeric Telegram ID") from exc
    if result <= 0:
        raise ValueError(f"{name} must be a positive Telegram ID")
    return result


@dataclass(frozen=True)
class Settings:
    bot_token: str
    owner_id: int
    channel_url: str
    admin_ids: frozenset[int]
    admin_username: str
    database_url: str
    require_proof_default: bool
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        owner_id = _integer(os.getenv("OWNER_ID"), "OWNER_ID")
        admins = frozenset(
            _integer(item.strip(), "ADMIN_IDS")
            for item in os.getenv("ADMIN_IDS", "").split(",")
            if item.strip()
        )
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            owner_id=owner_id,
            channel_url=os.getenv("CHANNEL_URL", "").strip(),
            admin_ids=admins,
            admin_username=os.getenv("ADMIN_USERNAME", "anklesy").strip().lstrip("@")
            or "anklesy",
            database_url=os.getenv(
                "DATABASE_URL",
                f"sqlite+aiosqlite:///{(BASE_DIR / 'data' / 'matreshka.sqlite3').as_posix()}",
            ).strip(),
            require_proof_default=os.getenv("REQUIRE_PROOF_DEFAULT", "true").lower()
            in {"1", "true", "yes", "on"},
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )

    def validate(self) -> None:
        if not self.bot_token:
            raise ValueError("Set BOT_TOKEN in matreshka/.env")
        if self.channel_url and not self.channel_url.startswith(("https://", "http://")):
            raise ValueError("CHANNEL_URL must be an http(s) URL")
