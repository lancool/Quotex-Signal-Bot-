from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from otcharts import Client

from .models import Candle

VENUE = "quotex"
TIMEFRAME = 300
SYMBOL_PATTERN = re.compile(r"^([A-Z]{3})([A-Z]{3})_otc$")
CURRENCY_CODES = {
    "AED", "ARS", "AUD", "BDT", "BGN", "BHD", "BND", "BOB", "BRL", "BWP",
    "BYN", "CAD", "CHF", "CLP", "CNY", "COP", "CRC", "CZK", "DKK", "DOP",
    "DZD", "EGP", "EUR", "FJD", "GBP", "GEL", "GHS", "HKD", "HRK", "HUF",
    "IDR", "ILS", "INR", "IQD", "IRR", "ISK", "JOD", "JPY", "KES", "KGS",
    "KHR", "KRW", "KWD", "KZT", "LAK", "LBP", "LKR", "MAD", "MDL", "MGA",
    "MKD", "MMK", "MNT", "MOP", "MUR", "MVR", "MXN", "MYR", "NAD", "NGN",
    "NOK", "NPR", "NZD", "OMR", "PEN", "PHP", "PKR", "PLN", "QAR", "RON",
    "RSD", "RUB", "SAR", "SEK", "SGD", "THB", "TND", "TRY", "TWD", "TZS",
    "UAH", "UGX", "USD", "UYU", "UZS", "VND", "XAF", "XOF", "ZAR", "ZMW",
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PairOption:
    symbol: str
    label: str
    is_open: bool


class FeedError(RuntimeError):
    """The provider could not return usable recent candle data."""


class OTChartsFeed:
    """On-demand read-only candles from the OTCharts Quotex book."""

    def __init__(self, api_key: str) -> None:
        self.client = Client(api_key=api_key)
        self._pair_options: list[PairOption] = []
        self._pair_options_updated = 0.0

    @property
    def pair_options_need_refresh(self) -> bool:
        return (
            self._pair_options_updated == 0
            or time.monotonic() - self._pair_options_updated >= 900
        )

    async def available_pairs(self, refresh: bool = False) -> list[PairOption]:
        if (
            self._pair_options_updated
            and not refresh
            and time.monotonic() - self._pair_options_updated < 900
        ):
            return list(self._pair_options)
        try:
            rows = await asyncio.to_thread(self.client.symbols, VENUE)
        except Exception as error:
            raise FeedError(
                f"Could not load OTCharts Quotex symbols ({type(error).__name__})"
            ) from error
        options = []
        seen = set()
        for item in rows:
            symbol = str(item.symbol)
            match = SYMBOL_PATTERN.fullmatch(symbol)
            base, quote = match.groups() if match else ("", "")
            is_currency_pair = base in CURRENCY_CODES and quote in CURRENCY_CODES
            is_supported_crypto_pair = symbol == "BTCUSD_otc"
            if (
                not match
                or not (is_currency_pair or is_supported_crypto_pair)
                or (is_currency_pair and base == quote)
                or item.is_otc is not True
                or symbol in seen
            ):
                continue
            options.append(
                PairOption(
                    symbol=symbol,
                    label=f"{base}/{quote} OTC",
                    is_open=item.open is True,
                )
            )
            seen.add(symbol)
        self._pair_options = sorted(options, key=lambda option: option.symbol)
        self._pair_options_updated = time.monotonic()
        return list(self._pair_options)

    async def usage(self) -> Any:
        try:
            return await asyncio.to_thread(self.client.usage)
        except Exception as error:
            raise FeedError(f"Could not check OTCharts quota ({type(error).__name__})") from error

    async def candles(self, symbol: str) -> list[Candle]:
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
