import asyncio
import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
from aiogram.enums import ParseMode
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from database import build_session_factory, initialize_database
from main import BOT_COMMANDS, _backup_loop, configure_bot_commands
from models import Admin, Order, OrderHistory, User
from keyboards import (
    START_TEXT,
    admin_menu,
    broadcast_target_keyboard,
    confirm_broadcast,
    main_menu,
    order_actions,
    order_contact_keyboard,
    owner_admin_list,
)
from handlers.user import _username
from services.notifications import broadcast_to_users, notify_admins
from services.orders import (
    attach_proof,
    change_order_status,
    create_order,
    find_user_by_username,
    is_admin,
    order_text,
    parse_positive_decimal,
    parse_server_number,
    statistics,
    upsert_user,
)
from services.pricing import (
    MINIMUM_ORDER_AMOUNT,
    calculate_order_prices,
    format_price,
    price_list_text,
)
from services.gist_backup import GistJsonBackup, create_sqlite_snapshot


class BackupStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_command_is_available_in_telegram_command_menu(self):
        commands = {command.command for command in BOT_COMMANDS}

        self.assertIn("start", commands)
        self.assertIn("admin", commands)

    async def test_commands_are_published_to_default_and_private_chat_scopes(self):
        bot = AsyncMock()
        await configure_bot_commands(bot)

        calls = bot.set_my_commands.await_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            {call.kwargs["scope"].type for call in calls},
            {"default", "all_private_chats"},
        )

    async def test_backup_loop_saves_immediately_on_startup(self):
        first_save_started = asyncio.Event()

        class StubBackup:
            async def save(self, database_url):
                first_save_started.set()

        task = asyncio.create_task(_backup_loop(StubBackup(), "sqlite:///unused"))
        try:
            await asyncio.wait_for(first_save_started.wait(), timeout=1)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task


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
                        amount=Decimal("1000000"),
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

    async def test_user_lookup_accepts_username_with_or_without_at_sign(self):
        async with self.factory() as session:
            session.add(User(telegram_id=314, username="Example_User", full_name="Example"))
            await session.commit()
            by_handle = await find_user_by_username(session, "@example_user")
            without_at = await find_user_by_username(session, "EXAMPLE_USER")

        self.assertEqual(by_handle.telegram_id, 314)
        self.assertEqual(without_at.telegram_id, 314)

    async def test_user_lookup_requires_a_registered_bot_user(self):
        async with self.factory() as session:
            with self.assertRaisesRegex(ValueError, "должен сначала запустить бота"):
                await find_user_by_username(session, "@unknown_user")

    async def test_user_lookup_rejects_ambiguous_stale_usernames(self):
        async with self.factory() as session:
            session.add_all(
                [
                    User(telegram_id=315, username="old_handle", full_name="First"),
                    User(telegram_id=316, username="old_handle", full_name="Second"),
                ]
            )
            await session.commit()
            with self.assertRaisesRegex(ValueError, "несколько профилей"):
                await find_user_by_username(session, "@old_handle")

    async def test_user_lookup_does_not_accept_a_numeric_id_or_malformed_handle(self):
        async with self.factory() as session:
            for value in ("123456", "@@valid_name", "bad!name"):
                with self.subTest(value=value):
                    with self.assertRaisesRegex(ValueError, "username"):
                        await find_user_by_username(session, value)

    async def test_starting_with_a_reused_username_clears_the_stale_profile(self):
        async with self.factory() as session:
            session.add(User(telegram_id=317, username="reused_name", full_name="Old"))
            await session.commit()
            await upsert_user(session, 318, "reused_name", "New")
            old_user = await session.get(User, 317)
            resolved = await find_user_by_username(session, "@reused_name")

        self.assertIsNone(old_user.username)
        self.assertEqual(resolved.telegram_id, 318)

    async def test_admin_removal_keyboard_shows_username_not_telegram_id(self):
        markup = owner_admin_list([(123456789, "staff_user")])
        button = markup.inline_keyboard[0][0]

        self.assertEqual(button.text, "🗑 Удалить @staff_user")
        self.assertEqual(button.callback_data, "a:admin:remove:123456789")

    async def test_owner_admin_panel_includes_owner_controls(self):
        markup = admin_menu(is_owner=True)
        callbacks = {
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
        }

        self.assertIn("a:orders:0", callbacks)
        self.assertIn("a:new", callbacks)
        self.assertIn("a:admins", callbacks)
        self.assertIn("a:broadcast", callbacks)
        self.assertIn("a:settings", callbacks)

    async def test_main_menu_has_button_to_reopen_start_screen(self):
        markup = main_menu(self.settings)
        button_texts = {
            button.text
            for row in markup.keyboard
            for button in row
        }

        self.assertIn(START_TEXT, button_texts)

    async def test_order_cannot_complete_without_required_proof(self):
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="SELL",
                client_id=201,
                game_server="Server 2",
                amount=Decimal("1000000"),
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
                amount=Decimal("1000000"),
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
                amount=Decimal("1000000"),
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
                amount=Decimal("1000000"),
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
            self.assertEqual(result["turnover"], Decimal("273.45"))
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

    def test_order_prices_interpolate_ruble_and_star_tiers(self):
        self.assertEqual(
            calculate_order_prices("BUY", Decimal("2000000")),
            (Decimal("183"), Decimal("150")),
        )
        self.assertEqual(
            calculate_order_prices("BUY", Decimal("30000000")),
            (Decimal("2457"), Decimal("1857")),
        )
        self.assertEqual(
            calculate_order_prices("SELL", Decimal("10000000")),
            (Decimal("2200"), Decimal("1500")),
        )
        with self.assertRaisesRegex(ValueError, "1.000.000"):
            calculate_order_prices("BUY", Decimal("999999"))
        self.assertEqual(format_price(Decimal("30000")), "30.000")

    async def test_buy_order_displays_the_star_price(self):
        ruble_price, star_price = calculate_order_prices("BUY", Decimal("2000000"))
        async with self.factory() as session:
            order = await create_order(
                session,
                kind="BUY",
                client_id=221,
                game_server="5",
                amount=Decimal("2000000"),
                price=ruble_price,
                telegram_username="buyer",
                comment="",
                created_by=100,
                star_price=star_price,
            )
        details = order_text(order)
        self.assertIn("Количество:</b> 2.000.000", details)
        self.assertIn("Стоимость:</b> 183 ₽ · 150 ⭐️", details)

    async def test_create_order_rejects_amounts_below_minimum(self):
        async with self.factory() as session:
            with self.assertRaisesRegex(ValueError, "1.000.000"):
                await create_order(
                    session,
                    kind="BUY",
                    client_id=222,
                    game_server="5",
                    amount=MINIMUM_ORDER_AMOUNT - Decimal("1"),
                    price=Decimal("1"),
                    telegram_username="buyer",
                    comment="",
                    created_by=100,
                )

    def test_order_contact_keyboard_links_to_manager(self):
        markup = order_contact_keyboard(self.settings)
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "✉️ Оформить заказ")
        self.assertEqual(button.url, "https://t.me/anklesy")

    async def test_broadcast_supports_a_photo_attachment(self):
        session = self.factory()
        async with session as current:
            current.add(User(telegram_id=230, username="one", full_name="One"))
            await current.commit()
            bot = AsyncMock()
            sent, failed = await broadcast_to_users(
                bot,
                current,
                "Новость",
                photo_file_id="telegram-photo-id",
            )
        self.assertEqual((sent, failed), (1, 0))
        bot.send_photo.assert_awaited_once_with(
            230,
            "telegram-photo-id",
            caption="Новость",
            parse_mode=None,
        )

    async def test_broadcast_can_target_one_user_without_sending_to_others(self):
        async with self.factory() as session:
            session.add_all(
                [
                    User(telegram_id=231, username="first_user", full_name="First"),
                    User(telegram_id=232, username="second_user", full_name="Second"),
                ]
            )
            await session.commit()
            bot = AsyncMock()
            sent, failed = await broadcast_to_users(
                bot,
                session,
                "Только одному",
                recipient_ids=[231, 231],
            )

        self.assertEqual((sent, failed), (1, 0))
        bot.send_message.assert_awaited_once_with(231, "Только одному", parse_mode=None)

    def test_broadcast_target_and_confirmation_keyboards_are_explicit(self):
        target_markup = broadcast_target_keyboard()
        target_callbacks = {
            button.callback_data
            for row in target_markup.inline_keyboard
            for button in row
        }
        confirmation = confirm_broadcast("@first_user").inline_keyboard[0][0]

        self.assertIn("a:broadcast:target:all", target_callbacks)
        self.assertIn("a:broadcast:target:user", target_callbacks)
        self.assertIn("a:broadcast:cancel", target_callbacks)
        self.assertEqual(confirmation.callback_data, "a:broadcast:send")
        self.assertIn("@first_user", confirmation.text)

    async def test_admin_order_notification_parses_html_formatting(self):
        async with self.factory() as session:
            bot = AsyncMock()
            await notify_admins(bot, session, self.settings, "<b>Заявка</b>")
        bot.send_message.assert_awaited_once_with(
            100,
            "<b>Заявка</b>",
            parse_mode=ParseMode.HTML,
        )

    async def test_initialize_database_migrates_existing_orders_table(self):
        with tempfile.TemporaryDirectory() as directory:
            database_url = str(
                URL.create(
                    drivername="sqlite+aiosqlite",
                    database=str(Path(directory) / "legacy.sqlite"),
                )
            )
            engine = create_async_engine(database_url)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "CREATE TABLE orders ("
                        "id INTEGER PRIMARY KEY, public_id VARCHAR(32), kind VARCHAR(8), "
                        "client_id BIGINT, game_server VARCHAR(80), amount NUMERIC(20,2), "
                        "price NUMERIC(20,2), telegram_username VARCHAR(64), comment TEXT, "
                        "status VARCHAR(32), created_by BIGINT, created_at DATETIME, "
                        "updated_at DATETIME, completed_by BIGINT, completed_at DATETIME, "
                        "proof_file_id VARCHAR(256))"
                    )
                )
            legacy_settings = Settings(
                bot_token="test-token",
                owner_id=100,
                channel_url="",
                admin_ids=frozenset(),
                admin_username="",
                database_url=database_url,
                require_proof_default=True,
                log_level="INFO",
            )
            await initialize_database(factory, legacy_settings)
            async with engine.connect() as connection:
                columns = await connection.exec_driver_sql("PRAGMA table_info(orders)")
                column_names = {row[1] for row in columns}
            await engine.dispose()
        self.assertIn("star_price", column_names)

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
                comment="<b>/B</b>",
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
        self.assertIn("Сервер:</b> 5", details)
        self.assertIn("Количество:</b> 2.500.000", details)
        self.assertIn("Стоимость:</b> Не рассчитана", details)
        self.assertIn("Telegram:</b> @buyer_user", details)
        self.assertNotIn("Telegram ID", details)
        self.assertIn("Комментарий:</b> &lt;b&gt;/B&lt;/b&gt;", details)


if __name__ == "__main__":
    unittest.main()
