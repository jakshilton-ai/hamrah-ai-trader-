import unittest
from unittest.mock import patch

from autonomous_research import classify_market_regime, run_autonomous_ema_research


def sample_candles(count=300):
    rows = []
    price = 100.0
    for index in range(count):
        price += 0.08 + (0.7 if index % 9 == 0 else -0.25)
        rows.append({
            "timestamp": f"2026-01-{1 + index // 24:02d}T{index % 24:02d}:00:00+00:00",
            "open": price - 0.1, "high": price + 1.0,
            "low": price - 1.0, "close": price,
            "volume": 1000 + (index % 7) * 10,
        })
    return rows


class AutonomousResearchTests(unittest.TestCase):
    def test_regime_uses_trailing_candles_and_returns_market_context(self):
        result = classify_market_regime(sample_candles())
        self.assertIn(result["regime"], ("high_volatility", "trending_up", "trending_down", "ranging"))
        self.assertTrue(result["uses_only_closed_trailing_candles"])
        self.assertIsNotNone(result["atr_14_pct"])
        self.assertIsNotNone(result["change_24_candles_pct"])

    def test_candidate_selection_uses_training_segment_and_one_untouched_holdout(self):
        candles = sample_candles(400)
        training_calls = []

        def fake_walk_forward(rows, **kwargs):
            training_calls.append(len(rows))
            return {"metrics": {
                "trade_count": 8, "net_return_pct": 6.0,
                "max_drawdown_pct": 5.0, "profit_factor": 1.6,
            }}

        def fake_holdout(rows, **kwargs):
            self.assertEqual(len(rows), 400)
            self.assertAlmostEqual(kwargs["test_fraction"], 0.30)
            return {
                "metrics": {
                    "trade_count": 4, "net_return_pct": 3.0,
                    "max_drawdown_pct": 7.0, "profit_factor": 1.4,
                },
                "benchmark": {"net_return_pct": 1.0},
                "comparison": {"strategy_minus_buy_hold_pct_points": 2.0, "outperformed_buy_and_hold": True},
                "evaluation": {"parameter_fitting": False},
            }

        with patch("autonomous_research.run_ema_walk_forward_backtest", side_effect=fake_walk_forward), \
             patch("autonomous_research.run_ema_holdout_backtest", side_effect=fake_holdout):
            result = run_autonomous_ema_research(
                candles, symbol="BTCUSD", interval="1h",
                minimum_training_trades=5, minimum_holdout_trades=3,
            )

        self.assertTrue(training_calls)
        self.assertTrue(all(length == 280 for length in training_calls))
        self.assertEqual(result["status"], "research_candidate_passed")
        self.assertFalse(result["training"]["parameter_selection_uses_holdout"])
        self.assertTrue(result["holdout"]["untouched_until_candidate_selection"])
        self.assertFalse(result["active_strategy_changed"])
        self.assertFalse(result["paper_trade_created"])
        self.assertFalse(result["live_trading"])

    def test_default_training_gate_requires_at_least_100_walk_forward_trades(self):
        candles = sample_candles(400)
        with patch("autonomous_research.run_ema_walk_forward_backtest", return_value={
            "metrics": {
                "trade_count": 99, "net_return_pct": 6.0,
                "max_drawdown_pct": 5.0, "profit_factor": 1.6,
                "minimum_trade_sample_met": False,
            }
        }), patch("autonomous_research.run_ema_holdout_backtest") as holdout:
            result = run_autonomous_ema_research(candles, symbol="BTCUSD", interval="1h")
        self.assertEqual(result["acceptance_policy"]["minimum_training_trades"], 100)
        self.assertEqual(result["status"], "no_training_candidate_passed")
        holdout.assert_not_called()

    def test_holdout_requires_minimum_sample_and_buy_hold_outperformance(self):
        candles = sample_candles(400)
        training = {"metrics": {
            "trade_count": 100, "net_return_pct": 6.0,
            "max_drawdown_pct": 5.0, "profit_factor": 1.6,
        }}
        weak_holdout = {
            "metrics": {
                "trade_count": 9, "net_return_pct": 3.0,
                "max_drawdown_pct": 7.0, "profit_factor": 1.4,
            },
            "benchmark": {"net_return_pct": 1.0},
            "comparison": {"outperformed_buy_and_hold": True},
            "evaluation": {"parameter_fitting": False},
        }
        with patch("autonomous_research.run_ema_walk_forward_backtest", return_value=training):
            with patch("autonomous_research.run_ema_holdout_backtest", return_value=weak_holdout):
                result = run_autonomous_ema_research(candles, symbol="BTCUSD", interval="1h")
        self.assertFalse(result["holdout_result"]["gates"]["minimum_trade_count_met"])
        self.assertEqual(result["status"], "rejected_on_untouched_holdout")

        underperforming = {
            **weak_holdout,
            "metrics": {**weak_holdout["metrics"], "trade_count": 10},
            "comparison": {"outperformed_buy_and_hold": False},
        }
        with patch("autonomous_research.run_ema_walk_forward_backtest", return_value=training):
            with patch("autonomous_research.run_ema_holdout_backtest", return_value=underperforming):
                result = run_autonomous_ema_research(candles, symbol="BTCUSD", interval="1h")
        self.assertTrue(result["holdout_result"]["gates"]["minimum_trade_count_met"])
        self.assertFalse(result["holdout_result"]["gates"]["outperformed_buy_and_hold"])
        self.assertEqual(result["status"], "rejected_on_untouched_holdout")

    def test_no_training_candidate_fails_closed_without_holdout(self):
        candles = sample_candles(400)
        with patch("autonomous_research.run_ema_walk_forward_backtest", return_value={
            "metrics": {
                "trade_count": 2, "net_return_pct": -1.0,
                "max_drawdown_pct": 4.0, "profit_factor": 0.5,
            }
        }), patch("autonomous_research.run_ema_holdout_backtest") as holdout:
            result = run_autonomous_ema_research(candles, symbol="ETHUSD", interval="4h")
        self.assertEqual(result["status"], "no_training_candidate_passed")
        self.assertEqual(result["decision"], "wait")
        self.assertIsNone(result["selected_candidate"])
        holdout.assert_not_called()

    def test_rejects_insufficient_history(self):
        with self.assertRaises(ValueError):
            run_autonomous_ema_research(sample_candles(200), symbol="BTCUSD", interval="1h")


if __name__ == "__main__":
    unittest.main()
