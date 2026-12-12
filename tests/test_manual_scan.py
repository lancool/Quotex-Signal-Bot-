import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from qxsignal.config import Config
from qxsignal.__main__ import SCAN_COOLDOWN_SECONDS, scan
from qxsignal.models import Candle
from qxsignal.storage import Store
from qxsignal.strategy import PAIRS


class ManualScanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.temp.name}/state.sqlite3", "UTC")
        self.now = datetime.now(timezone.utc)
        self.config = Config("telegram-token", "123", "otcharts-key", timezone="UTC")
        self.bot = SimpleNamespace(send_signal=AsyncMock())
        self.news = SimpleNamespace(blocked=AsyncMock(return_value=False))
        self.feed = SimpleNamespace(
            supported_pairs=None,
            usage=AsyncMock(return_value=SimpleNamespace(remaining=200)),
            load_supported_pairs=AsyncMock(return_value={PAIRS[0]}),
            candles=AsyncMock(return_value=[]),
        )

    async def asyncTearDown(self) -> None:
        self.temp.cleanup()

    async def test_scan_without_payouts_makes_no_api_requests(self) -> None:
        result = await scan(
            self.feed, self.bot, self.store, self.news, self.config
        )
        self.assertIn("no current payouts", result)
        self.feed.usage.assert_not_awaited()
        self.feed.load_supported_pairs.assert_not_awaited()
        self.feed.candles.assert_not_awaited()

    async def test_stopped_bot_does_not_make_provider_requests(self) -> None:
        self.store.set_signals_enabled(False)
        result = await scan(
            self.feed, self.bot, self.store, self.news, self.config
        )
        self.assertIn("paused", result)
        self.feed.usage.assert_not_awaited()
        self.feed.load_supported_pairs.assert_not_awaited()
        self.feed.candles.assert_not_awaited()

    async def test_manual_scans_are_limited_to_one_per_candle_interval(self) -> None:
        self.store.record_scan_attempt(self.now)
        result = await scan(
            self.feed, self.bot, self.store, self.news, self.config
        )
        self.assertGreaterEqual(SCAN_COOLDOWN_SECONDS, 300)
        self.assertIn("cooldown", result)
        self.feed.usage.assert_not_awaited()

    async def test_scan_fetches_only_the_currently_eligible_pair(self) -> None:
        self.store.set_payout(PAIRS[0], 85, self.now)
        self.store.set_payout(PAIRS[1], 79, self.now)
        current_start = int(self.now.timestamp()) // 300 * 300
        self.feed.candles.return_value = [
            Candle(current_start - (120 - index) * 300, 1, 1, 1, 1)
            for index in range(120)
        ]
        result = await scan(
            self.feed, self.bot, self.store, self.news, self.config
        )
        self.assertIn("no 4/4 setup", result)
        self.assertEqual(self.feed.candles.await_count, 1)
        self.feed.candles.assert_awaited_once_with(PAIRS[0])


if __name__ == "__main__":
    unittest.main()
