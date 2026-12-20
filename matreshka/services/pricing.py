import re
from decimal import Decimal
from html import escape


PURCHASE_STAR_PRICES = {
    Decimal("1000000"): Decimal("100"),
    Decimal("2000000"): Decimal("150"),
    Decimal("3000000"): Decimal("250"),
    Decimal("5000000"): Decimal("400"),
    Decimal("10000000"): Decimal("700"),
    Decimal("15000000"): Decimal("1000"),
    Decimal("50000000"): Decimal("3000"),
    Decimal("100000000"): Decimal("6000"),
}


def purchase_price_for_amount(amount: Decimal) -> Decimal | None:
    return PURCHASE_STAR_PRICES.get(amount)


def price_list_text(contact_username: str = "anklesy") -> str:
    candidate = contact_username.strip().lstrip("@")
    username = escape(
        candidate if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", candidate) else "anklesy"
    )
    return (
        "💜 <b>ПРОДАЖА / СКУПКА ВИРТОВ</b>\n"
        "Прайс действует на всех серверах (1–34).\n\n"
        "⭐️ <b>ПРОДАЖА ВИРТОВ</b>\n"
        "1КК — цена не указана / 100 звёзд\n"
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
        "Для любой другой суммы цену и количество звёзд уточняйте у администрации.\n"
        "⚡️ Бонусы при каждой покупке!\n\n"
        "📩 Покупка и продажа: "
        f"<a href=\"https://t.me/{username}\">@{username}</a> "
        '<a href="https://t.me/matreshka_virti_bot">@matreshka_virti_bot</a>'
    )
