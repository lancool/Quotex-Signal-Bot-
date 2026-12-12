from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite, sqrt
from pathlib import Path
from typing import Any
from typing import Awaitable, Callable, Iterator
from zoneinfo import ZoneInfo


def ensure_dependencies() -> None:
    required = {
        "httpx": "httpx",
        "dotenv": "python-dotenv",
        "otcharts": "otcharts",
        "telegram": "python-telegram-bot",
    }
    missing = [
        package
        for module, package in required.items()
        if importlib.util.find_spec(module) is None
    ]
    if not missing:
        return

    requirements = Path(__file__).resolve().with_name("requirements.txt")
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    if requirements.is_file():
        command.extend(["-r", str(requirements)])
    else:
        command.extend(
            ["httpx>=0.27,<1", "otcharts>=0.8,<1", "python-dotenv>=1,<2",
             "python-telegram-bot>=21,<23"]
        )

    print(
        "Installing missing bot dependencies: " + ", ".join(missing),
        flush=True,
    )
    subprocess.run(command, check=True)
    still_missing = [
        module
        for module in required
        if importlib.util.find_spec(module) is None
    ]
    if still_missing:
        raise RuntimeError(
            "Dependency installation completed, but these libraries are still "
            f"unavailable: {', '.join(still_missing)}"
        )


ensure_dependencies()

import httpx
from dotenv import load_dotenv
from otcharts import Client
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.error import Forbidden

# Configuration

load_dotenv()


@dataclass(frozen=True)
class Config:
    telegram_token: str
    telegram_chat_id: str
    otcharts_api_key: str
    news_url: str = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    database: str = "signals.sqlite3"
    base_amount: float = 1.0
    timezone: str = "Africa/Harare"

    @classmethod
    def from_env(cls) -> "Config":
        required = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "OTCHARTS_API_KEY")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
        amount = float(os.getenv("TRADE_AMOUNT", "1"))
        if not isfinite(amount) or amount <= 0:
            raise RuntimeError("TRADE_AMOUNT must be greater than zero")
        return cls(
            telegram_token=os.environ["TELEGRAM_BOT_TOKEN"],
            telegram_chat_id=os.environ["TELEGRAM_CHAT_ID"],
            otcharts_api_key=os.environ["OTCHARTS_API_KEY"],
            news_url=os.getenv("NEWS_CALENDAR_URL", cls.news_url),
            database=os.getenv("DATABASE_PATH", cls.database),
            base_amount=amount,
            timezone=os.getenv("TIMEZONE", cls.timezone),
        )

# Data models

