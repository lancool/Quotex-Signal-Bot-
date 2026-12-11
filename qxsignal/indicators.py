from __future__ import annotations

from math import isfinite, sqrt

from .models import Candle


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
