import re

from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

from config import Settings
from models import Order
from services.orders import STATUSES

BUY_TEXT = "🛒 Купить вирты"
SELL_TEXT = "💰 Продать вирты"
MY_ORDERS_TEXT = "📦 Мои заказы"
CONTACT_TEXT = "📞 Связаться с администрацией"
PRICE_LIST_TEXT = "💸 Прайс-лист"
ADMIN_TEXT = "🛠 Админ-панель"
START_TEXT = "🏠 /start"


def main_menu(settings: Settings, is_admin: bool = False) -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.row(KeyboardButton(text=BUY_TEXT), KeyboardButton(text=SELL_TEXT))
    builder.row(KeyboardButton(text=PRICE_LIST_TEXT))
    builder.row(KeyboardButton(text=MY_ORDERS_TEXT))
    builder.row(KeyboardButton(text=CONTACT_TEXT))
    builder.row(KeyboardButton(text=START_TEXT))
    if is_admin:
        builder.row(KeyboardButton(text=ADMIN_TEXT))
    return builder.as_markup(resize_keyboard=True, input_field_placeholder="Выберите действие")


def channel_keyboard(settings: Settings) -> InlineKeyboardMarkup | None:
    if not settings.channel_url:
        return None
    builder = InlineKeyboardBuilder()
    builder.button(text="📢 Наш Telegram-канал", url=settings.channel_url)
    return builder.as_markup()


def order_contact_keyboard(settings: Settings) -> InlineKeyboardMarkup:
    username = settings.admin_username
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username):
        username = "anklesy"
    builder = InlineKeyboardBuilder()
    builder.button(text="✉️ Оформить заказ", url=f"https://t.me/{username}")
    return builder.as_markup()


def admin_menu(is_owner: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Все заказы", callback_data="a:orders:0")
    builder.button(text="➕ Создать заказ", callback_data="a:new")
    builder.button(text="📊 Статистика", callback_data="a:stats")
    if is_owner:
        builder.button(text="👥 Администраторы", callback_data="a:admins")
        builder.button(text="📢 Рассылка", callback_data="a:broadcast")
        builder.button(text="⚙️ Настройки", callback_data="a:settings")
    builder.adjust(2, 1, 2, 1)
    return builder.as_markup()


def order_list_keyboard(orders: list[Order], offset: int, page_size: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for order in orders:
        icon = "🛒" if order.kind == "BUY" else "💰"
        status = STATUSES.get(order.status, order.status)
        builder.button(
            text=f"{icon} {order.public_id} · {status.split(' ', 1)[0]}",
            callback_data=f"a:order:{order.id}",
        )
    if offset > 0:
        builder.button(text="⬅️ Назад", callback_data=f"a:orders:{max(0, offset - page_size)}")
    if len(orders) == page_size:
        builder.button(text="Вперёд ➡️", callback_data=f"a:orders:{offset + page_size}")
    builder.adjust(1)
    return builder.as_markup()


def order_actions(order: Order, require_proof: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if order.status not in {"completed", "cancelled"}:
        if order.status == "pending":
            builder.button(text="✅ Принять заявку", callback_data=f"a:set:{order.id}:in_progress")
        reason_label = "❌ Отклонить заявку" if order.status == "pending" else "❌ Отменить с причиной"
        builder.button(text=reason_label, callback_data=f"a:reject:{order.id}")
        builder.button(text="🔄 Изменить статус", callback_data=f"a:statuses:{order.id}")
        builder.button(text="📸 Прикрепить подтверждение", callback_data=f"a:proof:{order.id}")
        if order.status in {"in_progress", "awaiting_confirmation"} and (
            not require_proof or order.proof_file_id
        ):
            builder.button(text="✅ Завершить заказ", callback_data=f"a:complete:{order.id}")
    builder.button(text="⬅️ К заказам", callback_data="a:orders:0")
    builder.adjust(1)
    return builder.as_markup()


def status_keyboard(order: Order) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    available = {
        "pending": ("in_progress", "awaiting_confirmation"),
        "in_progress": ("pending", "awaiting_confirmation", "completed"),
        "awaiting_confirmation": ("in_progress", "completed"),
    }.get(order.status, ())
    for status in available:
        builder.button(text=STATUSES[status], callback_data=f"a:set:{order.id}:{status}")
    builder.button(text="⬅️ Назад", callback_data=f"a:order:{order.id}")
    builder.adjust(1)
    return builder.as_markup()


def user_orders_keyboard(orders: list[Order]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for order in orders:
        builder.button(
            text=f"{order.public_id} · {STATUSES.get(order.status, order.status)}",
            callback_data=f"u:order:{order.id}",
        )
    builder.adjust(1)
    return builder.as_markup()


def owner_admin_list(admins: list[tuple[int, str | None]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for telegram_id, username in admins:
        label = f"@{username}" if username else "админа без username"
        builder.button(text=f"🗑 Удалить {label}", callback_data=f"a:admin:remove:{telegram_id}")
    builder.button(text="➕ Добавить администратора", callback_data="a:admin:add")
    builder.button(text="⬅️ В панель", callback_data="a:panel")
    builder.adjust(1)
    return builder.as_markup()


def confirm_remove_admin(telegram_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Да, удалить", callback_data=f"a:admin:confirm:{telegram_id}")
    builder.button(text="Отмена", callback_data="a:admins")
    builder.adjust(1)
    return builder.as_markup()


def broadcast_target_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👥 Всем пользователям", callback_data="a:broadcast:target:all")
    builder.button(text="👤 Одному по username", callback_data="a:broadcast:target:user")
    builder.button(text="Отмена", callback_data="a:broadcast:cancel")
    builder.adjust(1)
    return builder.as_markup()


def confirm_broadcast(recipient_label: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=f"📢 Отправить: {recipient_label}", callback_data="a:broadcast:send")
    builder.button(text="Отмена", callback_data="a:broadcast:cancel")
    builder.adjust(1)
    return builder.as_markup()
