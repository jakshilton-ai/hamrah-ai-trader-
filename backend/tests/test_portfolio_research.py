import unittest
from datetime import datetime, timedelta, timezone

from portfolio_research import simulate_single_slot_portfolio


class PortfolioResearchTests(unittest.TestCase):
    def candles(self, count=8):
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        return [
            {"timestamp": (start + timedelta(days=i)).isoformat(),
             "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0 + i}
            for i in range(count)
        ]

    def test_single_slot_skips_overlapping_asset_trades_and_marks_drawdown(self):
        rows = self.candles()
        trades = {
            "BTCUSD": [{"side": "long", "entry_index": 1, "exit_index": 4,
                        "entry_price": 101.0, "exit_price": 104.0,
                        "net_return_pct": 2.9703}],
            "ETHUSD": [{"side": "long", "entry_index": 2, "exit_index": 5,
                        "entry_price": 102.0, "exit_price": 105.0,
                        "net_return_pct": 2.9412}],
        }
        result = simulate_single_slot_portfolio(
            {"BTCUSD": rows, "ETHUSD": rows}, trades,
            fee_bps=10, slippage_bps=5, short_financing_bps_per_day=2,
        )
        self.assertEqual(result["trade_count"], 1)
        self.assertEqual(result["overlap_skipped_trades"], 1)
        self.assertEqual(result["accepted_trades"][0]["symbol"], "BTCUSD")
        self.assertGreater(result["net_return_pct"], 0)
        self.assertGreaterEqual(result["max_drawdown_pct"], 0)

    def test_same_time_tie_break_order_changes_selected_asset(self):
        rows = self.candles()
        trades = {
            "BTCUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 1.0}],
            "ETHUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 3.0}],
        }
        histories = {"BTCUSD": rows, "ETHUSD": rows}
        btc_first = simulate_single_slot_portfolio(
            histories, trades, tie_break_order=["BTCUSD", "ETHUSD"])
        eth_first = simulate_single_slot_portfolio(
            histories, trades, tie_break_order=["ETHUSD", "BTCUSD"])
        self.assertEqual(btc_first["accepted_trades"][0]["symbol"], "BTCUSD")
        self.assertEqual(eth_first["accepted_trades"][0]["symbol"], "ETHUSD")
        self.assertNotEqual(btc_first["net_return_pct"], eth_first["net_return_pct"])

    def test_signal_strength_policy_selects_strongest_causal_signal(self):
        rows = self.candles()
        trades = {
            "BTCUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 1.0, "signal_strength_atr": 0.8}],
            "ETHUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 3.0, "signal_strength_atr": 1.4}],
        }
        result = simulate_single_slot_portfolio(
            {"BTCUSD": rows, "ETHUSD": rows}, trades,
            tie_break_order=["BTCUSD", "ETHUSD"],
            selection_policy="signal_strength",
        )
        self.assertEqual(result["accepted_trades"][0]["symbol"], "ETHUSD")
        self.assertEqual(result["assumptions"]["selection_policy"], "signal_strength")

    def test_signal_strength_policy_falls_back_to_symbol_priority_when_missing(self):
        rows = self.candles()
        trades = {
            "BTCUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 1.0}],
            "ETHUSD": [{"side": "long", "entry_index": 1, "exit_index": 3,
                        "entry_price": 101.0, "exit_price": 103.0,
                        "net_return_pct": 3.0}],
        }
        result = simulate_single_slot_portfolio(
            {"BTCUSD": rows, "ETHUSD": rows}, trades,
            tie_break_order=["BTCUSD", "ETHUSD"],
            selection_policy="signal_strength",
        )
        self.assertEqual(result["accepted_trades"][0]["symbol"], "BTCUSD")

    def test_tie_break_order_must_be_exact_permutation(self):
        rows = self.candles()
        with self.assertRaises(ValueError):
            simulate_single_slot_portfolio(
                {"BTCUSD": rows, "ETHUSD": rows}, {},
                tie_break_order=["BTCUSD"],
            )

    def test_short_financing_is_charged_and_reported(self):
        rows = self.candles()
        result = simulate_single_slot_portfolio(
            {"BTCUSD": rows},
            {"BTCUSD": [{"side": "short", "entry_index": 1, "exit_index": 4,
                         "entry_price": 101.0, "exit_price": 104.0,
                         "net_return_pct": -2.9703}]},
            short_financing_bps_per_day=2,
        )
        self.assertAlmostEqual(result["short_financing_cost_pct_points"], 0.06, places=4)
        self.assertLess(result["net_return_pct"], -2.9703)


    def test_simulation_stops_after_equity_is_wiped_out(self):
        rows = self.candles()
        trades = {"BTCUSD": [
            {"side": "short", "entry_index": 1, "exit_index": 2,
             "entry_price": 101.0, "exit_price": 102.0, "net_return_pct": -120.0},
            {"side": "long", "entry_index": 3, "exit_index": 4,
             "entry_price": 103.0, "exit_price": 104.0, "net_return_pct": 5.0},
        ]}
        result = simulate_single_slot_portfolio({"BTCUSD": rows}, trades)
        self.assertTrue(result["bankrupt"])
        self.assertEqual(result["net_return_pct"], -100.0)
        self.assertEqual(result["max_drawdown_pct"], 100.0)
        self.assertEqual(result["trade_count"], 1)

    def test_invalid_trade_interval_is_rejected(self):
        rows = self.candles()
        with self.assertRaises(ValueError):
            simulate_single_slot_portfolio(
                {"BTCUSD": rows},
                {"BTCUSD": [{"side": "long", "entry_index": 3, "exit_index": 3,
                             "entry_price": 100, "net_return_pct": 1}]},
            )


if __name__ == "__main__":
    unittest.main()
