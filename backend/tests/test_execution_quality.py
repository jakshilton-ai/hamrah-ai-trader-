import unittest
from datetime import datetime, timezone

from execution_quality import assess_execution_quality


class ExecutionQualityTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.observed = datetime.fromtimestamp(self.now - 2, timezone.utc).isoformat()
        self.bids = [[99.0, 10.0], [98.0, 20.0], [97.0, 30.0]]
        self.asks = [[101.0, 10.0], [102.0, 20.0], [103.0, 30.0]]

    def assess(self, **overrides):
        args = dict(
            symbol="BTCUSD", observed_at=self.observed,
            bids=self.bids, asks=self.asks, now_epoch=self.now,
            notionals=[500.0], fee_bps_per_side=5.0, depth_band_bps=250.0,
        )
        args.update(overrides)
        return assess_execution_quality(**args)

    def test_valid_snapshot_reports_spread_depth_and_cost(self):
        result = self.assess()
        self.assertEqual(result["status"], "measured")
        self.assertFalse(result["usable_for_execution_decision"])
        self.assertAlmostEqual(result["spread_bps"], 200.0)
        self.assertGreater(result["bid_depth_quote"], 0)
        self.assertGreater(result["ask_depth_quote"], 0)
        self.assertIsNotNone(result["depth_imbalance"])
        self.assertIsNotNone(result["estimates"][0]["buy"])
        self.assertIsNotNone(result["estimates"][0]["sell"])
        self.assertGreaterEqual(result["estimates"][0]["buy"]["slippage_bps"], 0)

    def test_snapshot_staleness_blocks(self):
        result = self.assess(max_age_seconds=1)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("stale_order_book_snapshot", result["reasons"])

    def test_insufficient_depth_blocks_requested_size(self):
        result = self.assess(notionals=[1_000_000.0])
        self.assertEqual(result["status"], "blocked")
        self.assertIn("insufficient_visible_depth_for_requested_notional", result["reasons"])
        self.assertIsNone(result["estimates"][0]["buy"])

    def test_crossed_book_rejected(self):
        with self.assertRaises(ValueError):
            self.assess(bids=[[102, 1]], asks=[[101, 1]])

    def test_unsorted_or_nonpositive_levels_rejected(self):
        with self.assertRaises(ValueError):
            self.assess(bids=[[98, 1], [99, 1]])
        with self.assertRaises(ValueError):
            self.assess(asks=[[101, 0]])

    def test_invalid_timestamp_and_boolean_notional_rejected(self):
        with self.assertRaises(ValueError):
            self.assess(observed_at="2026-01-01T00:00:00")
        with self.assertRaises(ValueError):
            self.assess(notionals=[True])

    def test_funding_is_reported_but_not_assumed_in_immediate_cost(self):
        result = self.assess(funding_bps_per_8h=-1.25)
        self.assertEqual(result["funding_bps_per_8h"], -1.25)
        self.assertFalse(result["funding_included_in_execution_cost"])


if __name__ == "__main__":
    unittest.main()
