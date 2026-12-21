from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import async_sessionmaker

from config import Settings
from keyboards import ADMIN_TEXT, START_TEXT, channel_keyboard, main_menu
from services.orders import is_admin, upsert_user

router = Router(name="common")


@router.message(CommandStart())
@router.message(F.text == START_TEXT)
async def start(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    await state.clear()
    sender = message.from_user
    async with session_factory() as session:
        await upsert_user(
            session,
            sender.id,
            sender.username,
            sender.full_name,
        )
        await session.commit()
        admin = await is_admin(session, sender.id, settings.owner_id)
    await message.answer(
        "💜 <b>MATRESHKA VIRTIKI</b>\n\n"
        "Приветствуем вас в официальном боте нашего магазина!\n\n"
        "Здесь вы можете оставить заявку на покупку или продажу игровой валюты, "
        "посмотреть свои заказы и связаться с администрацией.",
        reply_markup=main_menu(settings, admin),
    )
    channel_markup = channel_keyboard(settings)
    if channel_markup:
        await message.answer("Подписывайтесь на новости магазина:", reply_markup=channel_markup)


@router.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_menu(settings))


@router.message(F.text == ADMIN_TEXT)
async def admin_menu_button(
    message: Message,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    from handlers.admin import show_admin_menu

    await show_admin_menu(message, session_factory, settings)
