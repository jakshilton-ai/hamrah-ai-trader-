import unittest
import time
from unittest.mock import AsyncMock, patch
import market_watchers as mw
from datetime import datetime, timedelta, timezone

from market_watchers import detect_market_choch, classify_market_structure, detect_market_bos, detect_market_swings, candle_metrics, parse_rss, _fingerprint, _autonomous_research_evaluation_fingerprint, _validate_market_summary, _validate_market_insight_fields, _summaries_too_similar, _valid_trader_extraction, _build_market_summary, _sanitize_trader_extraction


class MarketWatcherTests(unittest.TestCase):
    def test_autonomous_research_identity_is_stable_but_changes_with_policy(self):
        result = {
            "engine": "HAMRAH-AUTONOMOUS-REGIME-RESEARCH-v1",
            "acceptance_policy": {
                "minimum_training_trades": 100,
                "minimum_holdout_trades": 10,
                "requires_positive_net_return": True,
            },
        }
        args = {
            "symbol": "BTCUSD", "interval": "1h", "result": result,
            "dataset_fingerprint": "a" * 64,
            "latest_candle_timestamp": "2026-12-26T10:00:00+00:00",
        }
        first = _autonomous_research_evaluation_fingerprint(**args)
        repeated = _autonomous_research_evaluation_fingerprint(**args)
        changed_policy = {
            **result,
            "acceptance_policy": {
                **result["acceptance_policy"],
                "minimum_training_trades": 5,
            },
        }
        changed = _autonomous_research_evaluation_fingerprint(
            **{**args, "result": changed_policy}
        )
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, changed)

    def test_autonomous_research_identity_rejects_missing_policy_or_engine(self):
        base = {
            "symbol": "BTCUSD", "interval": "1h",
            "dataset_fingerprint": "a" * 64,
            "latest_candle_timestamp": "2026-12-26T10:00:00+00:00",
        }
        with self.assertRaisesRegex(RuntimeError, "acceptance policy"):
            _autonomous_research_evaluation_fingerprint(
                **base, result={"engine": "research-v1"}
            )
        with self.assertRaisesRegex(RuntimeError, "engine identity"):
            _autonomous_research_evaluation_fingerprint(
                **base, result={"acceptance_policy": {"minimum_training_trades": 100}}
            )

    def setUp(self):
        self.candles = []
        for i in range(25):
            close = 100 + i
            self.candles.append({
                "timestamp": (datetime(2026, 12, 11, tzinfo=timezone.utc) + timedelta(hours=i)).isoformat(),
                "open": close - 0.5, "high": close + 1,
                "low": close - 1, "close": close,
                "volume": 100 + i,
            })

    def test_deterministic_summary_preserves_exact_metric_values(self):
        snap = {
            "change_1_candle_pct": 0.00467,
            "change_24_candles_pct": 0.48577,
            "range_24_candles_pct": 0.55994,
            "atr_14_pct": 0.12345,
            "volume_ratio_20": 0.6725,
            "trend_20": "up",
        }
        summary = _build_market_summary(snap)
        self.assertIn("0.00467", summary)
        self.assertIn("0.48577", summary)
        self.assertIn("0.55994", summary)
        self.assertIn("0.12345", summary)
        self.assertIn("0.6725", summary)
        self.assertNotIn("48.577", summary)

    def test_deterministic_summary_uses_persian_trend_and_separator(self):
        snap = {
            "change_1_candle_pct": 0.1,
            "change_24_candles_pct": 0.2,
            "range_24_candles_pct": 0.3,
            "atr_14_pct": 0.4,
            "trend_20": "up",
        }
        summary = _build_market_summary(snap)
        self.assertIn("\u0635\u0639\u0648\u062f\u06cc", summary)
        self.assertIn("\u061b", summary)
        self.assertNotIn("None", summary)

    def test_rejects_invalid_candle_timestamp(self):
        candles = [dict(c) for c in self.candles]
        candles[5]["timestamp"] = "not-a-timestamp"
        with self.assertRaisesRegex(ValueError, "Invalid candle timestamp"):
            candle_metrics(candles)

    def test_rejects_duplicate_candle_timestamp(self):
        candles = [dict(c) for c in self.candles]
        candles[5]["timestamp"] = candles[4]["timestamp"]
        with self.assertRaisesRegex(ValueError, "duplicated or out of order"):
            candle_metrics(candles)

    def test_rejects_out_of_order_candle_timestamp(self):
        candles = [dict(c) for c in self.candles]
        candles[5]["timestamp"], candles[6]["timestamp"] = (
            candles[6]["timestamp"], candles[5]["timestamp"]
        )
        with self.assertRaisesRegex(ValueError, "duplicated or out of order"):
            candle_metrics(candles)

    def test_reports_timeframe_gaps_without_rejecting_data(self):
        candles = [dict(c) for c in self.candles]
        for index in range(10, len(candles)):
            candles[index]["timestamp"] = (
                datetime.fromisoformat(candles[index]["timestamp"]) + timedelta(hours=2)
            ).isoformat()
        result = candle_metrics(candles, "1h")
        self.assertGreater(result["timestamp_gap_count"], 0)
        self.assertEqual(result["max_timestamp_gap_seconds"], 10800)

    def test_forex_weekend_gap_is_classified_separately(self):
        candles = [dict(c) for c in self.candles]
        monday = datetime(2026, 12, 14, tzinfo=timezone.utc)
        for index in range(10, len(candles)):
            candles[index]["timestamp"] = (
                monday + timedelta(hours=index - 10)
            ).isoformat()

        result = candle_metrics(candles, "1h", "EURUSD")
        self.assertEqual(result["timestamp_gap_count"], 62)
        self.assertEqual(result["timestamp_weekend_gap_count"], 1)
        self.assertEqual(result["max_timestamp_gap_seconds"], 63 * 3600)

    def test_crypto_weekend_gap_keeps_continuous_market_counting(self):
        candles = [dict(c) for c in self.candles]
        monday = datetime(2026, 12, 14, tzinfo=timezone.utc)
        for index in range(10, len(candles)):
            candles[index]["timestamp"] = (
                monday + timedelta(hours=index - 10)
            ).isoformat()

        result = candle_metrics(candles, "1h", "BTCUSD")
        self.assertGreater(result["timestamp_gap_count"], 0)
        self.assertEqual(result["timestamp_weekend_gap_count"], 0)

    def test_forex_weekday_gap_is_still_counted(self):
        candles = [dict(c) for c in self.candles]
        monday = datetime(2026, 12, 14, tzinfo=timezone.utc)
        for index in range(len(candles)):
            extra_hours = max(0, index - 9)
            candles[index]["timestamp"] = (
                monday + timedelta(hours=index + extra_hours)
            ).isoformat()

        result = candle_metrics(candles, "1h", "EURUSD")
        self.assertGreater(result["timestamp_gap_count"], 0)
        self.assertEqual(result["timestamp_weekend_gap_count"], 0)

    def test_candle_metrics_calculates_change_and_volatility(self):
        result = candle_metrics(self.candles)
        self.assertAlmostEqual(result["change_1_candle_pct"], (124 / 123 - 1) * 100, places=4)
        self.assertGreater(result["atr_14_pct"], 0)
        self.assertEqual(result["trend_20"], "up")
        self.assertEqual(result["candle_timestamp"], self.candles[-1]["timestamp"])

    def test_atr_14_uses_wilder_smoothing(self):
        candles = []
        for i in range(25):
            candle = dict(self.candles[i])
            candle.update({
                "open": 100,
                "high": 100 + i / 2,
                "low": 100 - i / 2,
                "close": 100,
            })
            candles.append(candle)

        expected_trs = list(range(1, 25))
        expected_atr = sum(expected_trs[:14]) / 14
        for true_range in expected_trs[14:]:
            expected_atr = (
                expected_atr * 13 + true_range
            ) / 14

        result = candle_metrics(candles)
        self.assertAlmostEqual(
            result["atr_14_pct"],
            round(expected_atr, 5),
            places=5,
        )

    def test_24_candle_metrics_require_full_history(self):
        result_21 = candle_metrics(self.candles[:21])
        self.assertIsNone(result_21["change_24_candles_pct"])
        self.assertIsNone(result_21["range_24_candles_pct"])
        self.assertEqual(result_21["trend_20"], "up")

        result_24 = candle_metrics(self.candles[:24])
        self.assertIsNone(result_24["change_24_candles_pct"])
        self.assertIsNotNone(result_24["range_24_candles_pct"])

        result_25 = candle_metrics(self.candles[:25])
        self.assertIsNotNone(result_25["change_24_candles_pct"])
        self.assertIsNotNone(result_25["range_24_candles_pct"])

    def test_market_summary_skips_unavailable_24_candle_metrics(self):
        snap = {
            "change_1_candle_pct": 0.1,
            "atr_14_pct": 0.2,
            "trend_20": "up",
            "change_24_candles_pct": None,
            "range_24_candles_pct": None,
        }
        summary = _build_market_summary(snap)
        self.assertIn("0.10000", summary)
        self.assertIn("0.20000", summary)
        self.assertNotIn("\u0628\u06cc\u0633\u062a\u200c\u0648\u0686\u0647\u0627\u0631", summary)

    def test_rejects_too_little_candle_history(self):
        with self.assertRaises(ValueError):
            candle_metrics(self.candles[:20])

    def test_rejects_non_positive_and_non_finite_ohlc_prices(self):
        for invalid in (0, -1, float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                candles = [dict(c) for c in self.candles]
                candles[10]["close"] = invalid
                with self.assertRaises(ValueError):
                    candle_metrics(candles)

    def test_rejects_inconsistent_ohlc_values(self):
        candles = [dict(c) for c in self.candles]
        candles[10]["high"] = candles[10]["close"] - 1
        with self.assertRaisesRegex(ValueError, "Inconsistent OHLC"):
            candle_metrics(candles)

    def test_rejects_negative_or_non_finite_volume(self):
        for invalid in (-1, float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                candles = [dict(c) for c in self.candles]
                candles[10]["volume"] = invalid
                with self.assertRaises(ValueError):
                    candle_metrics(candles)

    def test_rejects_missing_or_non_numeric_ohlc_fields(self):
        candles = [dict(c) for c in self.candles]
        del candles[10]["open"]
        with self.assertRaisesRegex(ValueError, "Invalid numeric candle data"):
            candle_metrics(candles)

        candles = [dict(c) for c in self.candles]
        candles[10]["close"] = "not-a-number"
        with self.assertRaisesRegex(ValueError, "Invalid numeric candle data"):
            candle_metrics(candles)

    def test_parses_rss_items_with_public_links(self):
        xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel><item>
          <title>Michael Saylor discusses bitcoin position</title>
          <link>https://example.com/story/1</link>
          <description>Public interview excerpt</description>
          <pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""
        items = parse_rss(xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["link"], "https://example.com/story/1")
        self.assertIn("Michael Saylor", items[0]["title"])

    def test_parses_atom_links(self):
        xml = """<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Trader public note</title><link href="https://example.com/a"/>
          <summary>Public statement</summary><updated>2026-12-11T10:00:00Z</updated>
        </entry></feed>"""
        items = parse_rss(xml)
        self.assertEqual(items[0]["link"], "https://example.com/a")


    def test_market_summary_accepts_matching_persian_metric(self):
        snap = {"change_24_candles_pct": 2.34567, "trend_20": "up"}
        summary = "\u0631\u0648\u0646\u062f \u0628\u0627\u0632\u0627\u0631 \u0628\u0627 \u062a\u063a\u06cc\u06cc\u0631 \u06f2\u066b\u06f3\u06f4\u06f5\u06f6\u06f7 \u062f\u0631\u0635\u062f\u06cc \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0635\u0639\u0648\u062f\u06cc \u0628\u0648\u062f\u0647 \u0627\u0633\u062a."
        self.assertIsNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_opposite_trend(self):
        snap = {"change_24_candles_pct": 2.34567, "trend_20": "down"}
        summary = "\u0631\u0648\u0646\u062f \u0628\u0627\u0632\u0627\u0631 \u0628\u0627 \u062a\u063a\u06cc\u06cc\u0631 \u06f2\u066b\u06f3\u0664\u06f5\u06f6\u06f7 \u062f\u0631\u0635\u062f\u06cc \u0635\u0639\u0648\u062f\u06cc \u0627\u0633\u062a \u0648 \u0627\u0632 \u062d\u0631\u06a9\u062a \u0628\u0627\u0632\u0627\u0631 \u062e\u0628\u0631 \u0645\u06cc\u200c\u062f\u0647\u062f."
        self.assertIn("conflicts", _validate_market_summary(summary, snap))

    def test_market_summary_accepts_matching_down_trend(self):
        snap = {"change_24_candles_pct": -1.25, "trend_20": "down"}
        summary = "\u0631\u0648\u0646\u062f \u0628\u0627\u0632\u0627\u0631 \u0628\u0627 \u062a\u063a\u06cc\u06cc\u0631 \u0645\u0646\u0641\u06cc \u0648 \u0631\u0648\u0646\u062f \u0646\u0632\u0648\u0644\u06cc \u0647\u0645\u0631\u0627\u0647 \u0627\u0633\u062a \u0648 \u0646\u0634\u0627\u0646\u0647 \u0641\u0634\u0627\u0631 \u0641\u0631\u0648\u0634 \u0627\u0633\u062a."
        self.assertIsNone(_validate_market_summary(summary, snap))


    def test_market_summary_rejects_negated_up_trend(self):
        snap = {"change_24_candles_pct": 2.34567, "trend_20": "up"}
        summary = "\u0631\u0648\u0646\u062f \u0635\u0639\u0648\u062f\u06cc \u0646\u06cc\u0633\u062a \u0648 \u062a\u063a\u06cc\u06cc\u0631 \u0642\u06cc\u0645\u062a \u0642\u0627\u0628\u0644 \u062a\u0648\u062c\u0647 \u0627\u0633\u062a."
        self.assertIn("negated", _validate_market_summary(summary, snap))

    def test_market_summary_rejects_negated_down_trend(self):
        snap = {"change_24_candles_pct": -1.25, "trend_20": "down"}
        summary = "\u0631\u0648\u0646\u062f \u0646\u0632\u0648\u0644\u06cc \u0646\u06cc\u0633\u062a \u0648 \u062a\u063a\u06cc\u06cc\u0631 \u0642\u06cc\u0645\u062a \u0642\u0627\u0628\u0644 \u062a\u0648\u062c\u0647 \u0627\u0633\u062a."
        self.assertIn("negated", _validate_market_summary(summary, snap))

    def test_market_summary_rejects_negated_flat_trend(self):
        snap = {"change_24_candles_pct": 0.0, "trend_20": "flat"}
        summary = "\u0631\u0648\u0646\u062f \u062e\u0646\u062b\u06cc \u0646\u06cc\u0633\u062a \u0648 \u062a\u063a\u06cc\u06cc\u0631 \u0642\u06cc\u0645\u062a \u0642\u0627\u0628\u0644 \u062a\u0648\u062c\u0647 \u0627\u0633\u062a."
        self.assertIn("negated", _validate_market_summary(summary, snap))

    def test_market_summary_rejects_mixed_trend_directions(self):
        snap = {"change_24_candles_pct": 1.0, "trend_20": "up"}
        summary = "\u0631\u0648\u0646\u062f \u0628\u0627\u0632\u0627\u0631 \u0635\u0639\u0648\u062f\u06cc \u0648 \u0647\u0645\u0632\u0645\u0627\u0646 \u0646\u0632\u0648\u0644\u06cc \u0627\u0633\u062a \u0648 \u0628\u0627 \u062a\u063a\u06cc\u06cc\u0631 \u0642\u06cc\u0645\u062a \u0647\u0645\u0631\u0627\u0647 \u0634\u062f\u0647 \u0627\u0633\u062a."
        self.assertIn("conflicting", _validate_market_summary(summary, snap))

    def test_market_summary_rejects_unsupported_number(self):
        snap = {"change_24_candles_pct": 2.34567}
        summary = "\u0631\u0648\u0646\u062f \u0628\u0627\u0632\u0627\u0631 \u0628\u0627 \u062a\u063a\u06cc\u06cc\u0631 \u06f9\u0669\u066b\u06f9 \u062f\u0631\u0635\u062f\u06cc \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0635\u0639\u0648\u062f\u06cc \u0628\u0648\u062f\u0647 \u0627\u0633\u062a."
        self.assertIsNotNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_generic_persian_text(self):
        snap = {"change_24_candles_pct": 2.34567}
        summary = "\u0628\u0627\u0632\u0627\u0631 \u0627\u0645\u0631\u0648\u0632 \u0648\u0636\u0639\u06cc\u062a \u0628\u0633\u06cc\u0627\u0631 \u062e\u0648\u0628\u06cc \u062f\u0627\u0631\u062f \u0648 \u0628\u0627\u06cc\u062f \u0645\u0646\u062a\u0638\u0631 \u0645\u0627\u0646\u062f."
        self.assertIsNotNone(_validate_market_summary(summary, snap))


    def test_market_summary_rejects_number_borrowed_from_another_metric(self):
        snap = {"change_24_candles_pct": 9.9, "atr_14_pct": 0.5}
        summary = "مقدار ATR در این بازه برابر ۹.۹ درصد است و شدت نوسان را توصیف می‌کند."
        self.assertIn("does not match", _validate_market_summary(summary, snap))

    def test_market_summary_accepts_number_for_its_own_metric(self):
        snap = {"atr_14_pct": 0.5}
        summary = "مقدار ATR در این بازه برابر ۰.۵ درصد است و شدت نوسان را توصیف می‌کند."
        self.assertIsNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_number_borrowed_between_change_metrics(self):
        snap = {"change_1_candle_pct": 1.25, "change_24_candles_pct": 9.9}
        summary = "تغییر کندل اخیر برابر ۹.۹ درصد است و وضعیت بازار در این بازه قابل بررسی است."
        self.assertIsNotNone(_validate_market_summary(summary, snap))


    def test_market_summary_accepts_matching_24_candle_change(self):
        snap = {"change_1_candle_pct": 1.25, "change_24_candles_pct": 9.9}
        summary = "\u062a\u063a\u06cc\u06cc\u0631 \u0628\u06cc\u0633\u062a \u0648 \u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644 \u0628\u0631\u0627\u0628\u0631 9.9 \u062f\u0631\u0635\u062f \u0627\u0633\u062a \u0648 \u0648\u0636\u0639\u06cc\u062a \u0628\u0627\u0632\u0627\u0631 \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0642\u0627\u0628\u0644 \u0628\u0631\u0631\u0633\u06cc \u0627\u0633\u062a."
        self.assertIsNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_one_candle_value_for_24_candle_claim(self):
        snap = {"change_1_candle_pct": 1.25, "change_24_candles_pct": 9.9}
        summary = "\u062a\u063a\u06cc\u06cc\u0631 \u0628\u06cc\u0633\u062a \u0648 \u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644 \u0628\u0631\u0627\u0628\u0631 1.25 \u062f\u0631\u0635\u062f \u0627\u0633\u062a \u0648 \u0648\u0636\u0639\u06cc\u062a \u0628\u0627\u0632\u0627\u0631 \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0642\u0627\u0628\u0644 \u0628\u0631\u0631\u0633\u06cc \u0627\u0633\u062a."
        self.assertIsNotNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_ambiguous_change_timeframe(self):
        snap = {"change_1_candle_pct": 1.25, "change_24_candles_pct": 9.9}
        summary = "\u062a\u063a\u06cc\u06cc\u0631 \u0628\u0627\u0632\u0627\u0631 \u0628\u0631\u0627\u0628\u0631 9.9 \u062f\u0631\u0635\u062f \u0627\u0633\u062a \u0648 \u0634\u0631\u0627\u06cc\u0637 \u0641\u0639\u0644\u06cc \u0646\u06cc\u0627\u0632\u0645\u0646\u062f \u0628\u0631\u0631\u0633\u06cc \u062f\u0642\u06cc\u0642\u200c\u062a\u0631 \u0627\u0633\u062a."
        result = _validate_market_summary(summary, snap)
        self.assertIn("ambiguous change timeframe", result)

    def test_market_summary_rejects_generic_template(self):
        snap = {"change_24_candles_pct": 2.3}
        summary = "تغییر قیمت و دامنه نوسان این بازه، شدت حرکت بازار را نشان می‌دهد."
        self.assertIn("Generic", _validate_market_summary(summary, snap))

    def test_market_insight_rejects_generic_pattern(self):
        self.assertIn("generic", _validate_market_insight_fields("normal", "trend", 70))

    def test_market_insight_rejects_nan_confidence(self):
        self.assertIn("0-100", _validate_market_insight_fields("normal", "ascending_channel", float("nan")))

    def test_market_insight_accepts_specific_pattern_and_confidence(self):
        self.assertIsNone(_validate_market_insight_fields("normal", "ascending_channel", 72))

    def test_market_insight_accepts_unknown_pattern(self):
        self.assertIsNone(_validate_market_insight_fields("normal", "unknown", None))

    def test_market_insight_rejects_ambiguous_direction_labels(self):
        for pattern in ("up", "down", "Trend Reversal", "bullish", "bearish"):
            with self.subTest(pattern=pattern):
                self.assertIsNotNone(
                    _validate_market_insight_fields("normal", pattern, 72)
                )

    def test_market_insight_accepts_supported_pattern_variants(self):
        self.assertIsNone(
            _validate_market_insight_fields("normal", "Double Top", 70)
        )

    def test_market_insight_rejects_unknown_pattern_names(self):
        self.assertIn(
            "supported technical-pattern",
            _validate_market_insight_fields("normal", "random_formation", 70),
        )

    def test_rejects_duplicate_summaries(self):
        first = "روند صعودی قیمت با افزایش بازده و تقویت حجم معاملات در این بازه همراه است."
        second = "روند صعودی قیمت با افزایش بازده و تقویت حجم معاملات در این بازه همراه است."
        self.assertTrue(_summaries_too_similar(first, second))

    def test_trader_extraction_accepts_supported_price_and_quote(self):
        article = "Strategy bought Bitcoin at $42,000 in a public disclosure."
        extraction = {
            "is_trade_disclosure": True, "is_whale_activity": False,
            "entry_price": "$42,000", "exit_price": None,
            "confidence": 80, "evidence_quote": "bought Bitcoin at $42,000",
            "summary": "Publicly disclosed purchase"
        }
        self.assertTrue(_valid_trader_extraction(extraction, article))

    def test_trader_extraction_rejects_amount_as_entry_price(self):
        article = "Strategy acquired 500 Bitcoin for $24 million."
        extraction = {
            "is_trade_disclosure": False, "entry_price": "$24 million",
            "evidence_quote": "acquired 500 Bitcoin for $24 million"
        }
        self.assertFalse(_valid_trader_extraction(extraction, article))

    def test_trader_extraction_rejects_disclosure_without_quote(self):
        article = "A public market update."
        extraction = {"is_trade_disclosure": True, "evidence_quote": ""}
        self.assertFalse(_valid_trader_extraction(extraction, article))

    def test_trader_extraction_rejects_quote_absent_from_article(self):
        article = "A public market update."
        extraction = {
            "is_whale_activity": True,
            "evidence_quote": "Whale moved a large amount"
        }
        self.assertFalse(_valid_trader_extraction(extraction, article))

    def test_fingerprint_is_deterministic(self):
        self.assertEqual(_fingerprint("a", "b"), _fingerprint("a", "b"))
        self.assertNotEqual(_fingerprint("a", "b"), _fingerprint("b", "a"))


    def test_market_summary_rejects_number_near_wrong_metric(self):
        snap = {"change_24_candles_pct": 9.9, "atr_14_pct": 0.5}
        summary = "\u062a\u063a\u06cc\u06cc\u0631 \u0642\u06cc\u0645\u062a \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0642\u0627\u0628\u0644 \u062a\u0648\u062c\u0647 \u0627\u0633\u062a \u0648 \u0645\u0642\u062f\u0627\u0631 ATR \u0628\u0631\u0627\u0628\u0631 9\u066b9 \u062f\u0631\u0635\u062f \u0627\u0633\u062a \u0648 \u0634\u062f\u062a \u0646\u0648\u0633\u0627\u0646 \u0631\u0627 \u062a\u0648\u0635\u06cc\u0641 \u0645\u06cc\u200c\u06a9\u0646\u062f."
        self.assertIsNotNone(_validate_market_summary(summary, snap))

    def test_market_summary_rejects_number_without_metric(self):
        snap = {"change_24_candles_pct": 9.9, "atr_14_pct": 0.5}
        summary = "\u0642\u06cc\u0645\u062a \u062f\u0631 \u0627\u06cc\u0646 \u0628\u0627\u0632\u0647 \u0628\u0631\u0627\u0628\u0631 9\u066b9 \u062f\u0631\u0635\u062f \u0627\u0633\u062a \u0648 \u0634\u0631\u0627\u06cc\u0637 \u0628\u0627\u0632\u0627\u0631 \u0642\u0627\u0628\u0644 \u062a\u0648\u062c\u0647 \u0627\u0633\u062a."
        self.assertTrue(_validate_market_summary(summary, snap))


    def test_sanitizer_rejects_unverified_generic_report(self):
        article = "Bitcoin market outlook discusses a possible price decline."
        extraction = {
            "is_trade_disclosure": False,
            "is_whale_activity": False,
            "asset": "BTC",
            "direction": "down",
            "event_type": "market_move",
            "confidence": 90,
            "summary": "Bitcoin is falling",
        }
        result = _sanitize_trader_extraction(extraction, article, [])
        self.assertFalse(result["is_trade_disclosure"])
        self.assertFalse(result["is_whale_activity"])
        self.assertIsNone(result["asset"])
        self.assertEqual(result["direction"], "unknown")
        self.assertIsNone(result["entry_price"])
        self.assertEqual(result["event_type"], "public_report")
        self.assertIsNone(result["confidence"])

    def test_sanitizer_preserves_supported_trade(self):
        article = "Michael Saylor bought Bitcoin at $42,000 in a public disclosure."
        extraction = {
            "is_trade_disclosure": True,
            "is_whale_activity": False,
            "trader_name": "Michael Saylor",
            "asset": "Bitcoin",
            "direction": "buy",
            "entry_price": "$42,000",
            "exit_price": None,
            "event_type": "purchase",
            "confidence": 80,
            "evidence_quote": "bought Bitcoin at $42,000",
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Michael Saylor"]
        )
        self.assertTrue(result["is_trade_disclosure"])
        self.assertEqual(result["asset"], "Bitcoin")
        self.assertEqual(result["direction"], "buy")
        self.assertEqual(result["entry_price"], "$42,000")
        self.assertEqual(result["trader_name"], "Michael Saylor")

    def test_sanitizer_marks_closed_position_direction_unknown(self):
        article = "Michael Saylor closed his Bitcoin position at $45,000."
        extraction = {
            "is_trade_disclosure": True,
            "is_whale_activity": False,
            "trader_name": "Michael Saylor",
            "asset": "Bitcoin",
            "direction": "sell",
            "entry_price": None,
            "exit_price": "$45,000",
            "event_type": "position_closed",
            "confidence": 80,
            "evidence_quote": "closed his Bitcoin position at $45,000",
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Michael Saylor"]
        )
        self.assertTrue(result["is_trade_disclosure"])
        self.assertEqual(result["direction"], "unknown")
        self.assertEqual(result["event_type"], "position_closed")
        self.assertEqual(result["exit_price"], "$45,000")
        self.assertEqual(result["trader_name"], "Michael Saylor")

    def test_sanitizer_preserves_explicit_sale(self):
        article = "Michael Saylor sold Bitcoin at $45,000 in a public disclosure."
        extraction = {
            "is_trade_disclosure": True,
            "is_whale_activity": False,
            "trader_name": "Michael Saylor",
            "asset": "Bitcoin",
            "direction": "sell",
            "entry_price": None,
            "exit_price": "$45,000",
            "event_type": "sale",
            "confidence": 80,
            "evidence_quote": "sold Bitcoin at $45,000",
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Michael Saylor"]
        )
        self.assertTrue(result["is_trade_disclosure"])
        self.assertEqual(result["direction"], "sell")
        self.assertEqual(result["event_type"], "sale")
        self.assertEqual(result["exit_price"], "$45,000")

    def test_sanitizer_keeps_whale_activity_separate_from_trade(self):
        article = "A whale made a large transfer of Bitcoin to an exchange."
        extraction = {
            "is_trade_disclosure": False,
            "is_whale_activity": True,
            "asset": "Bitcoin",
            "direction": "outflow",
            "entry_price": None,
            "event_type": "large_transfer",
            "confidence": 75,
            "evidence_quote": "whale made a large transfer of Bitcoin",
        }
        result = _sanitize_trader_extraction(extraction, article, [])
        self.assertTrue(result["is_whale_activity"])
        self.assertFalse(result["is_trade_disclosure"])
        self.assertEqual(result["asset"], "Bitcoin")
        self.assertEqual(result["direction"], "unknown")
        self.assertIsNone(result["entry_price"])

    def test_sanitizer_rejects_unmatched_trader_name(self):
        article = "Michael Saylor commented on Bitcoin market conditions."
        extraction = {
            "is_trade_disclosure": False,
            "is_whale_activity": False,
            "trader_name": "Arthur Hayes",
            "summary": "Market commentary",
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Michael Saylor"]
        )
        self.assertIsNone(result["trader_name"])





    def test_sanitizer_rejects_vaneck_address_migration_as_whale_activity(self):
        article = (
            "VanEck says that the recent Bitcoin whale buying is not "
            "accumulation but address migration."
        )
        extraction = {
            "is_trade_disclosure": False,
            "is_whale_activity": True,
            "asset": "Bitcoin",
            "direction": "accumulation",
            "event_type": "address migration",
            "confidence": 100,
            "evidence_quote": article,
        }
        result = _sanitize_trader_extraction(extraction, article, [])
        self.assertFalse(result["is_whale_activity"])
        self.assertFalse(result["is_trade_disclosure"])
        self.assertIsNone(result["asset"])
        self.assertEqual(result["direction"], "unknown")
        self.assertEqual(result["event_type"], "public_report")
        self.assertIsNone(result["confidence"])

    def test_sanitizer_rejects_negated_whale_transfer_claim(self):
        article = "The report says no whale made a large transfer of Bitcoin."
        extraction = {
            "is_trade_disclosure": False,
            "is_whale_activity": True,
            "asset": "Bitcoin",
            "event_type": "large_transfer",
            "confidence": 90,
            "evidence_quote": article,
        }
        result = _sanitize_trader_extraction(extraction, article, [])
        self.assertFalse(result["is_whale_activity"])
        self.assertIsNone(result["asset"])


    def test_sanitizer_rejects_saylor_stock_decline_as_personal_trade(self):
        article = (
            "Kevin O'Leary Says Bitcoin Could Fall to $25,000. "
            "Today Michael Saylor's Strategy Is Down 4%."
        )
        extraction = {
            "is_trade_disclosure": True,
            "is_whale_activity": False,
            "trader_name": "Michael Saylor",
            "asset": "Bitcoin",
            "direction": "down",
            "event_type": "Strategy Down 4%",
            "confidence": 95,
            "evidence_quote": article,
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Michael Saylor"]
        )
        self.assertFalse(result["is_trade_disclosure"])
        self.assertIsNone(result["trader_name"])
        self.assertIsNone(result["asset"])
        self.assertEqual(result["direction"], "unknown")
        self.assertEqual(result["event_type"], "public_report")
        self.assertIsNone(result["confidence"])

    def test_sanitizer_rejects_cz_denial_as_personal_sale(self):
        article = (
            "Binance's Changpeng Zhao Calls $2B USD1 Stablecoin "
            "'Sold' Claims 'False News'."
        )
        extraction = {
            "is_trade_disclosure": True,
            "is_whale_activity": False,
            "trader_name": "Changpeng Zhao",
            "asset": "USD1 Stablecoin",
            "direction": "sold",
            "event_type": "sale",
            "confidence": 95,
            "evidence_quote": article,
        }
        result = _sanitize_trader_extraction(
            extraction, article, ["Changpeng Zhao", "CZ"]
        )
        self.assertFalse(result["is_trade_disclosure"])
        self.assertIsNone(result["trader_name"])
        self.assertIsNone(result["asset"])
        self.assertEqual(result["direction"], "unknown")
        self.assertEqual(result["event_type"], "public_report")
        self.assertIsNone(result["confidence"])


    def test_detect_market_swings_finds_confirmed_high_and_low(self):
        highs = [10, 11, 12, 15, 12, 11, 10, 11, 12]
        lows =  [8,  8,  8,  8,  8,  7,  8,  9, 10]
        candles = [
            {
                "timestamp": (datetime(2026, 12, 11, tzinfo=timezone.utc)
                              + timedelta(hours=i)).isoformat(),
                "open": (high + low) / 2,
                "high": high,
                "low": low,
                "close": (high + low) / 2,
            }
            for i, (high, low) in enumerate(zip(highs, lows))
        ]

        result = detect_market_swings(candles)
        self.assertEqual(
            [(item["type"], item["index"], item["price"]) for item in result],
            [("high", 3, 15.0), ("low", 5, 7.0)],
        )

    def test_detect_market_swings_ignores_unconfirmed_tail(self):
        candles = [
            {"high": 10 + i, "low": 5 + i, "timestamp": str(i)}
            for i in range(5)
        ]
        self.assertEqual(detect_market_swings(candles), [])

    def test_detect_market_swings_rejects_equal_high_or_low(self):
        highs = [10, 12, 15, 15, 12, 10, 11]
        lows = [8, 7, 5, 5, 7, 8, 9]
        candles = [
            {"high": high, "low": low}
            for high, low in zip(highs, lows)
        ]
        result = detect_market_swings(candles)
        self.assertEqual(result, [])

    def test_detect_market_swings_rejects_invalid_window(self):
        with self.assertRaises(ValueError):
            detect_market_swings([], left_bars=0)


    def test_classify_market_structure_identifies_higher_highs_and_lows(self):
        swings = [
            {"type": "high", "index": 2, "price": 110},
            {"type": "low", "index": 4, "price": 95},
            {"type": "high", "index": 6, "price": 115},
            {"type": "low", "index": 8, "price": 100},
        ]
        result = classify_market_structure(swings)
        self.assertEqual(
            [item["classification"] for item in result["swings"]],
            [None, None, "HH", "HL"],
        )
        self.assertEqual(result["trend"], "bullish")

    def test_classify_market_structure_identifies_lower_highs_and_lows(self):
        swings = [
            {"type": "high", "index": 1, "price": 120},
            {"type": "low", "index": 3, "price": 100},
            {"type": "high", "index": 5, "price": 115},
            {"type": "low", "index": 7, "price": 90},
        ]
        result = classify_market_structure(swings)
        self.assertEqual(
            [item["classification"] for item in result["swings"]],
            [None, None, "LH", "LL"],
        )
        self.assertEqual(result["trend"], "bearish")

    def test_classify_market_structure_marks_equal_levels_neutral(self):
        swings = [
            {"type": "high", "index": 1, "price": 110},
            {"type": "low", "index": 2, "price": 95},
            {"type": "high", "index": 3, "price": 110},
            {"type": "low", "index": 4, "price": 95},
        ]
        result = classify_market_structure(swings)
        self.assertEqual(
            [item["classification"] for item in result["swings"]],
            [None, None, "EH", "EL"],
        )
        self.assertEqual(result["trend"], "undetermined")

    def test_classify_market_structure_rejects_negative_index(self):
        with self.assertRaises(ValueError):
            classify_market_structure([
                {"type": "high", "index": -1, "price": 110},
            ])

    def test_detect_market_bos_finds_bullish_break(self):
        candles = [
            {"close": 105},
            {"close": 109},
            {"close": 111},
        ]
        swings = [{"type": "high", "index": 0, "confirmation_index": 0, "price": 110}]
        result = detect_market_bos(candles, swings)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["type"], "bullish_bos")
        self.assertEqual(result[0]["break_index"], 2)

    def test_detect_market_bos_finds_bearish_break(self):
        candles = [
            {"close": 100},
            {"close": 96},
            {"close": 94},
        ]
        swings = [{"type": "low", "index": 0, "confirmation_index": 0, "price": 95}]
        result = detect_market_bos(candles, swings)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["type"], "bearish_bos")
        self.assertEqual(result[0]["break_index"], 2)

    def test_detect_market_bos_ignores_wick_only_break(self):
        candles = [
            {"close": 105, "high": 106},
            {"close": 109, "high": 112},
            {"close": 109, "high": 110},
        ]
        swings = [{"type": "high", "index": 0, "confirmation_index": 0, "price": 110}]
        self.assertEqual(detect_market_bos(candles, swings), [])

    def test_detect_market_bos_records_level_only_once(self):
        candles = [
            {"close": 105},
            {"close": 111},
            {"close": 113},
            {"close": 115},
        ]
        swings = [{"type": "high", "index": 0, "confirmation_index": 0, "price": 110}]
        result = detect_market_bos(candles, swings)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["break_index"], 1)


    def test_detect_market_bos_ignores_break_before_swing_confirmation(self):
        candles = [
            {"close": 105},
            {"close": 111},
            {"close": 108},
            {"close": 109},
        ]
        swings = [{
            "type": "high",
            "index": 0,
            "confirmation_index": 2,
            "price": 110,
        }]
        self.assertEqual(detect_market_bos(candles, swings), [])


    def test_detect_market_choch_bullish_to_bearish(self):
        candles = [
            {"close": 105},
            {"close": 103},
            {"close": 98},
            {"close": 96},
        ]
        swings = [{
            "type": "low", "index": 0,
            "confirmation_index": 1, "price": 100,
        }]
        result = detect_market_choch(candles, swings, "bullish")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["type"], "bearish_choch")
        self.assertEqual(result[0]["break_index"], 2)

    def test_detect_market_choch_bearish_to_bullish(self):
        candles = [
            {"close": 95},
            {"close": 97},
            {"close": 102},
            {"close": 104},
        ]
        swings = [{
            "type": "high", "index": 0,
            "confirmation_index": 1, "price": 100,
        }]
        result = detect_market_choch(candles, swings, "bearish")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["type"], "bullish_choch")
        self.assertEqual(result[0]["break_index"], 2)

    def test_detect_market_choch_ignores_break_before_confirmation(self):
        candles = [
            {"close": 105},
            {"close": 98},
            {"close": 103},
        ]
        swings = [{
            "type": "low", "index": 0,
            "confirmation_index": 1, "price": 100,
        }]
        self.assertEqual(
            detect_market_choch(candles, swings, "bullish"),
            [],
        )

    def test_detect_market_choch_ignores_undetermined_trend(self):
        candles = [{"close": 95}, {"close": 90}]
        swings = [{
            "type": "low", "index": 0,
            "confirmation_index": 0, "price": 100,
        }]
        self.assertEqual(
            detect_market_choch(candles, swings, "undetermined"),
            [],
        )

    def test_classify_market_structure_rejects_invalid_swing(self):
        with self.assertRaises(ValueError):
            classify_market_structure([
                {"type": "high", "index": 2, "price": 110},
                {"type": "low", "index": 1, "price": 95},
            ])


class MarketIntelligenceCycleAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_market_ai_fingerprints_survive_consecutive_cycles(self):
        class FakeResponse:
            def __init__(self, params):
                self.params = params

            def raise_for_status(self):
                pass

            def json(self):
                return {"candles": [], "source": "unit-test"}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, params=None):
                return FakeResponse(params)

        original_bucket = mw._MARKET_AI_CACHE_BUCKET
        original_cache = mw._MARKET_AI_CACHE
        original_persisted = mw._MARKET_AI_PERSISTED
        original_status = dict(mw.STATUS)

        mw._MARKET_AI_CACHE_BUCKET = None
        mw._MARKET_AI_CACHE = {}
        mw._MARKET_AI_PERSISTED = set()
        mw.STATUS.pop("market_ai_last_attempt_bucket", None)

        def fake_candle_metrics(candles, timeframe, symbol):
            index = mw.TIMEFRAMES[symbol].index(timeframe) + 1
            return {
                "candle_timestamp": f"2026-12-19T12:{index:02d}:00+00:00",
                "change_1_candle_pct": index * 0.17,
                "change_24_candles_pct": index * 0.31,
                "range_24_candles_pct": index * 0.43,
                "atr_14_pct": index * 0.59,
                "volume_ratio_20": index * 0.73,
                "trend_20": "up",
            }

        async def fake_ollama(system, prompt, **kwargs):
            symbol = next(
                item for item in mw.SYMBOLS
                if f'"symbol": "{item}"' in prompt
            )
            return {
                "insights": [
                    {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "volatility_state": "normal",
                        "pattern": "unknown",
                        "confidence": None,
                    }
                    for timeframe in mw.TIMEFRAMES[symbol]
                ]
            }

        persist_mock = AsyncMock(return_value=True)
        ollama_mock = AsyncMock(side_effect=fake_ollama)

        try:
            with (
                patch.object(mw.httpx, "AsyncClient", FakeAsyncClient),
                patch.object(mw, "candle_metrics", side_effect=fake_candle_metrics),
                patch.object(mw, "_persist", new=persist_mock),
                patch.object(mw, "_ollama_json", new=ollama_mock),
            ):
                first = await mw.market_intelligence_cycle()
                second = await mw.market_intelligence_cycle()

            ai_records = [
                call.args[0]
                for call in persist_mock.await_args_list
                if call.args[0]["observation_type"] == "candle_ai_insight"
            ]

            self.assertEqual(first["snapshots"], 6)
            self.assertEqual(first["ai_stored"], 6)
            self.assertEqual(second["snapshots"], 6)
            self.assertEqual(second["ai_stored"], 0)
            self.assertEqual(len(ai_records), 6)
            for record in ai_records:
                data = record["data"]
                source_metrics = fake_candle_metrics(
                    [], data["timeframe"], data["symbol"]
                )
                self.assertIsNone(
                    mw._validate_market_summary(record["summary"], source_metrics)
                )
                self.assertNotEqual(
                    record["summary"], "Structured AI insight returned."
                )

            self.assertEqual(ollama_mock.await_count, 2)
            self.assertEqual(len(mw._MARKET_AI_PERSISTED), 6)

        finally:
            mw._MARKET_AI_CACHE_BUCKET = original_bucket
            mw._MARKET_AI_CACHE = original_cache
            mw._MARKET_AI_PERSISTED = original_persisted
            mw.STATUS.clear()
            mw.STATUS.update(original_status)


class PersistRetryAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def _run_persist(self, statuses):
        import httpx

        class FakeAsyncClient:
            calls = 0
            responses = list(statuses)

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def post(self, *args, **kwargs):
                type(self).calls += 1
                status = type(self).responses.pop(0)
                request = httpx.Request("POST", "https://example.test/observations")
                if status == 200:
                    return httpx.Response(
                        200, json={"stored": True}, request=request
                    )
                return httpx.Response(
                    status, text="test error", request=request
                )

        with (
            patch.object(mw, "TOKEN", "unit-test-token"),
            patch.object(mw.httpx, "AsyncClient", FakeAsyncClient),
            patch.object(mw.asyncio, "sleep", new_callable=AsyncMock) as sleep_mock,
        ):
            result = await mw._persist({"observation_type": "unit_test"})

        return result, FakeAsyncClient.calls, sleep_mock

    async def test_persist_retries_temporary_http_error_then_succeeds(self):
        result, calls, sleep_mock = await self._run_persist([503, 200])
        self.assertTrue(result)
        self.assertEqual(calls, 2)
        self.assertEqual(sleep_mock.await_count, 1)

    async def test_persist_does_not_retry_permanent_http_error(self):
        import httpx

        class FakeAsyncClient:
            calls = 0

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def post(self, *args, **kwargs):
                type(self).calls += 1
                request = httpx.Request("POST", "https://example.test/observations")
                return httpx.Response(403, text="forbidden", request=request)

        with (
            patch.object(mw, "TOKEN", "unit-test-token"),
            patch.object(mw.httpx, "AsyncClient", FakeAsyncClient),
            patch.object(mw.asyncio, "sleep", new_callable=AsyncMock) as sleep_mock,
        ):
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                await mw._persist({"observation_type": "unit_test"})

        self.assertEqual(FakeAsyncClient.calls, 1)
        sleep_mock.assert_not_awaited()

    async def test_persist_fails_after_three_temporary_http_errors(self):
        with self.assertRaisesRegex(RuntimeError, "failed after 3 attempts"):
            await self._run_persist([503, 503, 503])

    def test_agent_errors_use_existing_status_keys(self):
        original_status = dict(mw.STATUS)
        try:
            mw._set_agent_error("market_agent", "market test error")
            self.assertEqual(mw.STATUS["market_last_error"], "market test error")
            self.assertNotIn("market_agent_last_error", mw.STATUS)

            mw._clear_agent_error("market_agent")
            self.assertIsNone(mw.STATUS["market_last_error"])

            mw._set_agent_error("trader_agent", "trader test error")
            self.assertEqual(mw.STATUS["trader_last_error"], "trader test error")
            self.assertNotIn("trader_agent_last_error", mw.STATUS)

            mw._clear_agent_error("trader_agent")
            self.assertIsNone(mw.STATUS["trader_last_error"])
        finally:
            mw.STATUS.clear()
            mw.STATUS.update(original_status)


class TraderIntelligenceCycleAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_persist_is_retried_on_next_cycle(self):
        class FakeResponse:
            text = """<?xml version="1.0"?>
            <rss version="2.0"><channel><item>
              <title>Michael Saylor discusses bitcoin position</title>
              <link>https://example.com/story/retry-test</link>
              <description>Michael Saylor discusses his public bitcoin position.</description>
              <pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate>
            </item></channel></rss>"""

            def raise_for_status(self):
                pass

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url):
                return FakeResponse()

        had_seen = hasattr(mw.trader_intelligence_cycle, "_seen")
        original_seen = getattr(mw.trader_intelligence_cycle, "_seen", None)
        original_status = dict(mw.STATUS)

        persist_mock = AsyncMock(
            side_effect=[RuntimeError("temporary failure"), True]
        )
        ollama_mock = AsyncMock(return_value=None)

        try:
            if hasattr(mw.trader_intelligence_cycle, "_seen"):
                delattr(mw.trader_intelligence_cycle, "_seen")

            with (
                patch.object(mw, "RSS_URLS", ["https://example.com/feed.xml"]),
                patch.object(mw.httpx, "AsyncClient", FakeAsyncClient),
                patch.object(mw, "_persist", new=persist_mock),
                patch.object(mw, "_ollama_json", new=ollama_mock),
            ):
                first = await mw.trader_intelligence_cycle()
                second = await mw.trader_intelligence_cycle()

            self.assertEqual(first["articles_checked"], 1)
            self.assertEqual(second["articles_checked"], 1)
            self.assertEqual(first["stored"], 0)
            self.assertEqual(second["stored"], 1)
            self.assertEqual(persist_mock.await_count, 2)

        finally:
            if hasattr(mw.trader_intelligence_cycle, "_seen"):
                delattr(mw.trader_intelligence_cycle, "_seen")
            if had_seen:
                mw.trader_intelligence_cycle._seen = original_seen
            mw.STATUS.clear()
            mw.STATUS.update(original_status)



class ExecutionBookWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_cycle_collects_only_btc_and_eth_and_checks_read_only_policy(self):
        class FakeResponse:
            status_code = 200
            def __init__(self, symbol):
                self.symbol = symbol
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "symbol": self.symbol, "storage": "research_only",
                    "usable_for_execution_decision": False,
                    "stored": True, "observed_at": "2026-12-25T10:00:00+00:00",
                    "bid_levels": 50, "ask_levels": 50,
                }

        class FakeClient:
            def __init__(self, *args, **kwargs):
                self.calls = []
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, params, headers):
                self.calls.append((url, params, headers))
                return FakeResponse(params["symbol"])

        fake = FakeClient()
        with patch.object(mw, "TOKEN", "test-worker-token"), \
             patch.object(mw, "API_BASE", "https://api.example"), \
             patch.object(mw.httpx, "AsyncClient", return_value=fake):
            result = await mw.execution_book_collection_cycle()

        self.assertEqual([call[1]["symbol"] for call in fake.calls], ["BTCUSD", "ETHUSD"])
        self.assertTrue(all(call[2]["X-Research-Token"] == "test-worker-token" for call in fake.calls))
        self.assertEqual(result["mode"], "read_only_shadow_collection")
        self.assertFalse(result["usable_for_execution_decision"])
        self.assertEqual(len(result["snapshots"]), 2)

    async def test_cycle_rejects_any_response_claiming_trading_eligibility(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {"symbol": "BTCUSD", "storage": "research_only",
                        "usable_for_execution_decision": True}
        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                return FakeResponse()
        with patch.object(mw, "TOKEN", "test-worker-token"), \
             patch.object(mw, "API_BASE", "https://api.example"), \
             patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
            with self.assertRaisesRegex(RuntimeError, "read-only execution policy"):
                await mw.execution_book_collection_cycle()


if __name__ == "__main__":
    unittest.main()


class OwnerContextWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_cache = (mw._OWNER_CONTEXT_CACHE, mw._OWNER_CONTEXT_CACHE_AT)
        mw._OWNER_CONTEXT_CACHE = ""
        mw._OWNER_CONTEXT_CACHE_AT = -1_000_000_000.0

    async def asyncTearDown(self):
        mw._OWNER_CONTEXT_CACHE, mw._OWNER_CONTEXT_CACHE_AT = self.old_cache

    async def test_private_owner_context_is_loaded_with_worker_token_and_cached(self):
        response = unittest.mock.Mock()
        response.json.return_value = {
            "items": [
                {"category": "instruction", "title": "Safety",
                 "content": "Live trading stays disabled."}
            ]
        }
        response.raise_for_status = unittest.mock.Mock()

        client = unittest.mock.Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.get = AsyncMock(return_value=response)

        with patch.object(mw, "TOKEN", "worker-secret"), \
             patch.object(mw, "API_BASE", "https://api.example.test"), \
             patch.object(mw.httpx, "AsyncClient", return_value=client) as async_client_factory:
            first = await mw._load_owner_context()
            second = await mw._load_owner_context()

        self.assertIn("Live trading stays disabled.", first)
        self.assertEqual(first, second)
        client.get.assert_awaited_once()
        self.assertIs(async_client_factory.call_args.kwargs["trust_env"], True)
        self.assertEqual(
            client.get.await_args.kwargs["headers"]["X-Research-Token"],
            "worker-secret",
        )

    async def test_owner_context_failure_keeps_previous_cache(self):
        mw._OWNER_CONTEXT_CACHE = "- [instruction] Safety: Live trading stays disabled."
        mw._OWNER_CONTEXT_CACHE_AT = -1_000_000_000.0

        with patch.object(mw, "TOKEN", "worker-secret"), \
             patch.object(mw, "API_BASE", "https://api.example.test"), \
             patch.object(mw.httpx, "AsyncClient", side_effect=RuntimeError("offline")):
            context = await mw._load_owner_context()

        self.assertIn("Live trading stays disabled.", context)
        self.assertIn("owner_context_last_error", mw.STATUS)


class AutonomousResearchWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_cycle_reports_symbol_timeframe_and_api_detail_for_422(self):
        class FakeResponse:
            status_code = 422
            text = '{"detail":"latest candle is stale"}'
            def raise_for_status(self):
                request = mw.httpx.Request(
                    "POST", "https://api.example.test/api/research/autonomous"
                )
                response = mw.httpx.Response(
                    422, request=request, text=self.text
                )
                raise mw.httpx.HTTPStatusError(
                    "Unprocessable Entity", request=request, response=response
                )

        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, json, headers):
                return FakeResponse()

        with patch.object(mw, "TOKEN", "worker-test-token"), \
             patch.object(mw, "API_BASE", "https://api.example.test"), \
             patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
            with self.assertRaisesRegex(
                RuntimeError,
                r"BTCUSD/1h.*HTTP 422.*latest candle is stale",
            ):
                await mw.autonomous_research_cycle()


    async def test_cycle_checks_six_market_timeframes_and_persists_research_only(self):
        class FakeResponse:
            status_code = 200
            def __init__(self, payload):
                self.payload = payload
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        class FakeClient:
            def __init__(self, *args, **kwargs):
                self.calls = []
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, json, headers):
                self.calls.append((url, json, headers))
                return FakeResponse({
                    "symbol": json["symbol"], "interval": json["interval"],
                    "regime": {"regime": "ranging"},
                    "decision": "wait", "status": "no_training_candidate_passed",
                    "research_only": True, "live_trading": False,
                    "paper_trade_created": False, "active_strategy_changed": False,
                    "historical_candle_count": 512, "holdout_result": None,
                    "dataset_fingerprint": "a" * 64,
                    "latest_candle_timestamp": "2026-12-26T10:00:00+00:00",
                    "engine": "HAMRAH-AUTONOMOUS-REGIME-RESEARCH-v1",
                    "acceptance_policy": {
                        "minimum_training_trades": 100,
                        "minimum_holdout_trades": 10,
                        "requires_positive_net_return": True,
                        "requires_profit_factor_gt_one": True,
                        "requires_drawdown_at_or_below_pct": 25.0,
                        "requires_outperformance_vs_buy_and_hold": True,
                    },
                })

        fake = FakeClient()
        persist = AsyncMock(side_effect=[True, False, True, False, True, False])
        original_status = dict(mw.STATUS)
        with patch.object(mw, "TOKEN", "worker-test-token"):
            with patch.object(mw, "API_BASE", "https://api.example.test"):
                with patch.object(mw.httpx, "AsyncClient", return_value=fake):
                    with patch.object(mw, "_persist", new=persist):
                        result = await mw.autonomous_research_cycle()

        self.assertEqual(len(fake.calls), 6)
        self.assertEqual(persist.await_count, 6)
        self.assertTrue(all(call[2]["X-Research-Token"] == "worker-test-token" for call in fake.calls))
        self.assertEqual(result["markets_checked"], 6)
        self.assertEqual(result["stored"], 3)
        self.assertEqual(
            [item["stored"] for item in result["results"]],
            [True, False, True, False, True, False],
        )
        self.assertEqual(
            [item["storage_status"] for item in result["results"]],
            ["newly_stored", "already_present"] * 3,
        )
        self.assertTrue(result["research_only"])
        self.assertFalse(result["live_trading"])
        self.assertEqual(mw.STATUS["autonomous_research_agent"], "active")
        for call in persist.await_args_list:
            self.assertEqual(call.args[0]["observation_type"], "autonomous_research_result")
            self.assertFalse(call.args[0]["data"]["paper_trade_created"])
            self.assertEqual(call.args[0]["data"]["evaluation_identity_version"], "v2")
        mw.STATUS.clear()
        mw.STATUS.update(original_status)

    async def test_cycle_rejects_missing_or_invalid_dataset_identity(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "regime": {"regime": "ranging"},
                    "decision": "wait",
                    "research_only": True,
                    "live_trading": False,
                    "paper_trade_created": False,
                    "active_strategy_changed": False,
                    "dataset_fingerprint": "invalid",
                    "latest_candle_timestamp": "2026-12-26T10:00:00+00:00",
                }

        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                return FakeResponse()

        persist = AsyncMock()
        with patch.object(mw, "TOKEN", "worker-test-token"):
            with patch.object(mw, "API_BASE", "https://api.example.test"):
                with patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
                    with patch.object(mw, "_persist", new=persist):
                        with self.assertRaisesRegex(RuntimeError, "invalid dataset identity"):
                            await mw.autonomous_research_cycle()
        persist.assert_not_awaited()


    async def test_cycle_rejects_response_that_claims_trade_execution(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "regime": {"regime": "ranging"}, "decision": "wait",
                    "research_only": True, "live_trading": False,
                    "paper_trade_created": True, "active_strategy_changed": False,
                }
        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                return FakeResponse()
        with patch.object(mw, "TOKEN", "worker-test-token"):
            with patch.object(mw, "API_BASE", "https://api.example.test"):
                with patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
                    with self.assertRaisesRegex(RuntimeError, "research-only policy"):
                        await mw.autonomous_research_cycle()



