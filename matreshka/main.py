from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging

from aiohttp import ContentTypeError, web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
    Update,
)
from pydantic import ValidationError

from config import Settings
from database import build_session_factory, initialize_database
from handlers.admin import router as admin_router
from handlers.common import router as common_router
from handlers.user import router as user_router
from models import Admin, Setting
from services.gist_backup import GistJsonBackup

logger = logging.getLogger(__name__)
BOT_COMMANDS = [
    BotCommand(command="start", description="Открыть главное меню"),
    BotCommand(command="admin", description="Открыть админ-панель"),
]


async def configure_bot_commands(bot: Bot) -> None:
    for scope in (BotCommandScopeDefault(), BotCommandScopeAllPrivateChats()):
        await bot.set_my_commands(BOT_COMMANDS, scope=scope)


async def seed_bootstrap_admins(session_factory, settings: Settings) -> None:
    async with session_factory() as session:
        loaded = await session.get(Setting, "bootstrap_admins_loaded")
        if loaded is None:
            for telegram_id in settings.admin_ids:
                if telegram_id != settings.owner_id and await session.get(Admin, telegram_id) is None:
                    session.add(Admin(telegram_id=telegram_id, added_by=settings.owner_id))
            session.add(Setting(key="bootstrap_admins_loaded", value="true"))
            await session.commit()


async def _backup_loop(backup: GistJsonBackup, database_url: str) -> None:
    while True:
        try:
            await backup.save(database_url)
        except Exception:
            logger.exception("Scheduled GitHub Gist backup failed")
        await asyncio.sleep(300)


async def _run_webhook(
    settings: Settings,
    bot: Bot,
    dispatcher: Dispatcher,
    session_factory,
    backup: GistJsonBackup,
) -> None:
    async def health(_: web.Request) -> web.Response:
        return web.Response(text="OK")

    async def receive_update(request: web.Request) -> web.Response:
        provided_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(provided_secret, settings.webhook_secret):
            return web.Response(status=403)
        try:
            payload = await request.json()
            update = Update.model_validate(payload, context={"bot": bot})
        except (ContentTypeError, UnicodeDecodeError, ValidationError, TypeError, ValueError):
            logger.warning("Rejected malformed Telegram webhook update")
            return web.Response(status=400)
        try:
            await dispatcher.feed_update(
                bot,
                update,
                session_factory=session_factory,
                settings=settings,
            )
        except Exception:
            logger.exception("Telegram webhook update processing failed")
            return web.Response(status=500)
        try:
            await backup.save(settings.database_url)
        except Exception:
            logger.exception("Immediate GitHub Gist backup failed after webhook update")
        return web.Response(text="OK")

    app = web.Application(client_max_size=1_000_000)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post("/telegram", receive_update)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", settings.port)
    try:
        await site.start()
        webhook_url = f"{settings.webhook_url}/telegram"
        await bot.set_webhook(
            webhook_url,
            secret_token=settings.webhook_secret,
            allowed_updates=dispatcher.resolve_used_update_types(),
            drop_pending_updates=False,
        )
        logger.info("Telegram webhook server listening on port %s", settings.port)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


async def run() -> None:
    settings = Settings.from_env()
    settings.validate()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    backup = (
        GistJsonBackup(
            settings.gist_id,
            settings.github_gist_token,
            settings.backup_encryption_key,
        )
        if settings.gist_id
        else None
    )
    if backup:
        restored = await backup.restore(settings.database_url)
        if not restored:
            logger.info("No prior database backup found in GitHub Gist")

    session_factory, engine = build_session_factory(settings.database_url)
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(common_router)
    dispatcher.include_router(user_router)
    dispatcher.include_router(admin_router)
    backup_task = None
    try:
        await initialize_database(session_factory, settings)
        await seed_bootstrap_admins(session_factory, settings)
        await configure_bot_commands(bot)
        if backup:
            backup_task = asyncio.create_task(
                _backup_loop(backup, settings.database_url)
            )
        logger.info("Matreshka Virtiki bot starting")
        if settings.webhook_url:
            if backup is None:
                raise RuntimeError("Render webhook mode requires encrypted Gist JSON backup")
            await _run_webhook(settings, bot, dispatcher, session_factory, backup)
        else:
            webhook_info = await bot.get_webhook_info()
            if webhook_info.url:
                raise RuntimeError(
                    "This bot token is currently configured for a webhook. "
                    "Stop the hosted service before starting local polling."
                )
            await dispatcher.start_polling(
                bot,
                session_factory=session_factory,
                settings=settings,
                allowed_updates=dispatcher.resolve_used_update_types(),
            )
    finally:
        if backup_task:
            backup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await backup_task
        if backup:
            try:
                await backup.save(settings.database_url)
            except Exception:
                logger.exception("Final GitHub Gist backup failed during shutdown")
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
