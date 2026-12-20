from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from config import Settings
from keyboards import (
    BUY_TEXT,
    CONTACT_TEXT,
    MY_ORDERS_TEXT,
    PRICE_LIST_TEXT,
    SELL_TEXT,
    user_orders_keyboard,
)
from models import Order
from services.notifications import notify_admins
from services.orders import (
    order_text,
    parse_server_number,
    parse_positive_decimal,
    upsert_user,
)
from services.pricing import price_list_text, purchase_price_for_amount
from states import PurchaseRequest, SaleRequest

logger = logging.getLogger(__name__)
router = Router(name="user")


def _validate_server(text: str) -> str:
    return parse_server_number(text)


def _username(text: str, current_username: str | None) -> str:
    value = text.strip()
    if value.lower() in {"пропустить", "нет", "/skip"}:
        return (current_username or "")[:64]
    value = value.lstrip("@")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", value):
        raise ValueError("Укажите корректный Telegram username (например, @my_name) или отправьте «нет».")
    return value


async def _start_request(message: Message, state: FSMContext, kind: str) -> None:
    await state.clear()
    await state.update_data(kind=kind, client_id=message.from_user.id)
    if kind == "BUY":
        await state.set_state(PurchaseRequest.server)
    else:
        await state.set_state(SaleRequest.server)
    await message.answer("Укажите номер сервера от 1 до 34.\nДля отмены: /cancel")


async def _request_contact_or_comment(message: Message, state: FSMContext, kind: str) -> None:
    if message.from_user.username:
        await state.update_data(telegram_username=message.from_user.username)
        await state.set_state(
            PurchaseRequest.comment if kind == "BUY" else SaleRequest.comment
        )
        await message.answer("Добавьте комментарий или отправьте «нет».")
        return
    await state.set_state(
        PurchaseRequest.username if kind == "BUY" else SaleRequest.username
    )
    await message.answer(
        "Укажите Telegram username для связи (например, @my_name) "
        "или отправьте «нет»."
    )


@router.message(F.text == BUY_TEXT)
async def buy_start(message: Message, state: FSMContext) -> None:
    await _start_request(message, state, "BUY")


@router.message(F.text == SELL_TEXT)
async def sell_start(message: Message, state: FSMContext) -> None:
    await _start_request(message, state, "SELL")


@router.message(F.text == PRICE_LIST_TEXT)
async def show_price_list(message: Message, settings: Settings) -> None:
    await message.answer(price_list_text(settings.admin_username))


@router.message(PurchaseRequest.server)
@router.message(SaleRequest.server)
async def request_server(message: Message, state: FSMContext) -> None:
    try:
        server = _validate_server(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(game_server=server)
    data = await state.get_data()
    if data["kind"] == "BUY":
        await state.set_state(PurchaseRequest.amount)
    else:
        await state.set_state(SaleRequest.amount)
    await message.answer(
        "Укажите количество игровой валюты, например 250000 или 2.500.000."
    )


@router.message(PurchaseRequest.amount)
@router.message(SaleRequest.amount)
async def request_amount(message: Message, state: FSMContext) -> None:
    try:
        amount = parse_positive_decimal(message.text or "", "Количество")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(amount=str(amount))
    data = await state.get_data()
    if data["kind"] == "SELL":
        await state.set_state(SaleRequest.price)
        await message.answer("Укажите желаемую стоимость в рублях.")
        return
    price = purchase_price_for_amount(amount)
    await state.update_data(price=str(price) if price is not None else "")
    await _request_contact_or_comment(message, state, "BUY")


@router.message(SaleRequest.price)
async def request_price(message: Message, state: FSMContext) -> None:
    try:
        price = parse_positive_decimal(message.text or "", "Стоимость")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(price=str(price))
    await _request_contact_or_comment(message, state, "SELL")


@router.message(PurchaseRequest.username)
@router.message(SaleRequest.username)
async def request_username(message: Message, state: FSMContext) -> None:
    try:
        username = _username(message.text or "", message.from_user.username)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(telegram_username=username)
    data = await state.get_data()
    if data["kind"] == "BUY":
        await state.set_state(PurchaseRequest.comment)
    else:
        await state.set_state(SaleRequest.comment)
    await message.answer("Дополнительная информация или комментарий (или отправьте «нет»).")


@router.message(PurchaseRequest.comment)
@router.message(SaleRequest.comment)
async def request_comment(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    comment = (message.text or "").strip()
    if comment.lower() in {"нет", "пропустить", "/skip"}:
        comment = ""
    if len(comment) > 2000:
        await message.answer("Комментарий слишком длинный (максимум 2000 символов).")
        return
    data = await state.get_data()
    async with session_factory() as session:
        await upsert_user(session, message.from_user.id, message.from_user.username, message.from_user.full_name)
        from services.orders import create_order

        order = await create_order(
            session,
            kind=data["kind"],
            client_id=message.from_user.id,
            game_server=data["game_server"],
            amount=parse_positive_decimal(data["amount"], "Количество"),
            price=parse_positive_decimal(data["price"], "Стоимость") if data.get("price") else None,
            telegram_username=data.get("telegram_username", ""),
            comment=comment,
            created_by=message.from_user.id,
        )
        text = f"🆕 <b>Новая заявка {order.public_id}</b>\n\n{order_text(order)}"
        await notify_admins(message.bot, session, settings, text)
    await state.clear()
    await message.answer(
        f"✅ Заявка <b>{order.public_id}</b> отправлена администрации.\n"
        "Это ещё не подтверждённый заказ. Администратор свяжется с вами для уточнения деталей."
    )


@router.message(F.text == MY_ORDERS_TEXT)
async def my_orders(message: Message, session_factory: async_sessionmaker) -> None:
    async with session_factory() as session:
        orders = list(
            await session.scalars(
                select(Order)
                .where(Order.client_id == message.from_user.id)
                .order_by(Order.created_at.desc())
                .limit(20)
            )
        )
    if not orders:
        await message.answer("У вас пока нет заявок и заказов.")
        return
    await message.answer("📦 <b>Ваши заказы</b>\nВыберите запись, чтобы посмотреть детали:", reply_markup=user_orders_keyboard(orders))


@router.callback_query(F.data.startswith("u:order:"))
async def user_order_detail(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
) -> None:
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, AttributeError):
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if not order or order.client_id != callback.from_user.id:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        photo = order.proof_file_id
        text = order_text(order)
    await callback.answer()
    if photo:
        await callback.message.answer_photo(photo, caption="📸 Подтверждение по заказу")
    await callback.message.answer(text)


@router.message(F.text == CONTACT_TEXT)
async def contact_admin(message: Message, settings: Settings) -> None:
    username = settings.admin_username
    if username:
        await message.answer(
            f"📞 Напишите администрации: @{username}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Открыть чат с администрацией",
                            url=f"https://t.me/{username}",
                        )
                    ]
                ]
            ),
        )
    else:
        await message.answer("Напишите администрации через наш канал или дождитесь ответа на вашу заявку.")
