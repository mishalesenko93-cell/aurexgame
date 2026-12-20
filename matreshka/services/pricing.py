import re
from decimal import Decimal, ROUND_HALF_UP
from html import escape

MINIMUM_ORDER_AMOUNT = Decimal("1000000")

SALE_RUBLE_TIERS = (
    (Decimal("1000000"), Decimal("275") / Decimal("3")),
    (Decimal("3000000"), Decimal("275")),
    (Decimal("5000000"), Decimal("450")),
    (Decimal("10000000"), Decimal("750")),
    (Decimal("15000000"), Decimal("1300")),
    (Decimal("50000000"), Decimal("3999")),
    (Decimal("100000000"), Decimal("6999")),
)
SALE_STAR_TIERS = (
    (Decimal("1000000"), Decimal("100")),
    (Decimal("2000000"), Decimal("150")),
    (Decimal("3000000"), Decimal("250")),
    (Decimal("5000000"), Decimal("400")),
    (Decimal("10000000"), Decimal("700")),
    (Decimal("15000000"), Decimal("1000")),
    (Decimal("50000000"), Decimal("3000")),
    (Decimal("100000000"), Decimal("6000")),
)
BUYBACK_RUBLE_TIERS = (
    (Decimal("1000000"), Decimal("150")),
    (Decimal("5000000"), Decimal("750")),
    (Decimal("7000000"), Decimal("1100")),
    (Decimal("10000000"), Decimal("2200")),
    (Decimal("50000000"), Decimal("5500")),
    (Decimal("100000000"), Decimal("12000")),
)
BUYBACK_STAR_TIERS = (
    (Decimal("1000000"), Decimal("100")),
    (Decimal("5000000"), Decimal("500")),
    (Decimal("7000000"), Decimal("800")),
    (Decimal("10000000"), Decimal("1500")),
    (Decimal("50000000"), Decimal("4000")),
    (Decimal("100000000"), Decimal("10000")),
)


def _interpolate_price(amount: Decimal, tiers: tuple[tuple[Decimal, Decimal], ...]) -> Decimal:
    if amount <= tiers[0][0]:
        lower, upper = tiers[0], tiers[1]
    else:
        lower = tiers[-2]
        upper = tiers[-1]
        for left, right in zip(tiers, tiers[1:]):
            if amount <= right[0]:
                lower, upper = left, right
                break
    amount_delta = upper[0] - lower[0]
    price_delta = upper[1] - lower[1]
    price = lower[1] + (amount - lower[0]) * price_delta / amount_delta
    return price.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def calculate_order_prices(kind: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    if amount < MINIMUM_ORDER_AMOUNT:
        raise ValueError("Минимальная сумма заказа — 1.000.000 виртов.")
    if kind == "BUY":
        ruble_tiers, star_tiers = SALE_RUBLE_TIERS, SALE_STAR_TIERS
    elif kind == "SELL":
        ruble_tiers, star_tiers = BUYBACK_RUBLE_TIERS, BUYBACK_STAR_TIERS
    else:
        raise ValueError("Неизвестный тип заказа")
    return _interpolate_price(amount, ruble_tiers), _interpolate_price(amount, star_tiers)


def format_price(value: Decimal) -> str:
    return f"{value:,.0f}".replace(",", ".")


def price_list_text(contact_username: str = "anklesy") -> str:
    candidate = contact_username.strip().lstrip("@")
    username = escape(
        candidate if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", candidate) else "anklesy"
    )
    return (
        "💜 <b>ПРОДАЖА / СКУПКА ВИРТОВ</b>\n"
        "Прайс действует на всех серверах (1–34).\n"
        "Минимальный заказ — 1.000.000 виртов.\n\n"
        "⭐️ <b>ПРОДАЖА ВИРТОВ</b>\n"
        "1КК — ≈92 ₽ / 100 звёзд\n"
        "2КК — ≈183 ₽ / 150 звёзд\n"
        "3КК — 275 ₽ / 250 звёзд\n"
        "5КК — 450 ₽ / 400 звёзд\n"
        "10КК — 750 ₽ / 700 звёзд\n"
        "15КК — 1 300 ₽ / 1 000 звёзд\n"
        "50КК — 3 999 ₽ / 3 000 звёзд\n"
        "100КК — 6 999 ₽ / 6 000 звёзд\n\n"
        "💰 <b>СКУПКА ВИРТОВ</b>\n"
        "5КК — 750 ₽ / 500 звёзд\n"
        "7КК — 1 100 ₽ / 800 звёзд\n"
        "10КК — 2 200 ₽ / 1 500 звёзд\n"
        "50КК — 5 500 ₽ / 4 000 звёзд\n"
        "100КК — 12 000 ₽ / 10 000 звёзд\n\n"
        "Промежуточные суммы рассчитываются автоматически по тарифам; ниже минимума заказа нет.\n"
        "⚡️ Бонусы при каждой покупке!\n\n"
        "📩 Покупка и продажа: "
        f"<a href=\"https://t.me/{username}\">@{username}</a> "
        '<a href="https://t.me/matreshka_virti_bot">@matreshka_virti_bot</a>'
    )
