import unittest
from datetime import datetime, timezone

from market_data_quality import assess_candle_quality


def candle(stamp, *, opened=100, high=102, low=99, close=101, volume=10):
    return {
        "timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        "open": opened, "high": high, "low": low, "close": close, "volume": volume,
    }


class MarketDataQualityTests(unittest.TestCase):
    def setUp(self):
        self.start = 1_800_000_000 // 3600 * 3600
        self.rows = [candle(self.start + index * 3600) for index in range(24)]
        self.now = self.start + 26 * 3600

    def test_complete_fresh_series_passes(self):
        result = assess_candle_quality(
            self.rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["status"], "pass")
        self.assertTrue(result["usable"])
        self.assertEqual(result["coverage_pct"], 100.0)
        self.assertEqual(result["missing_intervals"], 0)

    def test_missing_interval_blocks_by_default(self):
        rows = self.rows[:8] + self.rows[9:]
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["status"], "blocked")
        self.assertIn("missing_intervals", result["reasons"])
        self.assertEqual(result["missing_intervals"], 1)

    def test_invalid_ohlc_and_duplicate_are_reported(self):
        rows = list(self.rows)
        rows[4] = candle(self.start + 4 * 3600, low=103)
        rows.append(self.rows[3])
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["invalid_candles"], 1)
        self.assertEqual(result["duplicate_timestamps"], 1)
        self.assertFalse(result["usable"])

    def test_out_of_order_is_not_silently_sorted(self):
        rows = list(self.rows)
        rows[5], rows[6] = rows[6], rows[5]
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["out_of_order_timestamps"], 1)
        self.assertIn("out_of_order_timestamps", result["reasons"])

    def test_stale_or_unclosed_latest_candle_blocks(self):
        stale = assess_candle_quality(
            self.rows, interval_seconds=3600, now_epoch=self.start + 40 * 3600
        )
        unclosed = assess_candle_quality(
            self.rows, interval_seconds=3600, now_epoch=self.start + 23 * 3600 + 30 * 60
        )
        self.assertIn("latest_candle_stale_or_unclosed", stale["reasons"])
        self.assertIn("latest_candle_stale_or_unclosed", unclosed["reasons"])

    def test_timezone_missing_and_bad_parameters_are_rejected(self):
        rows = list(self.rows)
        rows[0] = dict(rows[0], timestamp="2026-01-01T00:00:00")
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["invalid_candles"], 1)
        with self.assertRaises(ValueError):
            assess_candle_quality(self.rows, interval_seconds=0, now_epoch=self.now)

    def test_fractional_second_timestamp_is_rejected(self):
        rows = list(self.rows)
        rows[0] = dict(rows[0], timestamp=rows[0]["timestamp"].replace("+00:00", ".500000+00:00"))
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["invalid_candles"], 1)
        self.assertIn("invalid_ohlcv_rows", result["reasons"])

    def test_boolean_ohlcv_and_non_numeric_coverage_are_rejected(self):
        rows = list(self.rows)
        rows[0] = dict(rows[0], volume=True)
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now
        )
        self.assertEqual(result["invalid_candles"], 1)
        with self.assertRaises(ValueError):
            assess_candle_quality(
                self.rows, interval_seconds=3600, now_epoch=self.now,
                min_coverage_pct="100",
            )


    def test_out_of_order_coverage_never_exceeds_100_percent(self):
        rows = [self.rows[0], self.rows[3], self.rows[1], self.rows[2]]
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now, min_candles=1
        )
        self.assertEqual(result["coverage_pct"], 100.0)
        self.assertEqual(result["missing_intervals"], 0)
        self.assertIn("out_of_order_timestamps", result["reasons"])
        self.assertFalse(result["usable"])

    def test_freshness_uses_latest_timestamp_not_last_input_row(self):
        rows = [self.rows[23], self.rows[22]]
        result = assess_candle_quality(
            rows, interval_seconds=3600, now_epoch=self.now, min_candles=1
        )
        expected_close = datetime.fromtimestamp(
            self.start + 24 * 3600, timezone.utc
        ).isoformat()
        self.assertEqual(result["latest_closed_at"], expected_close)
        self.assertFalse(result["stale"])
        self.assertIn("out_of_order_timestamps", result["reasons"])
        self.assertFalse(result["usable"])
        self.assertIn("out_of_order_timestamps", result["reasons"])
        self.assertFalse(result["usable"])


if __name__ == "__main__":
    unittest.main()
