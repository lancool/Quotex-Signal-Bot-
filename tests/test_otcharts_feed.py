import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from qxsignal.models import Candle
from qxsignal.otcharts_feed import FeedError, OTChartsFeed, SYMBOLS, VENUE
from qxsignal.strategy import PAIRS


class OTChartsFeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = OTChartsFeed("test-key")
        self.pair = PAIRS[0]
        self.symbol = SYMBOLS[self.pair]

    def test_uses_correct_quotex_otc_symbols_and_five_minute_book(self) -> None:
        self.assertEqual(self.symbol, "EURUSD_otc")
        self.assertEqual(SYMBOLS[PAIRS[1]], "GBPUSD_otc")
        self.assertEqual(len(SYMBOLS), 5)
        self.assertEqual(VENUE, "quotex")

    def test_discovers_only_whitelisted_otc_symbols_from_the_free_book(self) -> None:
        rows = [
            SimpleNamespace(symbol=SYMBOLS[pair], is_otc=True, open=True)
            for pair in PAIRS
            if pair != PAIRS[3]
        ]
        with patch.object(self.feed.client, "symbols", return_value=rows):
            supported = asyncio.run(self.feed.load_supported_pairs())
        self.assertEqual(supported, set(PAIRS) - {PAIRS[3]})

    def test_requests_recent_five_minute_candles_from_otcharts(self) -> None:
        now = int(time.time())
        rows = [
            SimpleNamespace(
                time=now - (120 - i) * 300,
                open=1,
                high=1.1,
                low=0.9,
                close=1.05,
            )
            for i in range(120)
        ]
        with patch.object(self.feed.client, "candles", return_value=rows) as request:
            candles = asyncio.run(self.feed.candles(self.pair))
        request.assert_called_once_with(
            "quotex", "EURUSD_otc", tf=300, limit=120
        )
        self.assertGreaterEqual(len(candles), 70)
        self.assertTrue(all(candle.timestamp + 300 <= now for candle in candles))

    def test_rejects_stale_or_too_short_history(self) -> None:
        old_row = SimpleNamespace(
            time=int(time.time()) - 10000,
            open=1,
            high=1.1,
            low=0.9,
            close=1.05,
        )
        with patch.object(self.feed.client, "candles", return_value=[old_row] * 100):
            with self.assertRaises(FeedError):
                asyncio.run(self.feed.candles(self.pair))


if __name__ == "__main__":
    unittest.main()
