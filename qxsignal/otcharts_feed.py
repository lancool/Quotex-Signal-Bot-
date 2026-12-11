from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

import httpx
from otcharts import Client

from .models import Candle
from .strategy import PAIRS

VENUE = "quotex"
TIMEFRAME = 300
SYMBOLS = {pair: pair.replace("/", "").replace(" OTC", "") + "_otc" for pair in PAIRS}
PAIR_BY_SYMBOL = {symbol: pair for pair, symbol in SYMBOLS.items()}
BASE_URL = "https://otcharts.com"
logger = logging.getLogger(__name__)


class FeedConfigurationError(RuntimeError):
    """The provider key, plan, or instrument selection needs user action."""


class OTChartsFeed:
    """OTCharts Quotex OTC candles, plus server-sent live price updates."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.client = Client(api_key=api_key)
        self.instruments: dict[str, Any] = {}
        self.history: dict[str, deque[Candle]] = {
            pair: deque(maxlen=500) for pair in PAIRS
        }
        self.current: dict[str, Candle] = {}
        self.current_seeded: set[str] = set()
        self.last_tick_at: dict[str, int] = {}
        self.stream_symbols: list[str] = []
        self.instruments_updated_at = 0.0
        self.stream_task: asyncio.Task[None] | None = None
        self.fatal_error: FeedConfigurationError | None = None
        self.stopping = False

    async def connect(self) -> None:
        await self._load_instruments()
        usage = await asyncio.to_thread(self.client.usage)
        limit = usage.instruments_per_stream_by_book.get(VENUE)
        if limit is not None and limit < len(self.stream_symbols):
            raise FeedConfigurationError(
                f"OTCharts plan allows {limit} Quotex pair(s) per stream; "
                f"the bot is configured for {len(self.stream_symbols)}"
            )
        if usage.streams_limit <= usage.streams_open:
            raise FeedConfigurationError(
                "OTCharts plan has no available live stream; upgrade/enable streaming "
                "on the Quotex book"
            )
        await self._load_history()
        self.stopping = False
        self.stream_task = asyncio.create_task(self._stream_loop())
        await asyncio.sleep(0.25)
        self.ensure_connected()

    async def close(self) -> None:
        self.stopping = True
        if self.stream_task and not self.stream_task.done():
            self.stream_task.cancel()
            try:
                await self.stream_task
            except asyncio.CancelledError:
                pass

    async def _load_instruments(self) -> None:
        try:
            rows = await asyncio.to_thread(self.client.symbols, VENUE)
        except Exception as error:
            raise FeedConfigurationError(
                f"Could not load OTCharts Quotex instruments: {type(error).__name__}"
            ) from error
        by_symbol = {item.symbol: item for item in rows}
        missing = [symbol for symbol in SYMBOLS.values() if symbol not in by_symbol]
        if missing:
            raise FeedConfigurationError(
                "OTCharts plan/book does not provide required Quotex OTC pairs: "
                + ", ".join(missing)
            )
        non_otc = [
            symbol
            for symbol in SYMBOLS.values()
            if by_symbol[symbol].is_otc is not True
        ]
        if non_otc:
            raise FeedConfigurationError(
                "Provider did not confirm these symbols are OTC: " + ", ".join(non_otc)
            )

        self.instruments = {
            PAIR_BY_SYMBOL[item.symbol]: item
            for item in rows
            if item.symbol in PAIR_BY_SYMBOL
        }
        self.stream_symbols = [
            SYMBOLS[pair]
            for pair in PAIRS
            if self.instruments[pair].open is True
        ]
        if not self.stream_symbols:
            raise FeedConfigurationError("No configured Quotex OTC pairs are open to stream")
        self.instruments_updated_at = time.monotonic()

    async def _load_history(self) -> None:
        now = int(time.time())
        for pair in PAIRS:
            instrument = self.instruments[pair]
            if instrument.open is not True:
                continue
            try:
                rows = await asyncio.to_thread(
                    self.client.candles,
                    VENUE,
                    SYMBOLS[pair],
                    tf=TIMEFRAME,
                    limit=500,
                )
            except Exception as error:
                raise FeedConfigurationError(
                    f"Could not load initial Quotex candles for {pair}: {type(error).__name__}"
                ) from error
            self._replace_history(pair, rows, now)
            closed = self.history[pair]
            if closed and now - (closed[-1].timestamp + TIMEFRAME) > 600:
                logger.warning("Initial Quotex candle history for %s is stale", pair)

    async def refresh_instruments(self) -> None:
        previous_stream_symbols = self.stream_symbols
        await self._load_instruments()
        if self.stream_symbols != previous_stream_symbols:
            await self._load_history()
            if self.stream_task and not self.stream_task.done():
                self.stream_task.cancel()
                try:
                    await self.stream_task
                except asyncio.CancelledError:
                    pass
            self.fatal_error = None
            self.stream_task = asyncio.create_task(self._stream_loop())

    def payout_and_open(self, pair: str) -> tuple[float | None, bool]:
        item = self.instruments.get(pair)
        if item is None or item.is_otc is not True or item.open is not True:
            return None, False
        payout = item.payout
        return (float(payout), True) if payout is not None else (None, True)

    async def candles(self, pair: str) -> list[Candle]:
        if not self.pair_is_fresh(pair):
            raise RuntimeError(f"No fresh OTCharts live prices for {pair}")
        return list(self.history[pair])

    def pair_is_fresh(self, pair: str) -> bool:
        last_tick = self.last_tick_at.get(pair)
        age = int(time.time()) - last_tick if last_tick is not None else None
        return age is not None and -30 <= age <= 60

    def ensure_connected(self) -> None:
        if self.fatal_error:
            raise self.fatal_error
        if self.stream_task is None or self.stream_task.done():
            error = (
                self.stream_task.exception()
                if self.stream_task and not self.stream_task.cancelled()
                else None
            )
            raise RuntimeError(f"OTCharts live stream is not running: {error or 'stopped'}")

    async def _stream_loop(self) -> None:
        backoff = 2
        symbols = ",".join(self.stream_symbols)
        params = {"venue": VENUE, "symbol": symbols}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
        }
        timeout = httpx.Timeout(connect=15, read=None, write=15, pool=15)
        while not self.stopping:
            try:
                async with httpx.AsyncClient(timeout=timeout) as session:
                    async with session.stream(
                        "GET", f"{BASE_URL}/v1/stream", params=params, headers=headers
                    ) as response:
                        if response.status_code in (401, 402, 403, 404, 422) or (
                            400 <= response.status_code < 500
                            and response.status_code not in (429,)
                        ):
                            raise FeedConfigurationError(
                                f"OTCharts rejected the live stream (HTTP {response.status_code}); "
                                "check the API key, Quotex book access, and live-stream plan"
                            )
                        if response.status_code in (429, 503):
                            wait = response.headers.get("Retry-After", "")
                            try:
                                delay = max(1, min(int(wait), 300))
                            except ValueError:
                                delay = backoff
                            await asyncio.sleep(delay)
                            continue
                        response.raise_for_status()
                        logger.info("Connected to OTCharts Quotex OTC live stream")
                        async for line in response.aiter_lines():
                            if line.startswith("data:"):
                                try:
                                    data = json.loads(line[5:].strip())
                                except ValueError:
                                    continue
                                gap_pair = self._ingest(data)
                                if gap_pair:
                                    await self._reload_pair_history(gap_pair)
                if not self.stopping:
                    raise httpx.TransportError("OTCharts live stream ended")
            except asyncio.CancelledError:
                raise
            except FeedConfigurationError as error:
                self.fatal_error = error
                logger.error("%s", error)
                return
            except (httpx.HTTPError, OSError) as error:
                logger.warning(
                    "OTCharts stream interrupted (%s); retrying in %s seconds",
                    type(error).__name__,
                    backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _reload_pair_history(self, pair: str) -> None:
        try:
            rows = await asyncio.to_thread(
                self.client.candles,
                VENUE,
                SYMBOLS[pair],
                tf=TIMEFRAME,
                limit=500,
            )
        except Exception as error:
            logger.warning(
                "Could not resync candle history for %s (%s)",
                pair,
                type(error).__name__,
            )
            return
        self._replace_history(pair, rows, int(time.time()))

    def _replace_history(self, pair: str, rows: list[Any], now: int) -> None:
        closed = [
            Candle(row.time, row.open, row.high, row.low, row.close)
            for row in rows
            if row.time + TIMEFRAME <= now
        ]
        self.history[pair].clear()
        self.history[pair].extend(closed[-500:])
        current_rows = [
            row for row in rows
            if row.time // TIMEFRAME * TIMEFRAME == now // TIMEFRAME * TIMEFRAME
            and row.time + TIMEFRAME > now
        ]
        if current_rows:
            row = current_rows[-1]
            self.current[pair] = Candle(row.time, row.open, row.high, row.low, row.close)
            self.current_seeded.add(pair)
        else:
            self.current.pop(pair, None)
            self.current_seeded.discard(pair)

    def _ingest(self, data: Any) -> str | None:
        if not isinstance(data, dict):
            return None
        symbol = str(data.get("symbol", ""))
        pair = PAIR_BY_SYMBOL.get(symbol)
        if pair is None:
            return None
        price = data.get("price", data.get("close"))
        timestamp = data.get("time")
        try:
            price = float(price)
            timestamp = int(timestamp)
        except (TypeError, ValueError):
            return None
        if timestamp > 10**12:
            timestamp //= 1000
        if price <= 0 or timestamp <= 0:
            return None
        bucket = timestamp // TIMEFRAME * TIMEFRAME
        current = self.current.get(pair)
        if current is None:
            self.current[pair] = Candle(bucket, price, price, price, price)
            self.last_tick_at[pair] = timestamp
            return None
        if bucket < current.timestamp:
            return None
        if bucket > current.timestamp:
            if bucket == current.timestamp + TIMEFRAME and pair in self.current_seeded:
                self._append_closed(pair, current)
            else:
                self.history[pair].clear()
                self.current[pair] = Candle(bucket, price, price, price, price)
                self.current_seeded.discard(pair)
                self.last_tick_at[pair] = timestamp
                return pair
            self.current[pair] = Candle(bucket, price, price, price, price)
            self.current_seeded.discard(pair)
            self.last_tick_at[pair] = timestamp
            return None
        self.current[pair] = Candle(
            current.timestamp,
            current.open,
            max(current.high, price),
            min(current.low, price),
            price,
        )
        self.last_tick_at[pair] = timestamp
        return None

    def _append_closed(self, pair: str, candle: Candle) -> None:
        bars = self.history[pair]
        if not bars or bars[-1].timestamp < candle.timestamp:
            bars.append(candle)
