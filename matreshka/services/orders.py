from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Admin, Order, OrderHistory, Setting, User, utcnow
from services.pricing import MINIMUM_ORDER_AMOUNT

STATUSES = {
    "pending": "🟡 Ожидает выполнения",
    "in_progress": "🔵 В процессе",
    "awaiting_confirmation": "🟠 Ожидает подтверждения",
    "completed": "🟢 Выполнен",
    "cancelled": "🔴 Отменён",
}
KINDS = {"BUY": "🛒 Покупка виртов", "SELL": "💰 Продажа виртов"}
TERMINAL_STATUSES = {"completed", "cancelled"}
TRANSITIONS = {
    "pending": {"in_progress", "cancelled", "awaiting_confirmation"},
    "in_progress": {"pending", "awaiting_confirmation", "cancelled", "completed"},
    "awaiting_confirmation": {"in_progress", "cancelled", "completed"},
    "completed": set(),
    "cancelled": set(),
}


def parse_positive_decimal(value: str, field_name: str) -> Decimal:
    raw = value.strip().replace("\u00a0", " ").replace("\u202f", " ")
    if not raw:
        raise ValueError(f"{field_name}: введите число, например 250000")
    if " " in raw:
        last_punctuation = max(raw.rfind("."), raw.rfind(","))
        spaced_integer = raw if last_punctuation < 0 else raw[:last_punctuation]
        if not (
            spaced_integer.isdigit()
            or re.fullmatch(r"\d{1,3}(?: \d{3})+", spaced_integer)
        ):
            raise ValueError(f"{field_name}: неверный формат разделителей разрядов")
        raw = raw.replace(" ", "")
    punctuation = {char for char in raw if char in ".,"}
    decimal_separator = None
    integer_part = raw
    fraction_part = ""
    if len(punctuation) == 2:
        decimal_separator = max(punctuation, key=raw.rfind)
        grouping_separator = "," if decimal_separator == "." else "."
        integer_part, fraction_part = raw.rsplit(decimal_separator, 1)
        grouping_pattern = rf"\d{{1,3}}(?:{re.escape(grouping_separator)}\d{{3}})+"
        if not (
            integer_part.isdigit()
            or re.fullmatch(grouping_pattern, integer_part)
        ):
            raise ValueError(f"{field_name}: неверный формат разделителей разрядов")
        if not fraction_part.isdigit() or len(fraction_part) > 2:
            raise ValueError(f"{field_name}: допускается не более двух знаков после запятой")
        raw = integer_part.replace(grouping_separator, "") + "." + fraction_part
    elif len(punctuation) == 1:
        separator = next(iter(punctuation))
        pieces = raw.split(separator)
        if len(pieces) > 2:
            grouping_pattern = rf"\d{{1,3}}(?:{re.escape(separator)}\d{{3}})+"
            if not re.fullmatch(grouping_pattern, raw):
                raise ValueError(f"{field_name}: неверный формат разделителей разрядов")
            raw = raw.replace(separator, "")
        else:
            integer_part, fraction_part = pieces
            if len(fraction_part) == 3 and integer_part.isdigit():
                raw = integer_part + fraction_part
            elif integer_part.isdigit() and fraction_part.isdigit() and len(fraction_part) <= 2:
                raw = integer_part + "." + fraction_part
            else:
                raise ValueError(f"{field_name}: неверный формат числа")
    try:
        result = Decimal(raw)
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"{field_name}: введите число, например 250000") from exc
    if not result.is_finite() or result <= 0 or result > Decimal("999999999999999999"):
        raise ValueError(f"{field_name}: значение должно быть больше нуля")
    if result.as_tuple().exponent < -2:
        raise ValueError(f"{field_name}: допускается не более двух знаков после запятой")
    return result.quantize(Decimal("0.01"))


def parse_server_number(value: str) -> str:
    text = value.strip()
    if not re.fullmatch(r"\d{1,2}", text):
        raise ValueError("Введите номер сервера от 1 до 34.")
    number = int(text)
    if not 1 <= number <= 34:
        raise ValueError("Введите номер сервера от 1 до 34.")
    return str(number)


