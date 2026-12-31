import unittest
from datetime import datetime, timedelta, timezone
from market_quality import assess_candle_quality, filter_closed_candles, historical_validation_time

class MarketQualityTests(unittest.TestCase):
    def candles(self, count=80):
        start = datetime(2026,1,1,tzinfo=timezone.utc)
        rows=[]
        for i in range(count):
            p=100+i*0.1
            rows.append({"timestamp":(start+timedelta(hours=i)).isoformat(),
                         "open":p,"high":p+1,"low":p-1,"close":p+0.2,"volume":10})
        return rows

    def test_valid_fresh_history_passes(self):
        rows=self.candles()
        now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(minutes=10)
        result=assess_candle_quality(rows,"1h",now=now)
        self.assertTrue(result["valid"])
        self.assertEqual(result["score"],100)
        self.assertEqual(result["gap_count"],0)

    def test_invalid_ohlc_fails_closed(self):
        rows=self.candles()
        rows[-1]["high"]=rows[-1]["close"]-1
        result=assess_candle_quality(rows,"1h",now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(minutes=5))
        self.assertFalse(result["valid"])
        self.assertTrue(any("OHLC" in issue for issue in result["issues"]))

    def test_stale_feed_fails_closed(self):
        rows=self.candles()
        result=assess_candle_quality(rows,"1h",now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(hours=3))
        self.assertFalse(result["valid"])
        self.assertIn("latest candle is stale",result["issues"])

    def test_gaps_are_reported_and_penalized(self):
        rows=self.candles()
        rows[-1]["timestamp"]=(datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(hours=2)).isoformat()
        now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(minutes=5)
        result=assess_candle_quality(rows,"1h",now=now)
        self.assertFalse(result["valid"])
        self.assertGreater(result["gap_count"],0)
        self.assertTrue(any("missing candle interval" in issue for issue in result["issues"]))
        self.assertLess(result["score"],100)
        self.assertTrue(result["warnings"])

    def test_duplicate_timestamps_fail(self):
        rows=self.candles()
        rows[-1]["timestamp"]=rows[-2]["timestamp"]
        now=datetime.fromisoformat(rows[-2]["timestamp"])+timedelta(minutes=5)
        result=assess_candle_quality(rows,"1h",now=now)
        self.assertFalse(result["valid"])
        self.assertTrue(any("duplicate candle timestamp" in issue for issue in result["issues"]))

    def test_out_of_order_rows_are_blocked_and_coverage_is_bounded(self):
        rows = self.candles(4)
        rows = [rows[0], rows[3], rows[1], rows[2]]
        now = datetime.fromisoformat(rows[1]["timestamp"]) + timedelta(minutes=10)
        result = assess_candle_quality(rows, "1h", now=now, min_candles=1)
        self.assertFalse(result["valid"])
        self.assertEqual(result["coverage_pct"], 100.0)
        self.assertEqual(result["missing_intervals"], 0)
        self.assertEqual(result["out_of_order_timestamps"], 1)

    def test_freshness_uses_latest_timestamp_not_last_input_row(self):
        rows = self.candles(4)
        rows = [rows[3], rows[2]]
        now = datetime.fromisoformat(rows[0]["timestamp"]) + timedelta(minutes=10)
        result = assess_candle_quality(rows, "1h", now=now, min_candles=1)
        self.assertFalse(result["valid"])
        self.assertEqual(result["latest_closed_at"],
                         (datetime.fromisoformat(rows[0]["timestamp"]) + timedelta(hours=1)).isoformat())
        self.assertEqual(result["out_of_order_timestamps"], 1)

    def test_boolean_volume_is_rejected(self):
        rows = self.candles()
        rows[0]["volume"] = True
        now = datetime.fromisoformat(rows[-1]["timestamp"]) + timedelta(minutes=10)
        result = assess_candle_quality(rows, "1h", now=now)
        self.assertFalse(result["valid"])
        self.assertTrue(any("volume must be numeric" in issue for issue in result["issues"]))

    def test_boolean_ohlc_is_rejected(self):
        rows = self.candles()
        rows[0]["open"] = True
        now = datetime.fromisoformat(rows[-1]["timestamp"]) + timedelta(minutes=10)
        result = assess_candle_quality(rows, "1h", now=now)
        self.assertFalse(result["valid"])
        self.assertTrue(any("OHLC values must be numeric" in issue for issue in result["issues"]))

    def test_fractional_second_timestamp_is_rejected(self):
        rows = self.candles()
        rows[0]["timestamp"] = rows[0]["timestamp"].replace("+00:00", ".500000+00:00")
        now = datetime.fromisoformat(rows[-1]["timestamp"]) + timedelta(minutes=10)
        result = assess_candle_quality(rows, "1h", now=now)
        self.assertFalse(result["valid"])
        self.assertTrue(any("timestamp is not aligned" in issue for issue in result["issues"]))

    def test_gap_allowance_is_explicit_and_bounded(self):
        rows = self.candles()
        rows[-1]["timestamp"] = (datetime.fromisoformat(rows[-1]["timestamp"]) + timedelta(hours=1)).isoformat()
        now = datetime.fromisoformat(rows[-1]["timestamp"]) + timedelta(minutes=5)
        blocked = assess_candle_quality(rows, "1h", now=now)
        allowed = assess_candle_quality(rows, "1h", now=now, max_missing_intervals=1)
        self.assertFalse(blocked["valid"])
        self.assertTrue(allowed["valid"])
        self.assertEqual(allowed["missing_intervals"], 1)

    def test_strict_requires_boolean_value(self):
        with self.assertRaisesRegex(ValueError, "strict must be a boolean"):
            assess_candle_quality(self.candles(), "1h", strict="false")

    def test_historical_validation_time_supports_aggregated_four_hour_candles(self):
        rows = self.candles(8)
        four_hour_rows = []
        for index in range(1, 8, 4):
            bucket = datetime.fromisoformat(rows[index]["timestamp"]).replace(
                hour=(datetime.fromisoformat(rows[index]["timestamp"]).hour // 4) * 4
            )
            four_hour_rows.append({
                "timestamp": bucket.isoformat(),
                "open": rows[index - 3]["open"] if index >= 3 else rows[0]["open"],
                "high": max(row["high"] for row in rows[max(0, index - 3):index + 1]),
                "low": min(row["low"] for row in rows[max(0, index - 3):index + 1]),
                "close": rows[index]["close"],
                "volume": 40,
            })
        expected = datetime.fromisoformat(four_hour_rows[-1]["timestamp"]) + timedelta(hours=4)
        self.assertEqual(historical_validation_time(four_hour_rows, "4h"), expected)

    def test_historical_validation_time_uses_latest_parseable_timestamp(self):
        rows = self.candles(4)
        rows = [rows[3], rows[1], rows[2]]
        fixed_now = datetime(2026, 1, 1, 4, tzinfo=timezone.utc)
        result = historical_validation_time(rows, "1h", now=fixed_now)
        self.assertEqual(result, datetime.fromisoformat(rows[0]["timestamp"]) + timedelta(hours=1))

    def test_historical_validation_time_does_not_crash_on_malformed_rows(self):
        rows = self.candles(3)
        rows.append({"timestamp": "not-a-timestamp"})
        fixed_now = datetime(2026, 1, 1, 4, tzinfo=timezone.utc)
        result = historical_validation_time(rows, "1h", now=fixed_now)
        self.assertEqual(result, datetime.fromisoformat(rows[2]["timestamp"]) + timedelta(hours=1))

    def test_historical_validation_time_does_not_mask_small_future_skew(self):
        fixed_now = datetime(2026, 1, 1, 0, 59, 30, tzinfo=timezone.utc)
        rows = self.candles(1)
        rows[0]["timestamp"] = (fixed_now + timedelta(seconds=30)).isoformat()
        self.assertEqual(historical_validation_time(rows, "1h", now=fixed_now), fixed_now)

    def test_historical_validation_time_uses_wall_clock_for_future_data(self):
        fixed_now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = self.candles(2)
        rows.append({
            "timestamp": (fixed_now + timedelta(hours=2)).isoformat(),
            "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1,
        })
        self.assertEqual(historical_validation_time(rows, "1h", now=fixed_now), fixed_now)

    def test_unsupported_interval_fails(self):
        result=assess_candle_quality(self.candles(),"3h")
        self.assertFalse(result["valid"])
        self.assertEqual(result["score"],0)

    def test_future_dated_latest_candle_fails_closed(self):
        rows=self.candles()
        now=datetime.fromisoformat(rows[-1]["timestamp"])-timedelta(minutes=5)
        result=assess_candle_quality(rows,"1h",now=now)
        self.assertFalse(result["valid"])
        self.assertIn("latest candle timestamp is in the future",result["issues"])

    def test_currently_forming_candle_is_excluded(self):
        rows=self.candles()
        now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(minutes=30)
        closed=filter_closed_candles(rows,"1h",now=now)
        self.assertEqual(len(closed),len(rows)-1)
        self.assertEqual(closed[-1],rows[-2])

    def test_candle_is_included_at_or_after_close_boundary(self):
        rows=self.candles()
        now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(hours=1)
        closed=filter_closed_candles(rows,"1h",now=now)
        self.assertEqual(len(closed),len(rows))

    def test_malformed_timestamp_is_preserved_for_quality_rejection(self):
        rows=self.candles()
        rows[-1]["timestamp"]="not-a-timestamp"
        closed=filter_closed_candles(rows,"1h")
        self.assertEqual(closed[-1],rows[-1])

    def test_missing_volume_is_reported_without_falsely_marking_ohlc_invalid(self):
        rows=self.candles()
        for row in rows:
            row["volume"]=0
        now=datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(minutes=5)
        result=assess_candle_quality(rows,"1h",now=now)
        self.assertTrue(result["valid"])
        self.assertEqual(result["volume_available_count"],0)
        self.assertEqual(result["volume_coverage_pct"],0)
        self.assertIn("volume unavailable across all candles",result["warnings"])

if __name__ == "__main__":
    unittest.main()
