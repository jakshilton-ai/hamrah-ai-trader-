import unittest

from technical_indicators import (wilder_atr, wilder_rsi, macd_histogram, market_structure_bias, volume_ratio)


class WilderIndicatorTests(unittest.TestCase):
    def test_rsi_is_neutral_for_flat_market(self):
        self.assertEqual(wilder_rsi([100.0] * 30, 14), 50.0)

    def test_rsi_reaches_upper_and_lower_bounds_for_one_way_moves(self):
        rising = [100.0 + i for i in range(30)]
        falling = [130.0 - i for i in range(30)]
        self.assertEqual(wilder_rsi(rising, 14), 100.0)
        self.assertEqual(wilder_rsi(falling, 14), 0.0)

    def test_rsi_rejects_non_finite_prices(self):
        with self.assertRaises(ValueError):
            wilder_rsi([100.0] * 20 + [float("nan")], 14)

    def test_atr_uses_true_range_and_wilder_smoothing(self):
        closes = [100.0 + i for i in range(20)]
        highs = [value + 2.0 for value in closes]
        lows = [value - 1.0 for value in closes]
        # Every true range is 3, so the Wilder ATR remains exactly 3.
        self.assertAlmostEqual(wilder_atr(highs, lows, closes, 14), 3.0)

    def test_atr_rejects_mismatched_or_short_history(self):
        with self.assertRaises(ValueError):
            wilder_atr([101.0] * 20, [99.0] * 19, [100.0] * 20, 14)
        with self.assertRaises(ValueError):
            wilder_atr([101.0] * 10, [99.0] * 10, [100.0] * 10, 14)

    def test_macd_histogram_uses_consistent_series(self):
        flat = [100.0] * 80
        rising = [100.0 + i for i in range(80)]
        falling = [180.0 - i for i in range(80)]
        self.assertAlmostEqual(macd_histogram(flat), 0.0)
        self.assertGreater(macd_histogram(rising), 0.0)
        self.assertLess(macd_histogram(falling), 0.0)

    def test_market_structure_requires_close_outside_prior_range(self):
        closes = [100.0 + i * 0.1 for i in range(21)]
        highs = [value + 1.0 for value in closes]
        lows = [value - 1.0 for value in closes]
        self.assertEqual(market_structure_bias(highs, lows, closes), "neutral")
        closes[-1] = 110.0
        self.assertEqual(market_structure_bias(highs, lows, closes), "bullish")
        closes[-1] = 90.0
        self.assertEqual(market_structure_bias(highs, lows, closes), "bearish")

    def test_volume_ratio_rejects_missing_or_sparse_baseline(self):
        ratio, available = volume_ratio([0.0] * 21)
        self.assertEqual(ratio, 0.0)
        self.assertFalse(available)
        sparse = [10.0] * 15 + [0.0] * 5 + [12.0]
        ratio, available = volume_ratio(sparse)
        self.assertEqual(ratio, 0.0)
        self.assertFalse(available)

    def test_volume_ratio_uses_positive_history_and_reports_zero_current_volume(self):
        ratio, available = volume_ratio([10.0] * 20 + [0.0])
        self.assertEqual(ratio, 0.0)
        self.assertTrue(available)
        ratio, available = volume_ratio([10.0] * 20 + [12.0])
        self.assertAlmostEqual(ratio, 1.2)
        self.assertTrue(available)


if __name__ == "__main__":
    unittest.main()
