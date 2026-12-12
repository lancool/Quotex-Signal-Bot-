import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from qxsignal.models import Candle, Signal
from qxsignal.storage import Store
from qxsignal.telegram_bot import TelegramBot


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
        self.assertEqual(TelegramBot._normalize_pair("EURUSD_otc"), "EUR/USD OTC")
        self.assertEqual(TelegramBot._normalize_pair("USD/JPY OTC"), "USD/JPY OTC")
        self.assertIsNone(TelegramBot._normalize_pair("BTCUSD_otc"))


if __name__ == "__main__":
    unittest.main()
