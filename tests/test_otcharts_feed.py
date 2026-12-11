import time
import unittest
from types import SimpleNamespace

from qxsignal.otcharts_feed import OTChartsFeed, SYMBOLS
from qxsignal.models import Candle
from qxsignal.strategy import PAIRS


class OTChartsFeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = OTChartsFeed("test-key")
        self.pair = PAIRS[0]
        self.symbol = SYMBOLS[self.pair]

    def test_uses_quotex_otc_symbols(self) -> None:
        self.assertEqual(self.symbol, "EURUSD_otc")
        self.assertEqual(SYMBOLS[PAIRS[1]], "GBPUSD_otc")
        self.assertEqual(len(SYMBOLS), 5)

    def test_seeded_current_candle_comes_from_provider_history(self) -> None:
        now = int(time.time())
        current_start = now // 300 * 300
        rows = [
            SimpleNamespace(time=current_start - 300, open=1, high=2, low=0, close=1),
            SimpleNamespace(time=current_start, open=1, high=3, low=0.5, close=2),
        ]
        self.feed._replace_history(self.pair, rows, now)
        self.assertEqual(len(self.feed.history[self.pair]), 1)
        self.assertIn(self.pair, self.feed.current_seeded)
        self.assertEqual(self.feed.current[self.pair].timestamp, current_start)

    def test_stream_ticks_build_and_close_five_minute_bars(self) -> None:
        first_bucket = int(time.time()) // 300 * 300
        self.feed.current[self.pair] = Candle(
            first_bucket, 1.0, 1.05, 0.95, 1.0
        )
        self.feed.current_seeded.add(self.pair)
        self.feed._ingest({"symbol": self.symbol, "time": first_bucket + 2, "price": 1.1})
        self.feed._ingest({"symbol": self.symbol, "time": first_bucket + 60, "price": 1.2})
        self.feed._ingest(
            {"symbol": self.symbol, "time": first_bucket + 300, "price": 1.15}
        )

        candles = list(self.feed.history[self.pair])
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0].timestamp, first_bucket)
        self.assertEqual(
            (candles[0].open, candles[0].high, candles[0].low, candles[0].close),
            (1.0, 1.2, 0.95, 1.2),
        )
        self.assertEqual(self.feed.current[self.pair].timestamp, first_bucket + 300)

    def test_partial_candle_from_stream_is_not_counted_as_closed(self) -> None:
        first_bucket = int(time.time()) // 300 * 300
        self.feed.history[self.pair].append(Candle(first_bucket - 300, 1, 1, 1, 1))
        self.feed._ingest({"symbol": self.symbol, "time": first_bucket + 2, "price": 1.1})
        gap_pair = self.feed._ingest(
            {"symbol": self.symbol, "time": first_bucket + 300, "price": 1.2}
        )
        self.assertEqual(gap_pair, self.pair)
        self.assertEqual(list(self.feed.history[self.pair]), [])

    def test_gap_discards_partial_bars_instead_of_faking_a_closed_candle(self) -> None:
        first_bucket = int(time.time()) // 300 * 300
        self.feed.history[self.pair].append(
            Candle(first_bucket - 300, 1, 1, 1, 1)
        )
        self.feed._ingest({"symbol": self.symbol, "time": first_bucket + 2, "price": 1.1})
        gap_pair = self.feed._ingest(
            {"symbol": self.symbol, "time": first_bucket + 600, "price": 1.2}
        )
        self.assertEqual(gap_pair, self.pair)
        self.assertEqual(list(self.feed.history[self.pair]), [])

    def test_ignores_unconfigured_and_non_price_stream_events(self) -> None:
        self.feed._ingest({"type": "connected", "symbols": [self.symbol]})
        self.feed._ingest({"symbol": "BTCUSD_otc", "time": int(time.time()), "price": 10})
        self.assertEqual(self.feed.current, {})


if __name__ == "__main__":
    unittest.main()