class HistoricalBackfillWatcherTests(unittest.IsolatedAsyncioTestCase):
    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self.payload = payload
            self.status_code = status_code
        def raise_for_status(self):
            if self.status_code >= 400:
                request = mw.httpx.Request("POST", "https://api.example.test/api/research/history/backfill/next")
                response = mw.httpx.Response(self.status_code, request=request, text="provider unavailable")
                raise mw.httpx.HTTPStatusError("HTTP error", request=request, response=response)
        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, response):
            self.response = response
            self.calls = []
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, headers):
            self.calls.append((url, headers))
            return self.response

    async def _run(self, payload, status_code=200):
        fake = self.FakeClient(self.FakeResponse(payload, status_code))
        with patch.object(mw, "TOKEN", "worker-backfill-test-token"), \
             patch.object(mw, "API_BASE", "https://api.example.test"), \
             patch.object(mw.httpx, "AsyncClient", return_value=fake):
            result = await mw.historical_backfill_cycle()
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][0], "https://api.example.test/api/research/history/backfill/next")
        self.assertEqual(fake.calls[0][1], {"X-Research-Token": "worker-backfill-test-token"})
        return result

    async def test_cycle_processes_one_fixed_scope_segment_and_is_research_only(self):
        result = await self._run({
            "status": "pending", "symbol": "BTCUSD", "interval": "1h",
            "segment_index": 2, "segments_completed": 3, "segments_total": 20,
            "requested_days": 90, "end_days_ago": 180,
            "stored_by_interval": {"1h": 2160},
            "oldest": "2026-06-29T00:00:00+00:00", "newest": "2026-09-26T23:00:00+00:00",
            "research_only": True, "live_trading": False,
        })
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["segment_index"], 2)
        self.assertTrue(result["research_only"])
        self.assertFalse(result["live_trading"])
        self.assertFalse(result["orders_created"])
        self.assertEqual(mw.STATUS["historical_backfill_agent"], "active")

    async def test_last_segment_of_one_pair_can_complete_while_other_pairs_remain(self):
        result = await self._run({
            "status": "completed", "symbol": "BTCUSD", "interval": "1d",
            "segment_index": 19, "segments_completed": 20, "segments_total": 20,
            "requested_days": 90, "end_days_ago": 1710,
            "stored_by_interval": {"1d": 90},
            "oldest": "2022-01-01T00:00:00+00:00", "newest": "2022-03-31T00:00:00+00:00",
            "research_only": True, "live_trading": False,
        })
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["symbol"], "BTCUSD")
        self.assertEqual(result["segment_index"], 19)
        self.assertEqual(mw.STATUS["historical_backfill_agent"], "active")

    async def test_completed_queue_is_a_normal_terminal_result(self):
        result = await self._run({"status": "completed", "research_only": True, "live_trading": False})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["segments_remaining"], 0)
        self.assertEqual(mw.STATUS["historical_backfill_agent"], "completed")

    async def test_rejects_unsafe_policy_and_out_of_scope_response(self):
        with self.assertRaisesRegex(RuntimeError, "research-only policy"):
            await self._run({"status": "completed", "research_only": True, "live_trading": True})
        with self.assertRaisesRegex(RuntimeError, "outside the fixed allowlist"):
            await self._run({
                "status": "pending", "symbol": "SOLUSD", "interval": "1h",
                "segment_index": 0, "segments_completed": 1, "segments_total": 20,
                "requested_days": 90, "end_days_ago": 0,
                "research_only": True, "live_trading": False,
            })

    async def test_http_error_is_propagated_for_retry_by_agent_loop(self):
        fake = self.FakeClient(self.FakeResponse({}, status_code=503))
        with patch.object(mw, "TOKEN", "worker-backfill-test-token"), \
             patch.object(mw, "API_BASE", "https://api.example.test"), \
             patch.object(mw.httpx, "AsyncClient", return_value=fake):
            with self.assertRaises(mw.httpx.HTTPStatusError):
                await mw.historical_backfill_cycle()
        self.assertEqual(len(fake.calls), 1)


class PaperDecisionWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_cycle_persists_owner_approval_proposal_without_opening_trade(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "action": "awaiting_owner_approval",
                    "selected": {"scan_symbol": "BTCUSD", "signal": "long",
                                 "tradable": True, "size": 0.01},
                    "scan": {"selection": {"mode": "ollama_ai"}},
                    "message": "Owner approval required.",
                }
        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                return FakeResponse()

        persist = AsyncMock(return_value=True)
        original_status = dict(mw.STATUS)
        with patch.object(mw, "TOKEN", "worker-test-token"):
            with patch.object(mw, "API_BASE", "https://api.example.test"):
                with patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
                    with patch.object(mw, "_persist", new=persist):
                        result = await mw.paper_decision_cycle()

        self.assertEqual(result["action"], "awaiting_owner_approval")
        self.assertTrue(result["owner_approval_required"])
        self.assertFalse(result["paper_trade_created"])
        self.assertFalse(result["live_trading"])
        self.assertEqual(persist.await_count, 1)
        record = persist.await_args.args[0]
        self.assertEqual(record["observation_type"], "paper_decision_proposal")
        self.assertTrue(record["data"]["owner_approval_required"])
        self.assertFalse(record["data"]["paper_trade_created"])
        mw.STATUS.clear()
        mw.STATUS.update(original_status)

    async def test_cycle_rejects_unknown_or_unsafe_action(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {"action": "open_trade", "paper_trade_created": True}
        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, *args, **kwargs):
                return FakeResponse()
        with patch.object(mw, "TOKEN", "worker-test-token"):
            with patch.object(mw, "API_BASE", "https://api.example.test"):
                with patch.object(mw.httpx, "AsyncClient", return_value=FakeClient()):
                    with self.assertRaisesRegex(RuntimeError, "unknown or unsafe action"):
                        await mw.paper_decision_cycle()


class TraderRSSRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_429_honors_retry_after_and_skips_feed_during_cooldown(self):
        requests = []

        class FakeResponse:
            status_code = 429
            headers = {"Retry-After": "120"}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, url):
                requests.append(url)
                return FakeResponse()

        feed = "https://news.example.test/rss"
        old_cooldowns = dict(mw._RSS_FEED_COOLDOWNS)
        old_failures = dict(mw._RSS_FEED_FAILURES)
        old_status = dict(mw.STATUS)
        try:
            mw._RSS_FEED_COOLDOWNS.clear()
            mw._RSS_FEED_FAILURES.clear()
            with patch.object(mw, "RSS_URLS", [feed]), \
                 patch.object(mw.httpx, "AsyncClient", FakeClient):
                first = await mw.trader_intelligence_cycle()
                second = await mw.trader_intelligence_cycle()

            self.assertEqual(requests, [feed])
            self.assertEqual(first["feeds_skipped"], 0)
            self.assertEqual(second["feeds_skipped"], 1)
            self.assertEqual(mw._RSS_FEED_FAILURES[feed], 1)
            self.assertGreaterEqual(
                mw._RSS_FEED_COOLDOWNS[feed] - time.monotonic(), 119
            )
            self.assertIn("HTTP 429", mw.STATUS["trader_last_error"])
        finally:
            mw._RSS_FEED_COOLDOWNS.clear()
            mw._RSS_FEED_COOLDOWNS.update(old_cooldowns)
            mw._RSS_FEED_FAILURES.clear()
            mw._RSS_FEED_FAILURES.update(old_failures)
            mw.STATUS.clear()
            mw.STATUS.update(old_status)

    async def test_backoff_increases_and_is_capped_without_retry_after(self):
        feed = "https://news.example.test/rss"
        class FakeResponse:
            headers = {}
        old_failures = dict(mw._RSS_FEED_FAILURES)
        try:
            mw._RSS_FEED_FAILURES.pop(feed, None)
            with patch.object(mw, "RSS_429_BACKOFF_BASE_SECONDS", 60), \
                 patch.object(mw, "RSS_429_BACKOFF_MAX_SECONDS", 180):
                first = mw._rss_rate_limit_delay(FakeResponse(), feed)
                second = mw._rss_rate_limit_delay(FakeResponse(), feed)
                third = mw._rss_rate_limit_delay(FakeResponse(), feed)
                fourth = mw._rss_rate_limit_delay(FakeResponse(), feed)
            self.assertEqual([first, second, third, fourth], [60, 120, 180, 180])
        finally:
            mw._RSS_FEED_FAILURES.clear()
            mw._RSS_FEED_FAILURES.update(old_failures)