def generate_public_id() -> str:
    return f"MV-{datetime.now(timezone.utc):%Y%m%d}-{secrets.token_hex(3).upper()}"


async def upsert_user(
    session: AsyncSession,
    telegram_id: int,
    username: str | None = None,
    full_name: str = "",
) -> User:
    if username is not None:
        stale_matches = await session.scalars(
            select(User).where(
                func.lower(User.username) == username.lower(),
                User.telegram_id != telegram_id,
            )
        )
        for stale_user in stale_matches:
            stale_user.username = None
    user = await session.get(User, telegram_id)
    if user is None:
        user = User(
            telegram_id=telegram_id,
            username=username,
            full_name=full_name[:128],
        )
        session.add(user)
    else:
        user.username = username
        if full_name:
            user.full_name = full_name[:128]
        user.last_seen_at = utcnow()
    await session.flush()
    return user


async def find_user_by_username(session: AsyncSession, value: str) -> User:
    value = value.strip()
    username = value[1:] if value.startswith("@") else value
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username):
        raise ValueError("Введите Telegram username в формате @username.")
    matches = list(
        await session.scalars(
            select(User)
            .where(func.lower(User.username) == username.lower())
            .limit(2)
        )
    )
    if not matches:
        raise ValueError(
            f"Пользователь @{username} не найден. Он должен сначала запустить бота командой /start."
        )
    if len(matches) > 1:
        raise ValueError(
            f"Для @{username} найдено несколько профилей. Попросите нужного человека отправить /start боту и повторите."
        )
    return matches[0]


async def is_admin(session: AsyncSession, telegram_id: int, owner_id: int) -> bool:
    if telegram_id == owner_id:
        return True
    return await session.get(Admin, telegram_id) is not None


async def is_owner(telegram_id: int, owner_id: int) -> bool:
    return telegram_id == owner_id


async def get_setting(session: AsyncSession, key: str, default: str = "") -> str:
    setting = await session.get(Setting, key)
    return setting.value if setting else default


async def set_setting(session: AsyncSession, key: str, value: str) -> None:
    setting = await session.get(Setting, key)
    if setting is None:
        session.add(Setting(key=key, value=value))
    else:
        setting.value = value
        setting.updated_at = utcnow()
    await session.commit()


async def create_order(
    session: AsyncSession,
    *,
    kind: str,
    client_id: int,
    game_server: str,
    amount: Decimal,
    price: Decimal | None,
    telegram_username: str,
    comment: str,
    created_by: int,
    star_price: Decimal | None = None,
) -> Order:
    if kind not in KINDS:
        raise ValueError("Неизвестный тип заказа")
    if amount < MINIMUM_ORDER_AMOUNT:
        raise ValueError("Минимальная сумма заказа — 1.000.000 виртов.")
    client = await session.get(User, client_id)
    if client is None:
        client = User(telegram_id=client_id, username=None, full_name="")
        session.add(client)
        await session.flush()
    for _ in range(10):
        public_id = generate_public_id()
        existing = await session.scalar(select(Order.id).where(Order.public_id == public_id))
        if existing is None:
            break
    else:
        raise RuntimeError("Не удалось сгенерировать уникальный номер заказа")
    order = Order(
        public_id=public_id,
        kind=kind,
        client_id=client_id,
        game_server=game_server[:80],
        amount=amount,
        price=price,
        star_price=star_price,
        telegram_username=telegram_username[:64].lstrip("@"),
        comment=comment[:2000],
        status="pending",
        created_by=created_by,
    )
    session.add(order)
    await session.flush()
    session.add(
        OrderHistory(
            order_id=order.id,
            changed_by=created_by,
            previous_status=None,
            new_status="pending",
            note="Заказ создан",
        )
    )
    await session.commit()
    await session.refresh(order)
    return order


