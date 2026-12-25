import unittest
from datetime import datetime, timezone

from historical_market_data import (
    aggregate_hourly_to_four_hour,
    build_time_windows,
    history_bounds,
    normalize_coinbase_rows,
)


class HistoricalMarketDataTests(unittest.TestCase):
    def test_windows_are_contiguous_and_never_exceed_299_buckets(self):
        granularity = 3600
        start = 1_700_000_000 // granularity * granularity
        end = start + 750 * granularity
        windows = build_time_windows(start, end, granularity)
        self.assertEqual(windows[0][0], start)
        self.assertEqual(windows[-1][1], end)
        self.assertTrue(all(left[1] == right[0] for left, right in zip(windows, windows[1:])))
        self.assertTrue(all((right - left) // granularity <= 299 for left, right in windows))
        self.assertEqual(len(windows), 3)

    def test_history_segments_are_contiguous_and_bounded_to_five_years(self):
        now_epoch = 1_800_000_000
        start_recent, end_recent = history_bounds(now_epoch, 365, 0, 3600)
        start_older, end_older = history_bounds(now_epoch, 365, 365, 3600)
        self.assertEqual(end_older, start_recent)
        self.assertLess(start_older, end_older)
        with self.assertRaises(ValueError):
            history_bounds(now_epoch, 730, 1200, 3600)

    def test_coinbase_rows_are_normalized_sorted_and_deduplicated(self):
        start = 1_700_000_000 // 3600 * 3600
        rows = [
            [start + 3600, 9, 12, 10, 11, 5],
            [start, 8, 11, 9, 10, 4],
            [start, 8, 11, 9, 10, 4],
            [start + 7200, 0, 0, 0, 0, 0],
            ["bad", 1, 2, 1, 2, 3],
        ]
        candles = normalize_coinbase_rows(rows, start, start + 10800, 3600)
        self.assertEqual(len(candles), 2)
        self.assertLess(candles[0]["timestamp"], candles[1]["timestamp"])
        self.assertEqual(candles[0]["open"], 9)
        self.assertEqual(candles[1]["volume"], 5)

    def test_four_hour_aggregation_requires_four_contiguous_hours(self):
        start = 1_704_067_200  # UTC-aligned 4h boundary
        rows = []
        for index in range(4):
            rows.append({
                "timestamp": datetime.fromtimestamp(start + index * 3600, timezone.utc).isoformat(),
                "open": 100 + index, "high": 105 + index, "low": 95 + index,
                "close": 102 + index, "volume": 2,
            })
        rows.append({
            "timestamp": datetime.fromtimestamp(start + 5 * 3600, timezone.utc).isoformat(),
            "open": 110, "high": 112, "low": 109, "close": 111, "volume": 3,
        })
        result = aggregate_hourly_to_four_hour(rows)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["open"], 100)
        self.assertEqual(result[0]["close"], 105)
        self.assertEqual(result[0]["high"], 108)
        self.assertEqual(result[0]["low"], 95)
        self.assertEqual(result[0]["volume"], 8)

    def test_invalid_windows_and_symbols_are_rejected(self):
        with self.assertRaises(ValueError):
            build_time_windows(10, 10, 3600)
        with self.assertRaises(ValueError):
            build_time_windows(10, 20, 3600, chunk_size=300)


if __name__ == "__main__":
    unittest.main()
