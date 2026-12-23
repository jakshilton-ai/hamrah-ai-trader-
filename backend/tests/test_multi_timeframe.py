import unittest
from datetime import datetime, timedelta, timezone
from multi_timeframe import assess_multi_timeframe, timeframe_bias


class MultiTimeframeTests(unittest.TestCase):
    def candles(self, rising=True, count=100):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = []
        for i in range(count):
            price = 100 + i * 0.2 if rising else 120 - i * 0.2
            rows.append({
                "timestamp": (start + timedelta(hours=i)).isoformat(),
                "open": price, "high": price + 1, "low": price - 1,
                "close": price, "volume": 10,
            })
        return rows

    def test_bullish_timeframe_requires_price_above_both_emas(self):
        self.assertEqual(timeframe_bias(self.candles(True)), "bullish")

    def test_bearish_timeframe_requires_price_below_both_emas(self):
        self.assertEqual(timeframe_bias(self.candles(False)), "bearish")

    def test_all_higher_timeframes_must_confirm_long(self):
        result = assess_multi_timeframe("long", {
            "4h": self.candles(True), "1d": self.candles(True),
        })
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["status"], "confirmed")

    def test_opposing_higher_timeframe_blocks_signal(self):
        result = assess_multi_timeframe("long", {
            "4h": self.candles(True), "1d": self.candles(False),
        })
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["status"], "blocked_conflict")

    def test_missing_higher_timeframe_fails_closed(self):
        result = assess_multi_timeframe("short", {"1d": None})
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["status"], "blocked_data_unavailable")

    def test_non_directional_primary_signal_is_not_confirmed(self):
        result = assess_multi_timeframe("wait", {"4h": self.candles(True)})
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["status"], "not_evaluated")

    def test_daily_primary_has_no_higher_timeframe_gate(self):
        result = assess_multi_timeframe("long", {})
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["status"], "not_applicable")

    def test_insufficient_history_rejected(self):
        with self.assertRaises(ValueError):
            timeframe_bias(self.candles(count=40))


if __name__ == "__main__":
    unittest.main()
