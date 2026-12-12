from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from otcharts import Client

from .models import Candle
from .strategy import PAIRS

VENUE = "quotex"
TIMEFRAME = 300
SYMBOLS = {pair: pair.replace("/", "").replace(" OTC", "") + "_otc" for pair in PAIRS}
logger = logging.getLogger(__name__)


class FeedError(RuntimeError):
    """The provider could not return usable recent candle data."""


class OTChartsFeed:
    """On-demand read-only candles from the OTCharts Quotex book."""

    def __init__(self, api_key: str) -> None:
        self.client = Client(api_key=api_key)
        self.supported_pairs: set[str] | None = None

    async def load_supported_pairs(self) -> set[str]:
        try:
            rows = await asyncio.to_thread(self.client.symbols, VENUE)
        except Exception as error:
            raise FeedError(
                f"Could not load OTCharts Quotex symbols ({type(error).__name__})"
            ) from error
        self.supported_pairs = {
            pair
            for pair in PAIRS
            if any(
                item.symbol == SYMBOLS[pair]
                and item.is_otc is True
                and item.open is True
                for item in rows
            )
        }
        if not self.supported_pairs:
            raise FeedError("OTCharts account has no whitelisted Quotex OTC symbols")
        return self.supported_pairs

    async def usage(self) -> Any:
        try:
            return await asyncio.to_thread(self.client.usage)
        except Exception as error:
            raise FeedError(f"Could not check OTCharts quota ({type(error).__name__})") from error

    async def candles(self, pair: str) -> list[Candle]:
        symbol = SYMBOLS[pair]
        try:
            rows = await asyncio.to_thread(
                self.client.candles,
                VENUE,
                symbol,
                tf=TIMEFRAME,
                limit=120,
            )
        except Exception as error:
            raise FeedError(
                f"Could not fetch {symbol} candles ({type(error).__name__})"
            ) from error

        now = int(time.time())
        candles = [
            Candle(row.time, row.open, row.high, row.low, row.close)
            for row in rows
            if row.time + TIMEFRAME <= now
        ]
        if len(candles) < 70:
            raise FeedError(f"Only {len(candles)} closed 5-minute candles available for {symbol}")
        if now - (candles[-1].timestamp + TIMEFRAME) > 600:
            raise FeedError(f"Latest 5-minute candle for {symbol} is stale")
        return candles
