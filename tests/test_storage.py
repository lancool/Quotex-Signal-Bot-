import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from qxbot import Candle, PairOption, Signal, Store, TelegramBot


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.temp.name}/state.sqlite3", "UTC")
        self.now = datetime.now(timezone.utc)
        self.candle = Candle(int(self.now.timestamp()), 1, 1.1, 0.9, 1.05)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def signal(self, gale: bool = False) -> str:
        signal = Signal("EUR/USD", "BUY", 4, 30, 1.2, 85, self.candle, self.now, gale)
        return self.store.register_signal(signal)

    def test_base_loss_allows_only_one_gale_then_blocks_pair(self) -> None:
        first = self.signal()
        self.store.report_result(first, "loss", self.now)
        self.assertEqual(self.store.gale_pair(), "EUR/USD")

        gale = self.signal(gale=True)
        with self.assertRaises(ValueError):
            self.store.report_result(gale, "win_gale", self.now)
        self.store.report_result(gale, "loss", self.now)
        self.assertIsNone(self.store.gale_pair())
        self.assertTrue(self.store.pair_blocked("EUR/USD", self.now))

    def test_three_wins_stop_signals_for_the_day(self) -> None:
        for _ in range(3):
            signal_id = self.signal()
            self.store.report_result(signal_id, "direct_win", self.now)
        allowed, reason = self.store.can_signal(self.now)
        self.assertFalse(allowed)
        self.assertEqual(reason, "Daily win target reached")

    def test_manual_pause_persists_until_resumed(self) -> None:
        self.assertTrue(self.store.signals_enabled())
        self.store.set_signals_enabled(False)
        self.assertFalse(self.store.signals_enabled())
        self.store.set_signals_enabled(True)
        self.assertTrue(self.store.signals_enabled())

    def test_payout_values_expire_after_fifteen_minutes(self) -> None:
        self.store.set_payout("EUR/USD OTC", 85, self.now)
        self.assertEqual(self.store.payout("EUR/USD OTC", self.now), 85)
        later = self.now + timedelta(minutes=16)
        self.assertIsNone(self.store.payout("EUR/USD OTC", later))

    def test_pair_command_names_resolve_to_allowed_otc_instruments(self) -> None:
        bot = TelegramBot.__new__(TelegramBot)
        bot.available_pairs = [
            PairOption("EURUSD_otc", "EUR/USD OTC", True),
            PairOption("USDJPY_otc", "USD/JPY OTC", True),
        ]
        self.assertEqual(bot._find_pair_option("EURUSD_otc").label, "EUR/USD OTC")
        self.assertEqual(bot._find_pair_option("USD/JPY OTC").symbol, "USDJPY_otc")
        self.assertIsNone(bot._find_pair_option("BTCUSD_otc"))

    def test_selected_pairs_are_persisted_with_provider_symbols(self) -> None:
        selected = [
            {"label": "EUR/USD OTC", "symbol": "EURUSD_otc"},
            {"label": "GBP/JPY OTC", "symbol": "GBPJPY_otc"},
        ]
        self.store.set_selected_pairs(selected)
        self.assertEqual(self.store.selected_pairs(), selected)
        with self.assertRaises(ValueError):
            self.store.set_selected_pairs(selected * 3)

    def test_select_command_persists_pairs_chosen_from_catalogue(self) -> None:
        bot = TelegramBot.__new__(TelegramBot)
        bot.store = self.store
        bot.available_pairs = []
        bot.pair_loader = AsyncMock(
            return_value=[
                PairOption("EURUSD_otc", "EUR/USD OTC", True),
                PairOption("GBPJPY_otc", "GBP/JPY OTC", True),
            ]
        )
        bot.pair_catalog_needs_refresh = lambda: False
        bot._authorized = lambda update: True
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message)
        context = SimpleNamespace(args=["1", "2"])

        asyncio.run(bot.select(update, context))

        self.assertEqual(
            self.store.selected_pairs(),
            [
                {"label": "EUR/USD OTC", "symbol": "EURUSD_otc"},
                {"label": "GBP/JPY OTC", "symbol": "GBPJPY_otc"},
            ],
        )
        message.reply_text.assert_awaited_once()

    def test_unauthorized_start_reports_callers_chat_id_for_configuration(self) -> None:
        bot = TelegramBot.__new__(TelegramBot)
        bot._authorized = lambda update: False
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=123456789),
        )

        asyncio.run(bot.start(update, SimpleNamespace()))

        message.reply_text.assert_awaited_once()
        self.assertIn("123456789", message.reply_text.await_args.args[0])
        self.assertIn("TELEGRAM_CHAT_ID", message.reply_text.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
