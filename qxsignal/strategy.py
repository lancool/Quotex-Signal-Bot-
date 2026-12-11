from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from .indicators import adx_values, atr_values, bollinger, ema, macd_histogram, rsi
from .models import Candle

PAIRS = (
    "EUR/USD OTC",
    "GBP/USD OTC",
    "USD/JPY OTC",
    "EUR/JPY OTC",
    "AUD/USD OTC",
)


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
