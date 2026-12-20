from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from config import Settings
from database import build_session_factory, initialize_database
from handlers.admin import router as admin_router
from handlers.common import router as common_router
from handlers.user import router as user_router
from models import Admin, Setting


async def seed_bootstrap_admins(session_factory, settings: Settings) -> None:
    async with session_factory() as session:
        loaded = await session.get(Setting, "bootstrap_admins_loaded")
        if loaded is None:
            for telegram_id in settings.admin_ids:
                if telegram_id != settings.owner_id and await session.get(Admin, telegram_id) is None:
                    session.add(Admin(telegram_id=telegram_id, added_by=settings.owner_id))
            session.add(Setting(key="bootstrap_admins_loaded", value="true"))
            await session.commit()


async def run() -> None:
    settings = Settings.from_env()
    settings.validate()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    session_factory, engine = build_session_factory(settings.database_url)
    await initialize_database(session_factory, settings)
    await seed_bootstrap_admins(session_factory, settings)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(common_router)
    dispatcher.include_router(user_router)
    dispatcher.include_router(admin_router)
    logging.getLogger(__name__).info("Matreshka Virtiki bot starting")
    try:
        await dispatcher.start_polling(
            bot,
            session_factory=session_factory,
            settings=settings,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
