import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from qxbot import (
    Candle,
    FeedError,
    OTChartsFeed,
    PairOption,
    SYMBOL_PATTERN,
    VENUE,
)
from otcharts import PlanError


class OTChartsFeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = OTChartsFeed("test-key")
        self.pair = "EUR/USD OTC"
        self.symbol = "EURUSD_otc"

    def test_symbol_format_accepts_quotex_otc_currency_pairs(self) -> None:
        self.assertIsNotNone(SYMBOL_PATTERN.fullmatch("EURUSD_otc"))
        self.assertIsNotNone(SYMBOL_PATTERN.fullmatch("BTCUSD_otc"))
        self.assertIsNone(SYMBOL_PATTERN.fullmatch("EURUSD"))
        self.assertEqual(VENUE, "quotex")

    def test_discovers_forex_and_btc_usd_but_excludes_other_crypto(self) -> None:
        rows = [
            SimpleNamespace(symbol="EURUSD_otc", is_otc=True, open=True),
            SimpleNamespace(symbol="GBPJPY_otc", is_otc=True, open=True),
            SimpleNamespace(symbol="BTCUSD_otc", is_otc=True, open=True),
            SimpleNamespace(symbol="ETHUSD_otc", is_otc=True, open=True),
            SimpleNamespace(symbol="BTCJPY_otc", is_otc=True, open=True),
        ]
        with patch.object(self.feed.client, "symbols", return_value=rows):
            supported = asyncio.run(self.feed.available_pairs())
        self.assertEqual(
            supported,
            [
                PairOption("BTCUSD_otc", "BTC/USD OTC", True),
                PairOption("EURUSD_otc", "EUR/USD OTC", True),
                PairOption("GBPJPY_otc", "GBP/JPY OTC", True),
            ],
        )

    def test_empty_pair_catalogue_is_cached(self) -> None:
        with patch.object(self.feed.client, "symbols", return_value=[]) as request:
            self.assertEqual(asyncio.run(self.feed.available_pairs()), [])
            self.assertFalse(self.feed.pair_options_need_refresh)
            self.assertEqual(asyncio.run(self.feed.available_pairs()), [])
        request.assert_called_once_with(VENUE)

    def test_usage_error_keeps_provider_reason_without_exposing_api_key(self) -> None:
        self.feed.client.api_key = "private-test-key"
        refusal = PlanError("No API plan is active", 402)
        with patch.object(self.feed.client, "usage", side_effect=refusal):
            with self.assertRaises(FeedError) as raised:
                asyncio.run(self.feed.usage())
        self.assertIn("HTTP 402", str(raised.exception))
        self.assertIn("No API plan is active", str(raised.exception))
        self.assertNotIn("private-test-key", str(raised.exception))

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
            candles = asyncio.run(self.feed.candles(self.symbol))
        request.assert_called_once_with(
            "quotex", self.symbol, tf=300, limit=120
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
                asyncio.run(self.feed.candles(self.symbol))


if __name__ == "__main__":
    unittest.main()
