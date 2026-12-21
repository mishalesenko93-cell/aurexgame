from __future__ import annotations

import logging
from decimal import Decimal
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from config import Settings
from keyboards import (
    admin_menu,
    broadcast_target_keyboard,
    confirm_broadcast,
    confirm_remove_admin,
    order_actions,
    order_list_keyboard,
    owner_admin_list,
    status_keyboard,
)
from models import Admin, Order, OrderHistory, User
from services.notifications import broadcast_to_users, notify_admins
from services.orders import (
    KINDS,
    STATUSES,
    attach_proof,
    change_order_status,
    create_order,
    find_user_by_username,
    get_setting,
    is_admin,
    order_text,
    parse_server_number,
    parse_positive_decimal,
    set_setting,
    statistics,
)
from services.pricing import MINIMUM_ORDER_AMOUNT, calculate_order_prices, format_price
from states import AdminAdd, AdminOrderCreation, AdminProof, AdminReject, Broadcast

logger = logging.getLogger(__name__)
router = Router(name="admin")
PAGE_SIZE = 8


async def _admin_allowed(
    telegram_id: int,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> bool:
    async with session_factory() as session:
        return await is_admin(session, telegram_id, settings.owner_id)


async def _owner_allowed(telegram_id: int, settings: Settings) -> bool:
    return telegram_id == settings.owner_id


async def show_admin_menu(
    message: Message,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await message.answer("⛔ Доступ только для администрации.")
        return
    await message.answer(
        "🛠 <b>Панель управления MATRESHKA VIRTIKI</b>\nВыберите раздел:",
        reply_markup=admin_menu(message.from_user.id == settings.owner_id),
    )


async def _send_order_details(
    callback: CallbackQuery,
    order_id: int,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        require_proof = (await get_setting(session, "require_proof", "true")) == "true"
        text = order_text(order)
        history = list(
            await session.scalars(
                select(OrderHistory)
                .where(OrderHistory.order_id == order_id)
                .order_by(OrderHistory.created_at.desc(), OrderHistory.id.desc())
                .limit(10)
            )
        )
        if history:
            history_lines = [
                f"• {item.created_at:%d.%m.%Y %H:%M} · "
                f"{STATUSES.get(item.previous_status or '', 'Создан')} → "
                f"{STATUSES.get(item.new_status, item.new_status)}"
                + (f" — {escape(item.note)}" if item.note else "")
                for item in history
            ]
            text += "\n\n<b>История статусов</b>\n" + "\n".join(history_lines)
        keyboard = order_actions(order, require_proof)
    await callback.answer()
    await callback.message.answer(text, reply_markup=keyboard)


@router.message(Command("admin"))
async def admin_command(
    message: Message,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    await show_admin_menu(message, session_factory, settings)


@router.callback_query(F.data == "a:panel")
async def panel_callback(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(
        "🛠 <b>Панель управления MATRESHKA VIRTIKI</b>",
        reply_markup=admin_menu(callback.from_user.id == settings.owner_id),
    )


@router.callback_query(F.data == "a:orders:0")
@router.callback_query(F.data.startswith("a:orders:"))
async def list_orders(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        offset = max(0, int(callback.data.split(":")[2]))
    except (ValueError, IndexError):
        await callback.answer("Некорректная страница", show_alert=True)
        return
    async with session_factory() as session:
        orders = list(
            await session.scalars(
                select(Order)
                .order_by(Order.created_at.desc())
                .limit(PAGE_SIZE)
                .offset(offset)
            )
        )
        total = await session.scalar(select(func.count()).select_from(Order)) or 0
    await callback.answer()
    if not orders:
        await callback.message.answer("Заказов пока нет.")
        return
    await callback.message.answer(
        f"📋 <b>Заказы</b> · {offset + 1}–{offset + len(orders)} из {total}\n"
        "Нажмите на заказ, чтобы открыть карточку:",
        reply_markup=order_list_keyboard(orders, offset, PAGE_SIZE),
    )


@router.callback_query(F.data.startswith("a:order:"))
async def order_details(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    await _send_order_details(callback, order_id, session_factory, settings)


@router.callback_query(F.data.startswith("a:statuses:"))
async def show_statuses(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
    if order is None:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer("Выберите новый статус:", reply_markup=status_keyboard(order))


@router.callback_query(F.data.startswith("a:set:"))
async def set_order_status(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    try:
        order_id = int(parts[2])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    new_status = parts[3]
    if new_status == "cancelled":
        await callback.answer("Используйте кнопку отказа, чтобы указать причину.", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        required = (await get_setting(session, "require_proof", "true")) == "true"
        try:
            await change_order_status(
                session,
                order,
                new_status,
                callback.from_user.id,
                require_proof=required,
            )
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        client_id = order.client_id
        public_id = order.public_id
    await callback.answer(f"Статус: {STATUSES[new_status]}")
    await callback.message.answer(f"Статус заказа {public_id} обновлён: {STATUSES[new_status]}.")
    if new_status == "in_progress":
        notice = f"✅ Ваша заявка <b>{public_id}</b> принята администрацией и передана в работу."
    elif new_status == "completed":
        notice = f"Заказ <b>{public_id}</b>: {STATUSES[new_status]}."
    else:
        notice = None
    if notice:
        try:
            await callback.bot.send_message(client_id, notice)
        except TelegramAPIError:
            logger.info("Order update could not be delivered to client %s", client_id)


@router.callback_query(F.data.startswith("a:reject:"))
async def start_order_rejection(
    callback: CallbackQuery,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None or order.status in {"completed", "cancelled"}:
            await callback.answer("Заказ уже закрыт или не найден", show_alert=True)
            return
        public_id = order.public_id
    await state.clear()
    await state.set_state(AdminReject.reason)
    await state.update_data(order_id=order_id)
    await callback.answer()
    await callback.message.answer(
        f"Напишите причину отказа по заказу {public_id} (до 1000 символов).\n/cancel — отмена."
    )


@router.message(AdminReject.reason)
async def finish_order_rejection(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    reason = (message.text or "").strip()
    if not reason:
        await message.answer("Причина обязательна. Напишите её или отправьте /cancel.")
        return
    if len(reason) > 1000:
        await message.answer("Причина должна быть не длиннее 1000 символов.")
        return
    data = await state.get_data()
    async with session_factory() as session:
        order = await session.get(Order, data.get("order_id"))
        if order is None or order.status in {"completed", "cancelled"}:
            await state.clear()
            await message.answer("Заказ уже закрыт или не найден.")
            return
        try:
            await change_order_status(
                session,
                order,
                "cancelled",
                message.from_user.id,
                note=reason,
                require_proof=False,
            )
        except ValueError as exc:
            await message.answer(str(exc))
            return
        client_id, public_id = order.client_id, order.public_id
    await state.clear()
    await message.answer(f"❌ Заявка {public_id} отклонена. Причина сохранена в истории.")
    try:
        await message.bot.send_message(
            client_id,
            f"❌ Заявка <b>{escape(public_id)}</b> отклонена.\nПричина: {escape(reason)}",
        )
    except TelegramAPIError:
        logger.info("Rejection notice could not be delivered to client %s", client_id)


@router.callback_query(F.data.startswith("a:complete:"))
async def complete_order(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        required = (await get_setting(session, "require_proof", "true")) == "true"
        try:
            await change_order_status(
                session,
                order,
                "completed",
                callback.from_user.id,
                require_proof=required,
            )
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        client_id, public_id = order.client_id, order.public_id
    await callback.answer("Заказ завершён")
    await callback.message.answer(f"✅ Заказ {public_id} завершён.")
    try:
        await callback.bot.send_message(
            client_id,
            f"✅ Заказ <b>{public_id}</b> выполнен. Спасибо, что выбрали MATRESHKA VIRTIKI!",
        )
    except TelegramAPIError:
        logger.info("Completion notice could not be delivered to client %s", client_id)


@router.callback_query(F.data.startswith("a:proof:"))
async def request_proof(
    callback: CallbackQuery,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        order_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный заказ", show_alert=True)
        return
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None or order.status in {"completed", "cancelled"}:
            await callback.answer("Для этого заказа нельзя прикрепить подтверждение", show_alert=True)
            return
    await state.clear()
    await state.set_state(AdminProof.photo)
    await state.update_data(order_id=order_id)
    await callback.answer()
    await callback.message.answer(
        f"📸 Отправьте фотографию-подтверждение для заказа {order.public_id}.\n/cancel — отмена."
    )


@router.message(AdminProof.photo, F.photo)
async def receive_proof(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    data = await state.get_data()
    order_id = data.get("order_id")
    file_id = message.photo[-1].file_id
    async with session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None:
            await state.clear()
            await message.answer("Заказ не найден.")
            return
        required = (await get_setting(session, "require_proof", "true")) == "true"
        try:
            await attach_proof(session, order, file_id, message.from_user.id, require_proof=required)
        except ValueError as exc:
            await message.answer(str(exc))
            return
        public_id, client_id = order.public_id, order.client_id
        text = order_text(order)
    try:
        await message.bot.send_photo(
            client_id,
            file_id,
            caption=(
                f"📸 Подтверждение операции по заказу <b>{public_id}</b>.\n"
                "Администратор завершит заказ после проверки."
            ),
        )
    except TelegramAPIError:
        logger.info("Proof photo could not be delivered to client %s", client_id)
    await state.clear()
    await message.answer(
        f"✅ Скриншот привязан к {public_id}; клиенту отправлена фотография.\n{text}",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Завершить заказ", callback_data=f"a:complete:{order_id}")],
                [InlineKeyboardButton(text="📋 Открыть заказ", callback_data=f"a:order:{order_id}")],
            ]
        ),
    )


@router.message(AdminProof.photo)
async def proof_requires_photo(
    message: Message,
    session_factory: async_sessionmaker,
    settings: Settings,
    state: FSMContext,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    await message.answer("Пришлите фотографию как фото Telegram или отправьте /cancel.")


@router.callback_query(F.data == "a:new")
async def new_order_start(
    callback: CallbackQuery,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🛒 BUY", callback_data="a:newkind:BUY"),
                InlineKeyboardButton(text="💰 SELL", callback_data="a:newkind:SELL"),
            ],
            [InlineKeyboardButton(text="Отмена", callback_data="a:panel")],
        ]
    )
    await callback.answer()
    await callback.message.answer("Выберите тип создаваемого заказа:", reply_markup=keyboard)


@router.callback_query(F.data.startswith("a:newkind:"))
async def new_order_kind(
    callback: CallbackQuery,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    kind = callback.data.rsplit(":", 1)[1]
    if kind not in KINDS:
        await callback.answer("Неизвестный тип заказа", show_alert=True)
        return
    await state.clear()
    await state.update_data(kind=kind, created_by=callback.from_user.id)
    await state.set_state(AdminOrderCreation.client_id)
    await callback.answer()
    await callback.message.answer(
        "Введите @username клиента.\n"
        "Для поиска по username пользователь должен хотя бы раз запустить бота командой /start.\n"
        "/cancel — отмена."
    )


@router.message(AdminOrderCreation.client_id)
async def create_order_client(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    value = (message.text or "").strip()
    try:
        async with session_factory() as session:
            client = await find_user_by_username(session, value)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    client_id = client.telegram_id
    username = client.username or value.lstrip("@")
    display_name = client.full_name
    await state.update_data(
        client_id=client_id,
        telegram_username=username,
    )
    await state.set_state(AdminOrderCreation.server)
    client_label = f"@{escape(username)}"
    if display_name:
        client_label += f" · {escape(display_name)}"
    await message.answer(
        f"Клиент: {client_label}\nВведите номер сервера от 1 до 34."
    )


@router.message(AdminOrderCreation.server)
async def create_order_server(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    try:
        server = parse_server_number(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(game_server=server)
    await state.set_state(AdminOrderCreation.amount)
    await message.answer("Введите количество валюты.")


@router.message(AdminOrderCreation.amount)
async def create_order_amount(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    try:
        amount = parse_positive_decimal(message.text or "", "Количество")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    if amount < MINIMUM_ORDER_AMOUNT:
        await message.answer("Минимальная сумма заказа — 1.000.000 виртов.")
        return
    await state.update_data(amount=str(amount))
    data = await state.get_data()
    ruble_price, star_price = calculate_order_prices(data["kind"], amount)
    await state.update_data(price=str(ruble_price), star_price=str(star_price))
    await state.set_state(AdminOrderCreation.comment)
    await message.answer(
        "Стоимость рассчитана автоматически: "
        f"{format_price(ruble_price)} ₽ / {format_price(star_price)} звёзд.\n"
        "Введите комментарий или «нет»."
    )


@router.message(AdminOrderCreation.comment)
async def create_order_comment(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(message.from_user.id, session_factory, settings):
        await state.clear()
        await message.answer("⛔ Доступ только для администрации.")
        return
    comment = (message.text or "").strip()
    if comment.lower() in {"нет", "пропустить"}:
        comment = ""
    if len(comment) > 2000:
        await message.answer("Комментарий максимум 2000 символов.")
        return
    data = await state.get_data()
    async with session_factory() as session:
        order = await create_order(
            session,
            kind=data["kind"],
            client_id=data["client_id"],
            game_server=data["game_server"],
            amount=parse_positive_decimal(data["amount"], "Количество"),
            price=parse_positive_decimal(data["price"], "Стоимость"),
            star_price=parse_positive_decimal(data["star_price"], "Стоимость в звёздах"),
            telegram_username=data.get("telegram_username", ""),
            comment=comment,
            created_by=message.from_user.id,
        )
        await state.clear()
        try:
            await message.bot.send_message(
                order.client_id,
                f"📦 Администратор создал для вас заказ <b>{order.public_id}</b>.\n\n{order_text(order)}",
            )
            delivery = "Клиенту отправлено уведомление."
        except TelegramAPIError:
            delivery = "Клиент ещё не запускал бота, уведомление не доставлено."
    await message.answer(f"✅ Заказ создан.\n{order_text(order)}\n\n{delivery}")


@router.callback_query(F.data == "a:stats")
async def show_statistics(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _admin_allowed(callback.from_user.id, session_factory, settings):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with session_factory() as session:
        stats = await statistics(session)
    await callback.answer()
    await callback.message.answer(
        "📊 <b>Статистика</b>\n\n"
        f"Пользователей: {stats['users']}\n"
        f"Всего заказов: {stats['orders']}\n"
        f"Выполнено: {stats['completed']}\n"
        f"Отменено: {stats['cancelled']}\n"
        f"Покупка: {stats['buys']}\n"
        f"Скупка: {stats['sells']}\n"
        f"Оборот завершённых заказов: {stats['turnover']:,.2f} ₽"
    )


@router.callback_query(F.data == "a:admins")
async def list_admins(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Только владелец может управлять администраторами", show_alert=True)
        return
    async with session_factory() as session:
        admin_rows = list(
            await session.execute(
                select(Admin.telegram_id, User.username)
                .outerjoin(User, User.telegram_id == Admin.telegram_id)
                .order_by(Admin.telegram_id)
            )
        )
    admins = [(telegram_id, username) for telegram_id, username in admin_rows]
    text = "👥 <b>Администраторы</b>\n"
    text += "Владелец бота\n"
    text += (
        "\n".join(
            f"• @{escape(username)}" if username else "• username не указан"
            for _, username in admins
        )
        if admins
        else "Дополнительных администраторов нет."
    )
    await callback.answer()
    await callback.message.answer(text, reply_markup=owner_admin_list(admins))


@router.callback_query(F.data == "a:admin:add")
async def add_admin_start(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Только владелец может добавлять администраторов", show_alert=True)
        return
    await state.clear()
    await state.set_state(AdminAdd.telegram_id)
    await callback.answer()
    await callback.message.answer(
        "Введите @username нового администратора.\n"
        "По username можно добавить только пользователя, который уже запускал бота.\n"
        "/cancel — отмена."
    )


@router.message(AdminAdd.telegram_id)
async def add_admin_save(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(message.from_user.id, settings):
        await state.clear()
        await message.answer("⛔ Только владелец может управлять администраторами.")
        return
    value = (message.text or "").strip()
    try:
        async with session_factory() as session:
            user = await find_user_by_username(session, value)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    telegram_id = user.telegram_id
    username = user.username or value.lstrip("@")
    if telegram_id == settings.owner_id:
        await message.answer("Этот username уже принадлежит владельцу бота.")
        return
    async with session_factory() as session:
        if await session.get(Admin, telegram_id):
            await message.answer("Этот пользователь уже администратор.")
            return
        session.add(Admin(telegram_id=telegram_id, added_by=settings.owner_id))
        await session.commit()
    await state.clear()
    await message.answer(f"✅ Администратор @{escape(username)} добавлен.")
    try:
        await message.bot.send_message(telegram_id, "Вам выданы права администратора MATRESHKA VIRTIKI.")
    except TelegramAPIError:
        logger.info("Admin welcome could not be delivered to Telegram ID %s", telegram_id)


@router.callback_query(F.data.startswith("a:admin:remove:"))
async def confirm_admin_remove(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Только владелец может удалять администраторов", show_alert=True)
        return
    try:
        telegram_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректная запись администратора", show_alert=True)
        return
    if telegram_id == settings.owner_id:
        await callback.answer("Владельца бота нельзя удалить", show_alert=True)
        return
    async with session_factory() as session:
        admin = await session.get(Admin, telegram_id)
        user = await session.get(User, telegram_id)
        username = user.username if user and user.username else None
    if admin is None:
        await callback.answer("Администратор не найден", show_alert=True)
        return
    await callback.answer()
    display_name = f"@{escape(username)}" if username else "пользователя без username"
    await callback.message.answer(
        f"Удалить права у {display_name}?",
        reply_markup=confirm_remove_admin(telegram_id),
    )


@router.callback_query(F.data.startswith("a:admin:confirm:"))
async def remove_admin(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Только владелец может удалять администраторов", show_alert=True)
        return
    try:
        telegram_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректная запись администратора", show_alert=True)
        return
    if telegram_id == settings.owner_id:
        await callback.answer("Владельца бота нельзя удалить", show_alert=True)
        return
    async with session_factory() as session:
        admin = await session.get(Admin, telegram_id)
        user = await session.get(User, telegram_id)
        username = user.username if user and user.username else None
        if admin:
            await session.delete(admin)
            await session.commit()
    await callback.answer("Права удалены")
    display_name = f"@{escape(username)}" if username else "пользователя без username"
    await callback.message.answer(f"Права администратора у {display_name} сняты.")


@router.callback_query(F.data == "a:settings")
async def settings_menu(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Настройки доступны только владельцу", show_alert=True)
        return
    async with session_factory() as session:
        proof = (await get_setting(session, "require_proof", "true")) == "true"
    label = "Включено ✅" if proof else "Выключено ⚠️"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Подтверждение фото: {label}", callback_data="a:settings:proof")],
            [InlineKeyboardButton(text="⬅️ В панель", callback_data="a:panel")],
        ]
    )
    await callback.answer()
    await callback.message.answer("⚙️ <b>Настройки</b>", reply_markup=keyboard)


@router.callback_query(F.data == "a:settings:proof")
async def toggle_proof(
    callback: CallbackQuery,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Настройки доступны только владельцу", show_alert=True)
        return
    async with session_factory() as session:
        current = (await get_setting(session, "require_proof", "true")) == "true"
        await set_setting(session, "require_proof", "false" if current else "true")
    await settings_menu(callback, session_factory, settings)


@router.callback_query(F.data == "a:broadcast")
async def broadcast_start(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Рассылка доступна только владельцу", show_alert=True)
        return
    await state.clear()
    await state.set_state(Broadcast.recipient)
    await callback.answer()
    await callback.message.answer(
        "Кому отправить сообщение?",
        reply_markup=broadcast_target_keyboard(),
    )


@router.callback_query(F.data == "a:broadcast:target:all")
async def broadcast_target_all(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Рассылка доступна только владельцу", show_alert=True)
        return
    await state.update_data(broadcast_recipient_type="all", broadcast_recipient_id=None)
    await state.set_state(Broadcast.message)
    await callback.answer()
    await callback.message.answer(
        "Отправьте текст или фотографию с подписью для рассылки всем.\n/cancel — отмена."
    )


@router.callback_query(F.data == "a:broadcast:target:user")
async def broadcast_target_user(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Рассылка доступна только владельцу", show_alert=True)
        return
    await state.set_state(Broadcast.username)
    await callback.answer()
    await callback.message.answer(
        "Введите @username получателя. Пользователь должен хотя бы раз запустить бота командой /start.\n"
        "/cancel — отмена."
    )


@router.message(Broadcast.username)
async def broadcast_recipient_username(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(message.from_user.id, settings):
        await state.clear()
        await message.answer("⛔ Рассылка доступна только владельцу.")
        return
    try:
        async with session_factory() as session:
            recipient = await find_user_by_username(session, message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    username = recipient.username or (message.text or "").strip().lstrip("@")
    await state.update_data(
        broadcast_recipient_type="user",
        broadcast_recipient_id=recipient.telegram_id,
        broadcast_recipient_username=username,
    )
    await state.set_state(Broadcast.message)
    await message.answer(
        f"Получатель: @{escape(username)}. Теперь отправьте текст или фотографию с подписью.\n"
        "/cancel — отмена."
    )


@router.message(Broadcast.message)
async def broadcast_preview(
    message: Message,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(message.from_user.id, settings):
        await state.clear()
        await message.answer("⛔ Рассылка доступна только владельцу.")
        return
    text = (message.text or message.caption or "").strip()
    photo_file_id = message.photo[-1].file_id if message.photo else None
    if not text and not photo_file_id:
        await message.answer("Пришлите текст или фотографию с подписью.")
        return
    if photo_file_id and len(text) > 900:
        await message.answer("Подпись к фото должна быть не длиннее 900 символов.")
        return
    if not photo_file_id and len(text) > 4000:
        await message.answer("Текст рассылки должен быть не длиннее 4000 символов.")
        return
    data = await state.get_data()
    recipient_type = data.get("broadcast_recipient_type")
    if recipient_type == "all":
        recipient_label = "всем"
        preview_recipient = "👥 Получатели: все пользователи бота"
    elif recipient_type == "user" and isinstance(data.get("broadcast_recipient_id"), int):
        recipient_label = f"@{data.get('broadcast_recipient_username', '')}"
        preview_recipient = f"👤 Получатель: {escape(recipient_label)}"
    else:
        await state.clear()
        await message.answer("Сначала выберите получателя рассылки командой /admin.")
        return
    await state.update_data(broadcast_text=text, broadcast_photo_id=photo_file_id)
    if photo_file_id:
        caption = (
            f"👁 <b>Предпросмотр рассылки</b>\n{preview_recipient}\n\n{escape(text)}"
            if text
            else f"👁 <b>Предпросмотр рассылки</b>\n{preview_recipient}"
        )
        await message.answer_photo(
            photo_file_id,
            caption=caption,
            reply_markup=confirm_broadcast(recipient_label),
        )
    else:
        await message.answer(
            f"<b>Предпросмотр рассылки</b>\n{preview_recipient}\n\n{escape(text)}",
            reply_markup=confirm_broadcast(recipient_label),
        )


@router.callback_query(F.data == "a:broadcast:cancel")
async def broadcast_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Рассылка доступна только владельцу", show_alert=True)
        return
    await state.clear()
    await callback.answer("Рассылка отменена")
    await callback.message.answer("Рассылка отменена.")


@router.callback_query(F.data == "a:broadcast:send")
async def broadcast_send(
    callback: CallbackQuery,
    state: FSMContext,
    session_factory: async_sessionmaker,
    settings: Settings,
) -> None:
    if not await _owner_allowed(callback.from_user.id, settings):
        await callback.answer("Рассылка доступна только владельцу", show_alert=True)
        return
    data = await state.get_data()
    text = data.get("broadcast_text")
    photo_file_id = data.get("broadcast_photo_id")
    recipient_type = data.get("broadcast_recipient_type")
    if not text and not photo_file_id:
        await callback.answer("Сообщение для рассылки не найдено", show_alert=True)
        return
    if recipient_type == "user":
        recipient_id = data.get("broadcast_recipient_id")
        if not isinstance(recipient_id, int):
            await callback.answer("Получатель не найден, начните рассылку заново", show_alert=True)
            return
        recipient_ids = [recipient_id]
    elif recipient_type == "all":
        recipient_ids = None
    else:
        await callback.answer("Сначала выберите получателей", show_alert=True)
        return
    await state.clear()
    await callback.answer("Рассылка запущена")
    async with session_factory() as session:
        sent, failed = await broadcast_to_users(
            callback.bot,
            session,
            text or "",
            photo_file_id=photo_file_id,
            recipient_ids=recipient_ids,
        )
    await callback.message.answer(f"Рассылка завершена. Доставлено: {sent}; не доставлено: {failed}.")