@dataclass(frozen=True)
class Candle:
    timestamp: int
    open: float
    high: float
    low: float
    close: float

    @property
    def range(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class Signal:
    pair: str
    direction: str
    score: int
    adx: float
    atr_ratio: float
    payout: float
    candle: Candle
    created_at: datetime
    gale: bool = False

# Technical indicators

def ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    result = [sum(values[:period]) / period]
    alpha = 2 / (period + 1)
    for value in values[period:]:
        result.append((value * alpha) + (result[-1] * (1 - alpha)))
    return [float("nan")] * (period - 1) + result


def rsi(values: list[float], period: int = 14) -> list[float]:
    if len(values) <= period:
        return []
    gains = [max(values[i] - values[i - 1], 0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0) for i in range(1, len(values))]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    result = [float("nan")] * period
    result.append(100.0 if average_loss == 0 else 100 - 100 / (1 + average_gain / average_loss))
    for index in range(period, len(gains)):
        average_gain = (average_gain * (period - 1) + gains[index]) / period
        average_loss = (average_loss * (period - 1) + losses[index]) / period
        result.append(100.0 if average_loss == 0 else 100 - 100 / (1 + average_gain / average_loss))
    return result


def macd_histogram(values: list[float]) -> list[float]:
    fast, slow = ema(values, 12), ema(values, 26)
    if not fast or not slow:
        return []
    first_valid = next((i for i, value in enumerate(slow) if isfinite(value)), None)
    if first_valid is None:
        return []
    macd = [a - b for a, b in zip(fast[first_valid:], slow[first_valid:])]
    signal = ema(macd, 9)
    if not signal:
        return []
    return [float("nan")] * first_valid + [a - b for a, b in zip(macd, signal)]


def bollinger(candles: list[Candle], period: int = 20) -> list[tuple[float, float]]:
    closes = [c.close for c in candles]
    if len(closes) < period:
        return []
    result = []
    for end in range(period, len(closes) + 1):
        window = closes[end - period : end]
        mean = sum(window) / period
        deviation = sqrt(sum((value - mean) ** 2 for value in window) / period)
        result.append((mean - 2 * deviation, mean + 2 * deviation))
    return [(float("nan"), float("nan"))] * (period - 1) + result


def true_ranges(candles: list[Candle]) -> list[float]:
    ranges = []
    for index, candle in enumerate(candles):
        previous_close = candles[index - 1].close if index else candle.close
        ranges.append(
            max(
                candle.high - candle.low,
                abs(candle.high - previous_close),
                abs(candle.low - previous_close),
            )
        )
    return ranges


def atr_values(candles: list[Candle], period: int = 14) -> list[float]:
    ranges = true_ranges(candles)
    if len(ranges) < period:
        return []
    values = [float("nan")] * (period - 1) + [sum(ranges[:period]) / period]
    for value in ranges[period:]:
        values.append((values[-1] * (period - 1) + value) / period)
    return values


def adx_values(candles: list[Candle], period: int = 14) -> list[float]:
    if len(candles) < period * 2:
        return []
    plus_dm = [0.0]
    minus_dm = [0.0]
    for previous, current in zip(candles, candles[1:]):
        up = current.high - previous.high
        down = previous.low - current.low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    tr = true_ranges(candles)
    dx_values = [float("nan")] * period
    smoothed_tr = sum(tr[:period])
    smoothed_plus = sum(plus_dm[:period])
    smoothed_minus = sum(minus_dm[:period])
    for index in range(period, len(candles)):
        smoothed_tr = smoothed_tr - smoothed_tr / period + tr[index]
        smoothed_plus = smoothed_plus - smoothed_plus / period + plus_dm[index]
        smoothed_minus = smoothed_minus - smoothed_minus / period + minus_dm[index]
        if smoothed_tr == 0:
            dx_values.append(0.0)
            continue
        plus_di = 100 * smoothed_plus / smoothed_tr
        minus_di = 100 * smoothed_minus / smoothed_tr
        denominator = plus_di + minus_di
        dx_values.append(0.0 if denominator == 0 else 100 * abs(plus_di - minus_di) / denominator)
    first_valid = next((i for i, value in enumerate(dx_values) if value == value), None)
    if first_valid is None or len(dx_values) - first_valid < period:
        return []
    first_adx_index = first_valid + period - 1
    initial = sum(dx_values[first_valid : first_adx_index + 1]) / period
    result = [float("nan")] * first_adx_index + [initial]
    for value in dx_values[first_adx_index + 1 :]:
        result.append((result[-1] * (period - 1) + value) / period)
    return result

# Signal strategy

@dataclass(frozen=True)
class Evaluation:
    direction: str | None
    score: int
    adx: float | None = None
    atr_ratio: float | None = None
    reason: str = "NO SIGNAL"


def evaluate(candles: list[Candle]) -> Evaluation:
    if len(candles) < 70:
        return Evaluation(None, 0, reason="Insufficient candle history")
    closes = [c.close for c in candles]
    ema21, ema50 = ema(closes, 21), ema(closes, 50)
    rsi14, macd = rsi(closes), macd_histogram(closes)
    bands, atr14, adx14 = bollinger(candles), atr_values(candles), adx_values(candles)
    last, previous = candles[-1], candles[-2]
    values = (ema21[-1], ema50[-1], ema21[-2], ema50[-2], rsi14[-1], rsi14[-2],
              macd[-1], macd[-2], bands[-1][0], bands[-1][1], atr14[-1], adx14[-1])
    if not all(isfinite(value) for value in values):
        return Evaluation(None, 0, reason="Insufficient indicator history")

    adx = adx14[-1]
    if adx <= 25:
        return Evaluation(None, 0, adx=adx, reason="NO SIGNAL - SIDEWAYS")
    if abs(ema21[-1] - ema50[-1]) <= atr14[-1] * 0.05 or (
        (ema21[-2] - ema50[-2]) * (ema21[-1] - ema50[-1]) <= 0
    ):
        return Evaluation(None, 0, adx=adx, reason="NO SIGNAL - EMA flat/crossing")

    direction = "BUY" if ema21[-1] > ema50[-1] else "SELL"
    if direction == "BUY":
        trend = last.close > ema50[-1] and ema21[-1] > ema50[-1]
        momentum = (
            35 <= rsi14[-1] <= 60 and rsi14[-1] > rsi14[-2]
            and macd[-1] > 0 and macd[-1] > macd[-2]
        )
        volatility = (
            last.low <= bands[-1][0] and last.close > bands[-1][0]
            and atr14[-1] > sum(v for v in atr14[-21:-1] if isfinite(v)) / 20
        )
        engulfing = (
            last.close > last.open and previous.close < previous.open
            and last.open <= previous.close and last.close >= previous.open
        )
    else:
        trend = last.close < ema50[-1] and ema21[-1] < ema50[-1]
        momentum = (
            40 <= rsi14[-1] <= 65 and rsi14[-1] < rsi14[-2]
            and macd[-1] < 0 and macd[-1] < macd[-2]
        )
        volatility = (
            last.high >= bands[-1][1] and last.close < bands[-1][1]
            and atr14[-1] > sum(v for v in atr14[-21:-1] if isfinite(v)) / 20
        )
        engulfing = (
            last.close < last.open and previous.close > previous.open
            and last.open >= previous.close and last.close <= previous.open
        )

    average_range = sum(c.range for c in candles[-20:]) / 20
    dead_market = all(c.range < average_range for c in candles[-3:])
    tiny_candle = last.range <= 0 or abs(last.close - last.open) / last.range <= 0.1
    score = sum((trend, momentum, volatility, engulfing))
    if dead_market or tiny_candle:
        return Evaluation(None, score, adx=adx, reason="NO SIGNAL - dead/tiny candle")
    atr_average = sum(v for v in atr14[-21:-1] if isfinite(v)) / 20
    ratio = atr14[-1] / atr_average if atr_average else 0.0
    if score != 4:
        return Evaluation(None, score, adx=adx, atr_ratio=ratio, reason="NO SIGNAL - score below 4/4")
    return Evaluation(direction, score, adx=adx, atr_ratio=ratio, reason="Trend + Momentum + Bollinger Bounce + Engulfing")

# News calendar

KEY_EVENTS = ("nonfarm", "nfp", "cpi", "fomc", "interest rate", "rate decision")


class NewsCalendar:
    def __init__(self, url: str) -> None:
        self.url = url
        self._events: list[datetime] = []
        self._updated_at: datetime | None = None

    async def blocked(self, now: datetime) -> bool:
        if self._updated_at is None or now - self._updated_at > timedelta(minutes=15):
            await self.refresh()
        return any(abs((event - now).total_seconds()) <= 30 * 60 for event in self._events)

    async def refresh(self) -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(self.url)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("News calendar returned an unexpected response")
        events = []
        for item in payload:
            if not isinstance(item, dict) or item.get("country") != "USD":
                continue
            title = str(item.get("title", "")).lower()
            if not any(term in title for term in KEY_EVENTS):
                continue
            raw_date = item.get("date")
            if not isinstance(raw_date, str):
                continue
            event_time = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if event_time.tzinfo is None:
                event_time = event_time.replace(tzinfo=timezone.utc)
            events.append(event_time.astimezone(timezone.utc))
        self._events = events
        self._updated_at = datetime.now(timezone.utc)

# OTCharts feed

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
            detail = str(error).replace(self.client.api_key, "[redacted]")
            status = getattr(error, "status", None)
            status_text = f"HTTP {status}: " if status else ""
            raise FeedError(
                f"Could not check OTCharts quota ({status_text}{detail or type(error).__name__})"
            ) from error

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

# Persistent storage

class Store:
    def __init__(self, path: str, timezone_name: str) -> None:
        self.path = path
        self.timezone = ZoneInfo(timezone_name)
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    id TEXT PRIMARY KEY,
                    pair TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    candle_time INTEGER NOT NULL,
                    gale INTEGER NOT NULL,
                    outcome TEXT,
                    result_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    id INTEGER PRIMARY KEY,
                    signal_id TEXT NOT NULL UNIQUE,
                    day TEXT NOT NULL,
                    wins INTEGER NOT NULL,
                    losses INTEGER NOT NULL,
                    final_loss INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payouts (
                    pair TEXT PRIMARY KEY,
                    percentage REAL NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def today(self, now: datetime | None = None) -> str:
        return (now or datetime.now(self.timezone)).astimezone(self.timezone).date().isoformat()

    def register_signal(self, signal: Signal) -> str:
        signal_id = uuid.uuid4().hex[:12]
        with self._connect() as db:
            db.execute(
                """INSERT INTO signals
                   (id, pair, direction, created_at, candle_time, gale)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    signal_id,
                    signal.pair,
                    signal.direction,
                    int(signal.created_at.timestamp()),
                    signal.candle.timestamp,
                    int(signal.gale),
                ),
            )
        return signal_id

    def cancel_signal(self, signal_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM signals WHERE id = ? AND outcome IS NULL", (signal_id,))

    def has_pending_signal(self) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM signals WHERE outcome IS NULL LIMIT 1"
            ).fetchone() is not None

    def signals_enabled(self) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'signals_enabled'"
            ).fetchone()
        return row is None or row["value"] == "1"

    def set_signals_enabled(self, enabled: bool) -> None:
        with self._connect() as db:
            self._set(db, "signals_enabled", "1" if enabled else "0")

    def selected_pairs(self) -> list[dict[str, str]]:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'selected_pairs'"
            ).fetchone()
        if row is None:
            return []
        selections = json.loads(row["value"])
        if not isinstance(selections, list):
            raise ValueError("Saved pair selection has invalid format")
        return [
            {"label": str(item["label"]), "symbol": str(item["symbol"])}
            for item in selections
        ]

    def set_selected_pairs(self, selections: list[dict[str, str]]) -> None:
        if len(selections) > 5:
            raise ValueError("You can select up to five pairs")
        symbols = [item["symbol"] for item in selections]
        if len(symbols) != len(set(symbols)):
            raise ValueError("Duplicate pairs are not allowed")
        value = json.dumps(selections, separators=(",", ":"))
        with self._connect() as db:
            self._set(db, "selected_pairs", value)

    def set_payout(self, pair: str, percentage: float, now: datetime) -> None:
        if not 0 <= percentage <= 100:
            raise ValueError("Payout must be between 0 and 100")
        with self._connect() as db:
            db.execute(
                """INSERT INTO payouts (pair, percentage, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(pair) DO UPDATE SET
                   percentage = excluded.percentage, updated_at = excluded.updated_at""",
                (pair, percentage, int(now.timestamp())),
            )

    def payout(self, pair: str, now: datetime, max_age_seconds: int = 900) -> float | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT percentage, updated_at FROM payouts WHERE pair = ?", (pair,)
            ).fetchone()
        age = int(now.timestamp()) - row["updated_at"] if row is not None else None
        if age is None or not 0 <= age <= max_age_seconds:
            return None
        return float(row["percentage"])

    def configured_payouts(self, now: datetime, max_age_seconds: int = 900) -> dict[str, float]:
        with self._connect() as db:
            rows = db.execute("SELECT pair, percentage, updated_at FROM payouts").fetchall()
        now_epoch = int(now.timestamp())
        return {
            row["pair"]: float(row["percentage"])
            for row in rows
            if 0 <= now_epoch - row["updated_at"] <= max_age_seconds
        }

    def last_scan_at(self) -> int | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'last_manual_scan'"
            ).fetchone()
        return int(row["value"]) if row else None

    def record_scan_attempt(self, now: datetime) -> None:
        with self._connect() as db:
            self._set(db, "last_manual_scan", str(int(now.timestamp())))

    def last_signal_at(self, pair: str) -> int | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT MAX(created_at) AS value FROM signals WHERE pair = ?", (pair,)
            ).fetchone()
            return row["value"]

    def signal_count_today(self) -> int:
        local_now = datetime.now(self.timezone)
        midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = midnight.timestamp()
        end = (midnight + timedelta(days=1)).timestamp()
        with self._connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM signals WHERE created_at >= ? AND created_at < ?",
                (int(start), int(end)),
            ).fetchone()[0]

    def _daily_results(self) -> tuple[int, int]:
        today = self.today()
        with self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(wins), 0), COALESCE(SUM(losses), 0) "
                "FROM outcomes WHERE day = ?",
                (today,),
            ).fetchone()
            return int(row[0]), int(row[1])

    def can_signal(self, now: datetime) -> tuple[bool, str]:
        now_epoch = int(now.timestamp())
        with self._connect() as db:
            pause = db.execute(
                "SELECT value FROM state WHERE key = 'pause_until'"
            ).fetchone()
            if pause and int(pause["value"]) > now_epoch:
                return False, "Bot is paused"
            wins, losses = self._daily_results()
            if self.signal_count_today() >= 5:
                return False, "Daily signal limit reached"
            if wins >= 3:
                return False, "Daily win target reached"
            if losses >= 3:
                return False, "Daily loss limit reached"
        return True, ""

    def gale_pair(self) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT value FROM state WHERE key = 'gale_pair'").fetchone()
            return row["value"] if row and row["value"] else None

    def pair_blocked(self, pair: str, now: datetime) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = ?", (f"pair_pause_{pair}",)
            ).fetchone()
        return bool(row and int(row["value"]) > int(now.timestamp()))

    def report_result(self, signal_id: str, result: str, now: datetime) -> tuple[str, bool]:
        if result not in ("direct_win", "win_gale", "loss"):
            raise ValueError("Unknown result")
        with self._connect() as db:
            signal = db.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if signal is None:
                raise ValueError("This signal is no longer available")
            if signal["outcome"] is not None:
                raise ValueError("A result has already been recorded for this signal")
            if result == "win_gale" and signal["gale"]:
                raise ValueError("A second gale is disabled")
            is_win = result in ("direct_win", "win_gale")
            wins = int(is_win)
            losses = int(result in ("win_gale", "loss"))
            final_loss = int(result == "loss")
            day = self.today(now)
            db.execute(
                "UPDATE signals SET outcome = ?, result_at = ? WHERE id = ?",
                (result, int(now.timestamp()), signal_id),
            )
            db.execute(
                "INSERT INTO outcomes (signal_id, day, wins, losses, final_loss) "
                "VALUES (?, ?, ?, ?, ?)",
                (signal_id, day, wins, losses, final_loss),
            )
            pair = signal["pair"]
            if result == "loss" and not signal["gale"]:
                self._set(db, "gale_pair", pair)
            elif result == "loss" and signal["gale"]:
                self._set(db, "gale_pair", "")
                self._set(db, f"pair_pause_{pair}", str(int(now.timestamp()) + 3600))
            else:
                self._set(db, "gale_pair", "")

            last_results = db.execute(
                "SELECT final_loss FROM outcomes ORDER BY id DESC LIMIT 2"
            ).fetchall()
            consecutive = len(last_results) == 2 and all(row[0] for row in last_results)
            day_losses = db.execute(
                "SELECT COALESCE(SUM(losses), 0) FROM outcomes WHERE day = ?", (day,)
            ).fetchone()[0]
            if consecutive or day_losses >= 3:
                self._set(db, "pause_until", str(int(now.timestamp()) + 3600))
            return pair, is_win

    @staticmethod
    def _set(db: sqlite3.Connection, key: str, value: str) -> None:
        db.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def cooldown_active(self, pair: str, now: datetime) -> bool:
        last = self.last_signal_at(pair)
        return last is not None and int(now.timestamp()) - last < 600

    def has_candle_signal(self, pair: str, candle_time: int) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM signals WHERE pair = ? AND candle_time = ? LIMIT 1",
                (pair, candle_time),
            ).fetchone() is not None

# Telegram commands

class TelegramBot:
    def __init__(self, config: Config, store: Store) -> None:
        self.config = config
        self.store = store
        self.application = Application.builder().token(config.telegram_token).build()
        self.application.add_handler(CommandHandler("start", self.start))
        self.application.add_handler(CommandHandler("status", self.status))
        self.application.add_handler(CommandHandler("stop", self.stop))
        self.application.add_handler(CommandHandler("resume", self.resume))
        self.application.add_handler(CommandHandler("scan", self.scan))
        self.application.add_handler(CommandHandler("pairs", self.pairs))
        self.application.add_handler(CommandHandler("select", self.select))
        self.application.add_handler(CommandHandler("payout", self.payout))
        self.application.add_handler(CommandHandler("payouts", self.payouts))
        self.application.add_handler(CommandHandler("usage", self.usage))
        self.application.add_handler(CallbackQueryHandler(self.callback))
        self.application.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.control_button)
        )
        self.timezone = ZoneInfo(config.timezone)
        self.scan_handler: Callable[[], Awaitable[str]] | None = None
        self.pair_loader: Callable[[bool], Awaitable[list[PairOption]]] | None = None
        self.usage_loader: Callable[[], Awaitable[object]] | None = None
        self.pair_catalog_needs_refresh: Callable[[], bool] | None = None
        self.available_pairs: list[PairOption] = []
        self.scan_lock = asyncio.Lock()

    @staticmethod
    def _control_keyboard() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            [["⏹ Stop signals"], ["▶️ Resume signals"]],
            resize_keyboard=True,
            is_persistent=True,
        )

    async def send_control_panel(self) -> None:
        message = (
            "Signals are currently paused."
            if not self.store.signals_enabled()
            else "Quotex OTC signal bot is online. Use these buttons to pause or resume."
        )
        await self.application.bot.send_message(
            chat_id=self.config.telegram_chat_id,
            text=message,
            reply_markup=self._control_keyboard(),
        )

    def set_scan_handler(self, handler: Callable[[], Awaitable[str]]) -> None:
        self.scan_handler = handler

    def set_pair_loader(
        self,
        loader: Callable[[bool], Awaitable[list[PairOption]]],
        usage_loader: Callable[[], Awaitable[object]],
        needs_refresh: Callable[[], bool],
    ) -> None:
        self.pair_loader = loader
        self.usage_loader = usage_loader
        self.pair_catalog_needs_refresh = needs_refresh

    async def _load_pair_options(self, refresh: bool = False) -> list[PairOption]:
        if self.pair_loader is None:
            raise FeedError("Pair catalogue is not ready")
        needs_request = refresh or (
            self.pair_catalog_needs_refresh()
            if self.pair_catalog_needs_refresh
            else True
        )
        if needs_request and self.usage_loader:
            usage = await self.usage_loader()
            if usage.remaining < 1:
                raise FeedError("OTCharts candle/API request quota is empty")
        self.available_pairs = await self.pair_loader(refresh)
        return self.available_pairs

    def _authorized(self, update: Update) -> bool:
        return bool(
            update.effective_chat
            and str(update.effective_chat.id) == self.config.telegram_chat_id
        )

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        chat = update.effective_chat
        if not message or not chat:
            return
        if not self._authorized(update):
            await message.reply_text(
                f"This chat's Telegram ID is `{chat.id}`. Set "
                "`TELEGRAM_CHAT_ID` to this value in BotifyHost, then restart.",
                parse_mode="Markdown",
            )
            return
        await message.reply_text(
            "Quotex OTC 5-minute signal bot is running in read-only mode. "
            "It never places trades. Use the buttons below to pause or resume signals.",
            reply_markup=self._control_keyboard(),
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        allowed, reason = self.store.can_signal(datetime.now(self.timezone))
        state = (
            "signals paused"
            if not self.store.signals_enabled()
            else "waiting for signal result"
            if self.store.has_pending_signal()
            else "ready" if allowed else reason.lower()
        )
        await update.message.reply_text(
            f"Bot status: {state}.", reply_markup=self._control_keyboard()
        )

    async def stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        self.store.set_signals_enabled(False)
        await update.effective_message.reply_text(
            "Signal searching and posting paused. Existing result buttons still work.",
            reply_markup=self._control_keyboard(),
        )

    def _find_pair_option(self, value: str) -> PairOption | None:
        normalized = value.upper().replace("/", "").replace("_", "").replace(" ", "")
        for option in self.available_pairs:
            if normalized in {
                option.symbol.upper().replace("/", "").replace("_", "").replace(" ", ""),
                option.label.upper().replace("/", "").replace("_", "").replace(" ", ""),
            }:
                return option
        return None

    async def pairs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        refresh = bool(context.args and context.args[0].lower() == "refresh")
        try:
            options = await self._load_pair_options(refresh)
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not load OTCharts pairs: {error}")
            return
        selected = {item["symbol"] for item in self.store.selected_pairs()}
        available = [option for option in options if option.is_open]
        if not available:
            await update.effective_message.reply_text(
                "OTCharts did not report any supported open Quotex OTC pairs."
            )
            return
        lines = [
            f"{index}. {option.label} ({option.symbol})"
            f"{' — selected' if option.symbol in selected else ''}"
            for index, option in enumerate(available, 1)
        ]
        await update.effective_message.reply_text(
            "Open supported OTC pairs in your OTCharts Quotex book:\n"
            + "\n".join(lines)
            + "\n\nChoose up to five with /select 1 2 3. "
            "Use /pairs refresh to refresh the provider list."
        )

    async def select(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        try:
            options = await self._load_pair_options()
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not load OTCharts pairs: {error}")
            return
        available = [option for option in options if option.is_open]
        arguments = [
            part for arg in context.args for part in arg.split(",") if part.strip()
        ]
        if not arguments:
            await update.effective_message.reply_text(
                "Choose up to five pair numbers/symbols from /pairs, e.g. /select 1 2 3."
            )
            return
        chosen = []
        for argument in arguments:
            if argument.isdigit():
                index = int(argument) - 1
                option = available[index] if 0 <= index < len(available) else None
            else:
                option = self._find_pair_option(argument)
            if option is None or not option.is_open:
                await update.effective_message.reply_text(
                    f"'{argument}' is not an open pair in the current OTCharts list. Use /pairs."
                )
                return
            if option.symbol not in {item.symbol for item in chosen}:
                chosen.append(option)
        if len(chosen) > 5:
            await update.effective_message.reply_text("Choose no more than five pairs.")
            return
        selections = [
            {"label": option.label, "symbol": option.symbol} for option in chosen
        ]
        self.store.set_selected_pairs(selections)
        await update.effective_message.reply_text(
            "Selected pairs: " + ", ".join(option.label for option in chosen)
        )

    async def payout(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if len(context.args) != 2:
            await update.effective_message.reply_text(
                "Set a current payout with: /payout EURUSD_otc 85"
            )
            return
        option = self._find_pair_option(context.args[0])
        selected = {item["symbol"]: item["label"] for item in self.store.selected_pairs()}
        if option is None or option.symbol not in selected:
            await update.effective_message.reply_text(
                "Choose a pair selected in /select and enter it as shown in /pairs."
            )
            return
        try:
            percentage = float(context.args[1].removesuffix("%"))
            if not 0 <= percentage <= 100:
                raise ValueError
        except ValueError:
            await update.effective_message.reply_text("Payout must be a number from 0 to 100.")
            return
        pair = selected[option.symbol]
        self.store.set_payout(pair, percentage, datetime.now(self.timezone))
        await update.effective_message.reply_text(
            f"Saved {pair} payout at {percentage:g}% for 15 minutes. "
            "Verify it against the current Quotex payout before scanning."
        )

    async def payouts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        now = datetime.now(self.timezone)
        current = self.store.configured_payouts(now)
        selections = self.store.selected_pairs()
        lines = [
            f"{item['label']}: {current[item['label']]:g}% (valid)"
            if item["label"] in current
            else f"{item['label']}: not set or expired"
            for item in selections
        ]
        if not lines:
            lines = ["No pairs selected. Use /pairs, then /select."]
        await update.effective_message.reply_text(
            "Manual payouts expire after 15 minutes:\n" + "\n".join(lines)
        )

    async def usage(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if self.usage_loader is None:
            await update.effective_message.reply_text("OTCharts quota information is unavailable.")
            return
        try:
            usage = await self.usage_loader()
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not check OTCharts quota: {error}")
            return
        await update.effective_message.reply_text(
            f"OTCharts plan: {usage.plan_name or usage.plan}\n"
            f"Requests used: {usage.used}/{usage.quota} per {usage.per}\n"
            f"Requests remaining: {usage.remaining}"
        )

    async def scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if not self.store.signals_enabled():
            await update.effective_message.reply_text("Signals are paused. Use Resume signals first.")
            return
        if self.scan_handler is None:
            await update.effective_message.reply_text("Scanner is not ready yet.")
            return
        if self.scan_lock.locked():
            await update.effective_message.reply_text("A scan is already running.")
            return
        async with self.scan_lock:
            await update.effective_message.reply_text(
                "Checking current closed 5-minute candles. Each eligible pair uses one API call."
            )
            result = await self.scan_handler()
            await update.effective_message.reply_text(result)

    async def resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        self.store.set_signals_enabled(True)
        await update.effective_message.reply_text(
            "Signal searching resumed.", reply_markup=self._control_keyboard()
        )

    async def control_button(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        text = update.effective_message.text
        if text == "⏹ Stop signals":
            await self.stop(update, context)
        elif text == "▶️ Resume signals":
            await self.resume(update, context)

    async def send_signal(self, signal: Signal) -> str:
        signal_id = self.store.register_signal(signal)
        local_time = signal.created_at.astimezone(self.timezone)
        expiry = local_time + timedelta(minutes=5)
        candle_time = datetime.fromtimestamp(signal.candle.timestamp, ZoneInfo("UTC"))
        direction_icon = "🟩" if signal.direction == "BUY" else "🟥"
        gale_line = (
            f"\n🔁 1️⃣ GALE -> {(expiry + timedelta(minutes=5)):%H:%M} | "
            f"${self.config.base_amount * 2:g}"
            if not signal.gale
            else "\n🔁 1️⃣ GALE SIGNAL (no further gale)"
        )
        message = (
            f"💹 {signal.pair} | {local_time:%H:%M} | {signal.direction} {direction_icon}\n\n"
            f"⏱️ EXPIRY: {expiry:%H:%M} (5 MIN){gale_line}\n\n"
            f"💯 SCORE {signal.score}/4 ¦ ADX {signal.adx:.1f} ¦ ATRx {signal.atr_ratio:.2f}\n"
            f"💵 PAYOUT {signal.payout:.0f}% (manual) ¦ "
            f"AMOUNT ${self.config.base_amount * (2 if signal.gale else 1):g}\n"
            f"Reason: {signal.reason}\n"
            f"🕯️ Last Closed 5M ({candle_time:%Y-%m-%d %H:%M:%S %Z}): "
            f"O={signal.candle.open:.5f} | C={signal.candle.close:.5f}"
        )
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("Next ➡️", callback_data=f"next:{signal_id}")]]
        )
        try:
            await self.application.bot.send_message(
                chat_id=self.config.telegram_chat_id, text=message, reply_markup=keyboard
            )
        except Exception:
            self.store.cancel_signal(signal_id)
            raise
        return signal_id

    async def send_no_signal(self, reason: str) -> None:
        await self.application.bot.send_message(
            chat_id=self.config.telegram_chat_id, text=f"NO SIGNAL - {reason}"
        )

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        if not self._authorized(update):
            await query.answer("Not authorized.", show_alert=True)
            return
        data = query.data or ""
        if data.startswith("next:"):
            signal_id = data.partition(":")[2]
            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Direct win ✅", callback_data=f"result:direct_win:{signal_id}"),
                        InlineKeyboardButton("Win with gale ✅", callback_data=f"result:win_gale:{signal_id}"),
                    ],
                    [InlineKeyboardButton("Loss ❌", callback_data=f"result:loss:{signal_id}")],
                ]
            )
            await query.answer()
            await query.edit_message_reply_markup(reply_markup=keyboard)
            return
        if not data.startswith("result:"):
            await query.answer()
            return
        _, result, signal_id = data.split(":", 2)
        try:
            _, is_win = self.store.report_result(
                signal_id, result, datetime.now(self.timezone)
            )
        except ValueError as error:
            await query.answer(str(error), show_alert=True)
            return
        await query.answer("Result saved.")
        outcome = "WIN ✅" if is_win else "LOSS ❌"
        await query.edit_message_text(
            text=f"{query.message.text}\n\nResult recorded: {outcome}",
            reply_markup=None,
        )

# Application entry point

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("qxbot")
SCAN_COOLDOWN_SECONDS = 300


async def scan(
    feed: OTChartsFeed,
    bot: TelegramBot,
    store: Store,
    news: NewsCalendar,
    config: Config,
) -> str:
    timezone_info = ZoneInfo(config.timezone)
    now = datetime.now(timezone_info)
    if not store.signals_enabled():
        return "NO SIGNAL - signal searching is paused."
    allowed, reason = store.can_signal(now)
    if not allowed:
        return f"NO SIGNAL - {reason}."
    if store.has_pending_signal():
        return "NO SIGNAL - report the previous signal result first."

    last_scan = store.last_scan_at()
    if last_scan is not None and int(now.timestamp()) - last_scan < SCAN_COOLDOWN_SECONDS:
        wait_seconds = SCAN_COOLDOWN_SECONDS - (int(now.timestamp()) - last_scan)
        return f"Scan cooldown active; try again in {wait_seconds} seconds."

    selected_pairs = store.selected_pairs()
    if not selected_pairs:
        return "Select your pairs first: use /pairs, then /select 1 2 3."
    current_payouts = store.configured_payouts(now)
    payout_eligible_pairs = [
        item
        for item in selected_pairs
        if current_payouts.get(item["label"], 0) >= 80
    ]
    if not payout_eligible_pairs:
        return (
            "NO SIGNAL - no selected pair has a current payout at or above 80%. "
            "Set values with /payout EURUSD_otc 85, then check /payouts."
        )
    eligible_pairs = [
        item
        for item in payout_eligible_pairs
        if not store.pair_blocked(item["label"], now)
        and not store.cooldown_active(item["label"], now)
        and (not store.gale_pair() or store.gale_pair() == item["label"])
    ]
    if not eligible_pairs:
        return (
            "NO SIGNAL - no selected pair is eligible. Check payouts, cooldowns, "
            "and pair pauses with /payouts and /status."
        )

    try:
        if await news.blocked(datetime.now(timezone.utc)):
            return "NO SIGNAL - USD news blackout."
    except Exception:
        logger.exception("News calendar unavailable; failing closed")
        return "NO SIGNAL - news calendar unavailable."

    try:
        usage = await feed.usage()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - could not verify OTCharts API quota."
    symbols_request = feed.pair_options_need_refresh
    if symbols_request and usage.remaining < 1:
        return (
            f"NO SIGNAL - OTCharts quota has {usage.remaining} requests left; "
            "symbol discovery needs one request."
        )
    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."

    requests_attempted = int(symbols_request)
    if symbols_request:
        store.record_scan_attempt(now)
    try:
        options = await feed.available_pairs()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - OTCharts did not return its supported Quotex OTC list."
    available_by_symbol = {
        option.symbol: option for option in options if option.is_open
    }
    unavailable_pairs = [
        item["label"]
        for item in eligible_pairs
        if item["symbol"] not in available_by_symbol
    ]
    eligible_pairs = [
        item for item in eligible_pairs
        if item["symbol"] in available_by_symbol
    ]
    if not eligible_pairs:
        unavailable = ", ".join(unavailable_pairs) or "all configured pairs"
        return (
            f"NO SIGNAL - these selected pairs are not currently open in OTCharts: {unavailable}. "
            f"Symbol discovery used {requests_attempted} request."
        )

    try:
        usage = await feed.usage()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - could not verify OTCharts API quota."
    if usage.remaining < len(eligible_pairs):
        return (
            f"NO SIGNAL - OTCharts quota has {usage.remaining} requests left, "
            f"but this scan needs up to {len(eligible_pairs)} candle requests. "
            f"Symbol discovery used {requests_attempted} request."
        )

    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."
    if not symbols_request:
        store.record_scan_attempt(now)
    candidates = []
    for selected in eligible_pairs:
        pair = selected["label"]
        if not store.signals_enabled():
            return "Scan stopped; signal searching is paused."
        requests_attempted += 1
        try:
            candles = await feed.candles(selected["symbol"])
        except FeedError as error:
            logger.warning("%s", error)
            continue
        evaluation = evaluate(candles)
        if not evaluation.direction or evaluation.adx is None or evaluation.atr_ratio is None:
            continue
        candidates.append(
            (pair, current_payouts[pair], candles[-1], evaluation)
        )

    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."
    if not candidates:
        return (
            f"NO SIGNAL - no 4/4 setup. This scan used "
            f"{requests_attempted} OTCharts request(s)."
        )

    pair, payout, candle, evaluation = max(
        candidates, key=lambda item: item[3].adx or 0
    )
    now = datetime.now(timezone_info)
    allowed, reason = store.can_signal(now)
    current_gale_pair = store.gale_pair()
    if (
        not allowed
        or not store.signals_enabled()
        or store.has_pending_signal()
        or store.cooldown_active(pair, now)
        or current_gale_pair not in (None, pair)
        or store.has_candle_signal(pair, candle.timestamp)
        or int(now.timestamp()) - (candle.timestamp + 300) > 600
        or store.payout(pair, now) != payout
    ):
        return "NO SIGNAL - eligibility changed during the scan."
    try:
        if await news.blocked(datetime.now(timezone.utc)):
            return "NO SIGNAL - USD news blackout."
    except Exception:
        logger.exception("News calendar unavailable before sending; failing closed")
        return "NO SIGNAL - news calendar unavailable."
    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."

    signal = Signal(
        pair=pair,
        direction=evaluation.direction,
        score=evaluation.score,
        adx=evaluation.adx,
        atr_ratio=evaluation.atr_ratio,
        payout=payout,
        candle=candle,
        created_at=datetime.now(timezone_info),
        gale=current_gale_pair == pair,
    )
    await bot.send_signal(signal)
    return (
        f"Signal sent for {pair}. This scan used "
        f"{requests_attempted} OTCharts request(s)."
    )


async def run() -> None:
    config = Config.from_env()
    store = Store(config.database, config.timezone)
    news = NewsCalendar(config.news_url)
    feed = OTChartsFeed(config.otcharts_api_key)
    bot = TelegramBot(config, store)
    bot.set_scan_handler(lambda: scan(feed, bot, store, news, config))
    bot.set_pair_loader(
        feed.available_pairs,
        feed.usage,
        lambda: feed.pair_options_need_refresh,
    )

    await bot.application.initialize()
    await bot.application.start()
    if bot.application.updater is None:
        raise RuntimeError("Telegram polling updater is unavailable")
    await bot.application.updater.start_polling()
    logger.info("Telegram bot started in on-demand mode; no background scans")
    try:
        try:
            await bot.send_control_panel()
        except Forbidden:
            logger.exception(
                "Could not send startup message. Open the bot from your personal "
                "Telegram account and send /start to get that chat's ID, then set "
                "TELEGRAM_CHAT_ID in BotifyHost."
            )
        await asyncio.Event().wait()
    finally:
        await bot.application.updater.stop()
        await bot.application.stop()
        await bot.application.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