async def change_order_status(
    session: AsyncSession,
    order: Order,
    new_status: str,
    actor_id: int,
    note: str = "",
    *,
    require_proof: bool,
) -> None:
    if new_status not in STATUSES:
        raise ValueError("Неизвестный статус")
    if new_status not in TRANSITIONS.get(order.status, set()):
        raise ValueError("Этот переход статуса недоступен")
    if new_status == "completed" and require_proof and not order.proof_file_id:
        raise ValueError("Сначала прикрепите скриншот подтверждения")
    previous = order.status
    order.status = new_status
    order.updated_at = utcnow()
    if new_status == "completed":
        order.completed_by = actor_id
        order.completed_at = utcnow()
    session.add(
        OrderHistory(
            order_id=order.id,
            changed_by=actor_id,
            previous_status=previous,
            new_status=new_status,
            note=note[:1000],
        )
    )
    await session.commit()


async def attach_proof(
    session: AsyncSession,
    order: Order,
    file_id: str,
    actor_id: int,
    *,
    require_proof: bool,
) -> None:
    if order.status in TERMINAL_STATUSES:
        raise ValueError("Для завершённого или отменённого заказа подтверждение не добавляется")
    previous = order.status
    order.proof_file_id = file_id
    order.status = "awaiting_confirmation"
    order.updated_at = utcnow()
    session.add(
        OrderHistory(
            order_id=order.id,
            changed_by=actor_id,
            previous_status=previous,
            new_status="awaiting_confirmation",
            note="Администратор прикрепил скриншот подтверждения"
            if require_proof
            else "Прикреплено дополнительное подтверждение",
        )
    )
    await session.commit()


async def get_order_by_public_id(session: AsyncSession, public_id: str) -> Order | None:
    return await session.scalar(select(Order).where(Order.public_id == public_id))


def order_text(order: Order) -> str:
    kind = KINDS.get(order.kind, order.kind)
    status = STATUSES.get(order.status, order.status)
    amount = _format_decimal(order.amount)
    prices = []
    if order.price is not None:
        prices.append(f"{_format_decimal(order.price)} ₽")
    if order.star_price is not None:
        prices.append(f"{_format_decimal(order.star_price)} ⭐️")
    price = " · ".join(prices) if prices else "Не рассчитана"
    lines = [
        f"🧾 <b>Заявка {escape(order.public_id)}</b>",
        f"{kind}",
        f"{status}",
        f"🎮 <b>Сервер:</b> {escape(order.game_server)}",
        f"📦 <b>Количество:</b> {amount}",
        f"💳 <b>Стоимость:</b> {price}",
    ]
    if order.telegram_username:
        lines.append(f"👤 <b>Telegram:</b> @{escape(order.telegram_username)}")
    if order.comment:
        lines.append(f"💬 <b>Комментарий:</b> {escape(order.comment)}")
    return "\n".join(lines)


def _format_decimal(value: Decimal) -> str:
    formatted = f"{value:,.2f}"
    formatted = formatted.rstrip("0").rstrip(".")
    integer_part, _, fractional_part = formatted.partition(".")
    integer_part = integer_part.replace(",", ".")
    return f"{integer_part},{fractional_part}" if fractional_part else integer_part


async def statistics(session: AsyncSession) -> dict[str, int | Decimal]:
    total_users = await session.scalar(select(func.count()).select_from(User)) or 0
    total_orders = await session.scalar(select(func.count()).select_from(Order)) or 0
    completed = await session.scalar(
        select(func.count()).select_from(Order).where(Order.status == "completed")
    ) or 0
    cancelled = await session.scalar(
        select(func.count()).select_from(Order).where(Order.status == "cancelled")
    ) or 0
    buys = await session.scalar(
        select(func.count()).select_from(Order).where(Order.kind == "BUY")
    ) or 0
    sells = await session.scalar(
        select(func.count()).select_from(Order).where(Order.kind == "SELL")
    ) or 0
    turnover = await session.scalar(
        select(func.coalesce(func.sum(Order.price), 0)).where(
            Order.status == "completed", Order.price.is_not(None)
        )
    ) or Decimal("0")
    return {
        "users": total_users,
        "orders": total_orders,
        "completed": completed,
        "cancelled": cancelled,
        "buys": buys,
        "sells": sells,
        "turnover": Decimal(turnover),
    }
