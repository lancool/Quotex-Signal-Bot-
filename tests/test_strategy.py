import math
import unittest
from unittest.mock import patch

from qxbot import Candle, adx_values, atr_values, evaluate, macd_histogram, rsi


class IndicatorTests(unittest.TestCase):
    def test_indicator_outputs_align_with_candle_history(self) -> None:
        candles = [
            Candle(i * 300, 1 + i * 0.001, 1.01 + i * 0.001, 0.99 + i * 0.001, 1.005 + i * 0.001)
            for i in range(90)
        ]
        closes = [c.close for c in candles]
        self.assertEqual(len(rsi(closes)), len(candles))
        self.assertEqual(len(macd_histogram(closes)), len(candles))
        self.assertEqual(len(atr_values(candles)), len(candles))
        self.assertEqual(len(adx_values(candles)), len(candles))
        self.assertTrue(math.isfinite(adx_values(candles)[-1]))

    def test_flat_market_never_produces_a_signal(self) -> None:
        candles = [Candle(i * 300, 1, 1, 1, 1) for i in range(90)]
        result = evaluate(candles)
        self.assertIsNone(result.direction)
        self.assertEqual(result.reason, "NO SIGNAL - SIDEWAYS")

    def test_insufficient_history_is_rejected(self) -> None:
        candles = [Candle(i * 300, 1, 1.01, 0.99, 1) for i in range(69)]
        self.assertIsNone(evaluate(candles).direction)

    def test_signal_requires_all_four_conditions(self) -> None:
        candles = [Candle(i * 300, 100, 101, 99, 100) for i in range(80)]
        candles[-2] = Candle(78 * 300, 101, 102, 99, 100)
        candles[-1] = Candle(79 * 300, 99.5, 102, 99, 101.2)
        n = len(candles)
        fast = [101.0] * n
        slow = [100.0] * n
        rsi_values = [55.0] * n
        rsi_values[-1] = 56
        macd_values = [0.2] * n
        macd_values[-1] = 0.4
        bands = [(100.0, 102.0)] * n
        atr = [1.0] * n
        atr[-1] = 2.0
        adx = [30.0] * n
        with (
            patch("qxbot.ema", side_effect=[fast, slow]),
            patch("qxbot.rsi", return_value=rsi_values),
            patch("qxbot.macd_histogram", return_value=macd_values),
            patch("qxbot.bollinger", return_value=bands),
            patch("qxbot.atr_values", return_value=atr),
            patch("qxbot.adx_values", return_value=adx),
        ):
            result = evaluate(candles)
        self.assertEqual((result.direction, result.score), ("BUY", 4))

        rsi_values[-1] = 61
        with (
            patch("qxbot.ema", side_effect=[fast, slow]),
            patch("qxbot.rsi", return_value=rsi_values),
            patch("qxbot.macd_histogram", return_value=macd_values),
            patch("qxbot.bollinger", return_value=bands),
            patch("qxbot.atr_values", return_value=atr),
            patch("qxbot.adx_values", return_value=adx),
        ):
            result = evaluate(candles)
        self.assertIsNone(result.direction)
        self.assertEqual(result.score, 3)


if __name__ == "__main__":
    unittest.main()
