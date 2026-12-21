from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DEFAULT_OWNER_ID = 1269737304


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
    gist_id: str = ""
    github_gist_token: str = ""
    backup_encryption_key: str = ""
    webhook_url: str = ""
    port: int = 10000

    @classmethod
    def from_env(cls) -> "Settings":
        owner_id = _integer(os.getenv("OWNER_ID", str(DEFAULT_OWNER_ID)), "OWNER_ID")
        try:
            port = int(os.getenv("PORT", "10000"))
        except ValueError as exc:
            raise ValueError("PORT must be a valid TCP port") from exc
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
            gist_id=os.getenv("GIST_ID", "").strip(),
            github_gist_token=os.getenv("GITHUB_GIST_TOKEN", "").strip(),
            backup_encryption_key=os.getenv("BACKUP_ENCRYPTION_KEY", "").strip(),
            webhook_url=(
                os.getenv("WEBHOOK_URL", "").strip()
                or os.getenv("RENDER_EXTERNAL_URL", "").strip()
            ).rstrip("/"),
            port=port,
        )

    def validate(self) -> None:
        if not self.bot_token:
            raise ValueError("Set BOT_TOKEN in matreshka/.env")
        if self.channel_url and not self.channel_url.startswith(("https://", "http://")):
            raise ValueError("CHANNEL_URL must be an http(s) URL")
        if not 1 <= self.port <= 65535:
            raise ValueError("PORT must be between 1 and 65535")
        backup_fields = (self.gist_id, self.github_gist_token, self.backup_encryption_key)
        if any(backup_fields) and not all(backup_fields):
            raise ValueError(
                "Set GIST_ID, GITHUB_GIST_TOKEN, and BACKUP_ENCRYPTION_KEY together"
            )
        if self.webhook_url and not all(backup_fields):
            raise ValueError("Render webhook mode requires encrypted Gist JSON backup settings")
        if self.webhook_url and not self.webhook_url.startswith("https://"):
            raise ValueError("WEBHOOK_URL must use https://")
        if self.gist_id:
            try:
                Fernet(self.backup_encryption_key.encode("ascii"))
            except (ValueError, UnicodeEncodeError) as exc:
                raise ValueError("BACKUP_ENCRYPTION_KEY must be a valid Fernet key") from exc

    @property
    def webhook_secret(self) -> str:
        return hmac.new(
            self.backup_encryption_key.encode("ascii"),
            b"matreshka-telegram-webhook-v1",
            hashlib.sha256,
        ).hexdigest()
