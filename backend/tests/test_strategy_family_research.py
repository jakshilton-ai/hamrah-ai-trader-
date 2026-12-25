import unittest
from math import sin
from strategy_family_backtest import run_fixed_rule_backtest, run_walk_forward


class StrategyFamilyResearchTests(unittest.TestCase):
    def candles(self, count=500):
        rows = []
        previous = 100.0
        for i in range(count):
            close = 100.0 + 0.018 * i + 4.0 * sin(i / 7.0) + 1.2 * sin(i / 2.9)
            opened = previous
            rows.append({
                "timestamp": f"candle-{i}",
                "open": opened,
                "high": max(opened, close) + 0.6,
                "low": min(opened, close) - 0.6,
                "close": close,
                "volume": 1.0,
            })
            previous = close
        return rows

    def test_fixed_rule_strategies_only_record_positive_duration_trades(self):
        rows = self.candles()
        for strategy in ("donchian_breakout", "bollinger_mean_reversion"):
            result = run_fixed_rule_backtest(
                rows, strategy=strategy, evaluation_start=200,
                evaluation_end=len(rows), max_hold_bars=24,
            )
            self.assertTrue(result["trades"])
            self.assertTrue(all(t["exit_index"] > t["entry_index"] for t in result["trades"]))
            self.assertTrue(all(t["bars_held"] >= 1 for t in result["trades"]))

    def test_future_candles_after_evaluation_window_do_not_change_trades(self):
        rows = self.candles()
        future = self.candles(700)[500:]
        for strategy in ("donchian_breakout", "bollinger_mean_reversion"):
            kwargs = dict(
                strategy=strategy, evaluation_start=200,
                evaluation_end=500, max_hold_bars=24,
            )
            original = run_fixed_rule_backtest(rows, **kwargs)
            extended = run_fixed_rule_backtest(rows + future, **kwargs)
            self.assertEqual(original["trades"], extended["trades"])

    def test_walk_forward_uses_four_disjoint_oos_folds(self):
        result = run_walk_forward(
            self.candles(), strategy="donchian_breakout",
            folds=4, initial_train_fraction=0.40,
        )
        self.assertEqual(len(result["folds"]), 4)
        self.assertEqual(result["metrics"]["trade_count"], len(result["trades"]))
        self.assertTrue(all(f["out_of_sample_candles"] > 0 for f in result["folds"]))

    def test_rejects_unknown_strategy_and_invalid_cost(self):
        with self.assertRaises(ValueError):
            run_fixed_rule_backtest(
                self.candles(), strategy="unknown",
                evaluation_start=200, evaluation_end=500,
            )
        with self.assertRaises(ValueError):
            run_fixed_rule_backtest(
                self.candles(), strategy="donchian_breakout",
                evaluation_start=200, evaluation_end=500, fee_bps=150,
            )


if __name__ == "__main__":
    unittest.main()
