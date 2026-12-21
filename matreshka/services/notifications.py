from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from models import Admin, User

logger = logging.getLogger(__name__)


async def admin_ids(session: AsyncSession, settings: Settings) -> set[int]:
    result = {settings.owner_id}
    result.update(await session.scalars(select(Admin.telegram_id)))
    return result


async def notify_admins(
    bot: Bot,
    session: AsyncSession,
    settings: Settings,
    text: str,
) -> None:
    for telegram_id in await admin_ids(session, settings):
        try:
            await bot.send_message(telegram_id, text, parse_mode=ParseMode.HTML)
        except TelegramForbiddenError:
            logger.info("Admin notifications unavailable for Telegram ID %s", telegram_id)
        except TelegramAPIError:
            logger.warning("Admin notification failed for Telegram ID %s", telegram_id)
        await asyncio.sleep(0.05)


async def broadcast_to_users(
    bot: Bot,
    session: AsyncSession,
    text: str,
    photo_file_id: str | None = None,
    recipient_ids: list[int] | None = None,
) -> tuple[int, int]:
    user_ids = (
        list(dict.fromkeys(recipient_ids))
        if recipient_ids is not None
        else list(await session.scalars(select(User.telegram_id)))
    )
    sent = failed = 0
    for telegram_id in user_ids:
        try:
            if photo_file_id:
                await bot.send_photo(
                    telegram_id,
                    photo_file_id,
                    caption=text or None,
                    parse_mode=None,
                )
            else:
                await bot.send_message(telegram_id, text, parse_mode=None)
            sent += 1
        except TelegramAPIError:
            failed += 1
            logger.info("Broadcast not delivered to Telegram ID %s", telegram_id)
        await asyncio.sleep(0.05)
    return sent, failed
