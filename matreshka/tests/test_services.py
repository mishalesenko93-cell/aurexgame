import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.engine import URL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from database import build_session_factory, initialize_database
from models import Admin, Order, OrderHistory, User
from keyboards import order_actions
from handlers.user import _username
from services.orders import (
    attach_proof,
    change_order_status,
    create_order,
    is_admin,
    order_text,
    parse_positive_decimal,
    parse_server_number,
    statistics,
)
from services.pricing import price_list_text, purchase_price_for_amount
from services.gist_backup import GistJsonBackup, create_sqlite_snapshot


class OrderServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings(
            bot_token="test-token",
            owner_id=100,
            channel_url="",
            admin_ids=frozenset(),
            admin_username="",
            database_url="sqlite+aiosqlite:///:memory:",
            require_proof_default=True,
            log_level="INFO",
        )
        self.factory, self.engine = build_session_factory(self.settings.database_url)
        await initialize_database(self.factory, self.settings)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_order_id_is_unique_and_matches_required_format(self):
        async with self.factory() as session:
            orders = []
            for _ in range(2):
                orders.append(
                    await create_order(
                        session,
                        kind="BUY",
                        client_id=200,
                        game_server="Server 1",
                        amount=Decimal("250000"),
                        price=None,
                        telegram_username="client",
                        comment="test",
                        created_by=100,
                    )
                )
            self.assertNotEqual(orders[0].public_id, orders[1].public_id)
            for order in orders:
                self.assertRegex(order.public_id, r"^MV-\d{8}-[A-F0-9]{6}$")
            history = list(
                await session.scalars(select(OrderHistory).order_by(OrderHistory.id))
            )
            self.assertEqual(len(history), 2)

    async def test_order_cannot_complete_without_required_proof(self):
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="SELL",
                client_id=201,
                game_server="Server 2",
                amount=Decimal("1000"),
                price=Decimal("500"),
                telegram_username="seller",
                comment="",
                created_by=100,
            )
            await change_order_status(
                session, order, "in_progress", 100, require_proof=True
            )
            with self.assertRaisesRegex(ValueError, "скриншот"):
                await change_order_status(
                    session, order, "completed", 100, require_proof=True
                )
            await attach_proof(
                session, order, "telegram-file-id", 100, require_proof=True
            )
            self.assertEqual(order.status, "awaiting_confirmation")
            self.assertEqual(order.proof_file_id, "telegram-file-id")
            await change_order_status(
                session, order, "completed", 100, require_proof=True
            )
            self.assertEqual(order.status, "completed")

    async def test_completed_and_cancelled_orders_are_terminal(self):
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="BUY",
                client_id=202,
                game_server="Server 3",
                amount=Decimal("50"),
                price=Decimal("25"),
                telegram_username="buyer",
                comment="",
                created_by=100,
            )
            await change_order_status(
                session,
                order,
                "cancelled",
                100,
                note="Цена не согласована",
                require_proof=False,
            )
            latest = await session.scalar(
                select(OrderHistory)
                .where(OrderHistory.order_id == order.id)
                .order_by(OrderHistory.id.desc())
            )
            self.assertEqual(latest.note, "Цена не согласована")
            with self.assertRaises(ValueError):
                await change_order_status(session, order, "in_progress", 100, require_proof=False)

    async def test_owner_is_immutable_and_admin_role_is_database_backed(self):
        async with self.factory() as session:
            self.assertTrue(await is_admin(session, 100, 100))
            self.assertFalse(await is_admin(session, 101, 100))
            session.add(Admin(telegram_id=101, added_by=100))
            await session.commit()
            self.assertTrue(await is_admin(session, 101, 100))
            self.assertNotEqual(self.settings.owner_id, 101)

    async def test_statistics_counts_users_orders_and_completed_turnover(self):
        async with self.factory() as session:
            session.add(User(telegram_id=210, username="one", full_name="One"))
            await session.flush()
            order = await create_order(
                session,
                kind="BUY",
                client_id=210,
                game_server="Server 1",
                amount=Decimal("10"),
                price=Decimal("150"),
                telegram_username="one",
                comment="",
                created_by=100,
            )
            await change_order_status(session, order, "in_progress", 100, require_proof=False)
            await change_order_status(session, order, "completed", 100, require_proof=False)
            sell_order = await create_order(
                session,
                kind="SELL",
                client_id=210,
                game_server="Server 1",
                amount=Decimal("10"),
                price=Decimal("123.45"),
                telegram_username="one",
                comment="",
                created_by=100,
            )
            await change_order_status(
                session, sell_order, "in_progress", 100, require_proof=False
            )
            await change_order_status(
                session, sell_order, "completed", 100, require_proof=False
            )
            result = await statistics(session)
            self.assertEqual(result["orders"], 2)
            self.assertEqual(result["completed"], 2)
            self.assertEqual(result["turnover"], Decimal("123.45"))
            self.assertEqual(result["buys"], 1)
            self.assertEqual(result["sells"], 1)

    async def test_numeric_input_validation(self):
        self.assertEqual(parse_positive_decimal("1 250", "Количество"), Decimal("1250.00"))
        for value in ("250000", "2.500.000", "2,500,000", "2 500 000"):
            with self.subTest(value=value):
                self.assertEqual(
                    parse_positive_decimal(value, "Количество"),
                    Decimal("2500000.00") if value != "250000" else Decimal("250000.00"),
                )
        for invalid in ("0", "-1", "abc", "NaN", "1.0001", "2.50.00"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                parse_positive_decimal(invalid, "Количество")

    async def test_server_number_range_and_normalization(self):
        self.assertEqual(parse_server_number("05"), "5")
        self.assertEqual(parse_server_number("34"), "34")
        for invalid in ("0", "35", "сервер 5", "5.0"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                parse_server_number(invalid)

    async def test_username_prompt_does_not_accept_arbitrary_words(self):
        self.assertEqual(_username("my_user123", None), "my_user123")
        self.assertEqual(_username("нет", None), "")
        with self.assertRaises(ValueError):
            _username("Да", None)

    async def test_price_list_contains_supplied_prices_and_contact(self):
        text = price_list_text("anklesy")
        for item in ("3КК — 275 ₽ / 250 звёзд", "100КК — 12 000 ₽ / 10 000 звёзд"):
            self.assertIn(item, text)
        self.assertIn("Бонусы при каждой покупке", text)
        self.assertIn('href="https://t.me/anklesy"', text)
        self.assertIn('href="https://t.me/matreshka_virti_bot"', text)

    def test_purchase_price_uses_stars_and_custom_amounts_need_a_quote(self):
        self.assertEqual(
            purchase_price_for_amount(Decimal("2000000")),
            Decimal("150"),
        )
        self.assertEqual(
            purchase_price_for_amount(Decimal("100000000")),
            Decimal("6000"),
        )
        self.assertIsNone(purchase_price_for_amount(Decimal("2500000")))

    async def test_buy_order_displays_the_star_price(self):
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="BUY",
                client_id=221,
                game_server="5",
                amount=Decimal("2000000"),
                price=purchase_price_for_amount(Decimal("2000000")),
                telegram_username="buyer",
                comment="",
                created_by=100,
            )
        self.assertIn("Стоимость: 150 звёзд", order_text(order))

    async def test_gist_backup_json_encrypts_and_restores_database_bytes(self):
        key = Fernet.generate_key().decode("ascii")
        backup = GistJsonBackup("gist-id", "token-for-test", key)
        document = backup._encode_snapshot(b"database snapshot")
        self.assertNotIn("database snapshot", document)
        self.assertEqual(backup._decode_snapshot(document), b"database snapshot")

    async def test_gist_restore_recreates_sqlite_database(self):
        key = Fernet.generate_key().decode("ascii")
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.sqlite"
            connection = sqlite3.connect(source_path)
            connection.execute("CREATE TABLE requests (id INTEGER, body TEXT)")
            connection.execute("INSERT INTO requests VALUES (1, 'saved')")
            connection.commit()
            connection.close()
            snapshot = create_sqlite_snapshot(source_path)

            class StubGistBackup(GistJsonBackup):
                async def _download(self):
                    return self._encode_snapshot(snapshot)

            backup = StubGistBackup("gist-id", "test-token", key)
            target_path = Path(directory) / "restored.sqlite"
            database_url = str(
                URL.create(
                    drivername="sqlite+aiosqlite",
                    database=str(target_path),
                )
            )
            self.assertTrue(await backup.restore(database_url))
            connection = sqlite3.connect(target_path)
            try:
                row = connection.execute("SELECT id, body FROM requests").fetchone()
            finally:
                connection.close()
            self.assertEqual(row, (1, "saved"))

    async def test_pending_order_shows_explicit_accept_and_reject_actions(self):
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="BUY",
                client_id=220,
                game_server="5",
                amount=Decimal("2500000"),
                price=None,
                telegram_username="buyer_user",
                comment="",
                created_by=100,
            )
        markup = order_actions(order, require_proof=True)
        callbacks = {
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
            if button.callback_data
        }
        self.assertIn(f"a:set:{order.id}:in_progress", callbacks)
        self.assertIn(f"a:reject:{order.id}", callbacks)
        self.assertNotIn(f"a:complete:{order.id}", callbacks)
        details = order_text(order)
        self.assertIn("Сервер: 05", details)
        self.assertIn("Количество: 2 500 000.00", details)
        self.assertIn("Стоимость: Уточняется по прайс-листу", details)


if __name__ == "__main__":
    unittest.main()
