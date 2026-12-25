import unittest
from datetime import datetime, timedelta, timezone
from backtesting import run_ema_backtest, run_ema_holdout_backtest, run_ema_walk_forward_backtest

class BacktestTests(unittest.TestCase):
    def candles(self, count=180):
        start=datetime(2025,1,1,tzinfo=timezone.utc)
        rows=[]
        for i in range(count):
            # Deterministic rising and falling regimes exercise both crossover directions.
            trend = (i*0.25 if i < 80 else 20-(i-80)*0.18 if i < 140 else 9.2+(i-140)*0.3)
            p=100+trend
            rows.append({"timestamp":(start+timedelta(hours=i)).isoformat(),
                         "open":p,"high":p+1,"low":p-1,"close":p+0.1})
        return rows

    def test_next_bar_backtest_returns_metrics_and_costs(self):
        result=run_ema_backtest(self.candles(),fast=8,slow=30,fee_bps=8,slippage_bps=4)
        self.assertEqual(result["engine"],"HAMRAH-EMA-CROSSOVER-RESEARCH-v2")
        self.assertGreater(result["metrics"]["trade_count"],0)
        self.assertIn("max_drawdown_pct",result["metrics"])
        self.assertEqual(result["assumptions"]["round_trip_cost_bps"],24)
        self.assertTrue(all(t["entry_index"] > 0 for t in result["trades"]))
        self.assertTrue(all("signal_strength_atr" in t for t in result["trades"]))
        self.assertTrue(all(t["signal_strength_atr"] >= 0 for t in result["trades"]))
        self.assertAlmostEqual(result["metrics"]["net_return_pct"],
                               sum(x["net_return_pct"] for x in result["trades"]),places=4)

    def test_holdout_reports_only_later_period_metrics(self):
        rows=self.candles(240)
        result=run_ema_holdout_backtest(rows,fast=8,slow=30,fee_bps=8,slippage_bps=4)
        evaluation=result["evaluation"]
        self.assertEqual(result["engine"],"HAMRAH-EMA-CHRONOLOGICAL-HOLDOUT-v2")
        self.assertEqual(evaluation["warmup_candles"],168)
        self.assertEqual(evaluation["out_of_sample_candles"],72)
        self.assertFalse(evaluation["parameter_fitting"])
        self.assertTrue(all(t["entry_index"] > evaluation["first_evaluation_index"] for t in result["trades"]))

    def test_holdout_includes_same_window_buy_and_hold_benchmark(self):
        rows=self.candles(240)
        result=run_ema_holdout_backtest(rows,fast=8,slow=30,fee_bps=8,slippage_bps=4)
        benchmark=result["benchmark"]
        split=result["evaluation"]["first_evaluation_index"]
        cost=(8+4)/10000
        expected=((rows[-1]["close"]*(1-cost))/(rows[split+1]["open"]*(1+cost))-1)*100
        self.assertEqual(benchmark["name"],"buy_and_hold")
        self.assertTrue(benchmark["same_evaluation_window"])
        self.assertEqual(benchmark["entry_index"],split+1)
        self.assertEqual(benchmark["exit_index"],len(rows)-1)
        self.assertAlmostEqual(benchmark["net_return_pct"],expected,places=4)
        self.assertAlmostEqual(result["comparison"]["strategy_minus_buy_hold_pct_points"],
                               result["metrics"]["net_return_pct"]-benchmark["net_return_pct"],places=4)


    def test_holdout_trend_filter_is_opt_in(self):
        rows=self.candles(300)
        result=run_ema_holdout_backtest(
            rows,fast=8,slow=30,fee_bps=8,slippage_bps=4,
            trend_filter=True,trend_lookback=10
        )
        self.assertEqual(result["engine"],"HAMRAH-EMA-TREND-FILTER-HOLDOUT-v1")
        self.assertTrue(result["assumptions"]["trend_filter"])

    def test_holdout_rejects_too_short_or_invalid_fraction(self):
        with self.assertRaises(ValueError):
            run_ema_holdout_backtest(self.candles(80),fast=8,slow=30)
        with self.assertRaises(ValueError):
            run_ema_holdout_backtest(self.candles(),test_fraction=0.8)

    def test_invalid_periods_rejected(self):
        with self.assertRaises(ValueError):
            run_ema_backtest(self.candles(),fast=30,slow=8)

    def test_insufficient_history_rejected(self):
        with self.assertRaises(ValueError):
            run_ema_backtest(self.candles(40))

    def test_invalid_price_rejected(self):
        rows=self.candles()
        rows[100]["close"]=float("nan")
        with self.assertRaises(ValueError):
            run_ema_backtest(rows)

    def test_timeout_does_not_reenter_same_unchanged_regime(self):
        rows=[]
        start=datetime(2025,1,1,tzinfo=timezone.utc)
        for i in range(180):
            price=100+i
            rows.append({"timestamp":(start+timedelta(hours=i)).isoformat(),
                         "open":price,"high":price+1,"low":price-1,"close":price})
        result=run_ema_backtest(rows,fast=8,slow=30,max_hold_bars=2)
        self.assertEqual(result["metrics"]["trade_count"],1)
        self.assertEqual(result["trades"][0]["exit_reason"],"max_hold")
        self.assertEqual(result["assumptions"]["timeout_reentry"],
                         "same direction remains blocked until the EMA regime changes")

    def test_drawdown_is_marked_while_position_is_open(self):
        rows=[]
        start=datetime(2025,1,1,tzinfo=timezone.utc)
        for i in range(180):
            if i < 120:
                price=100+i
            elif i < 125:
                price=220-(i-119)*18
            else:
                price=130+(i-125)*2
            rows.append({"timestamp":(start+timedelta(hours=i)).isoformat(),
                         "open":price,"high":price+1,"low":price-1,"close":price})
        result=run_ema_backtest(rows,fast=8,slow=30,max_hold_bars=48)
        self.assertGreater(result["metrics"]["max_drawdown_pct"],0)
        self.assertEqual(result["assumptions"]["drawdown"],
                         "marked each evaluation bar using close and estimated adverse liquidation cost")


    def test_walk_forward_uses_four_disjoint_expanding_folds(self):
        rows=self.candles(400)
        result=run_ema_walk_forward_backtest(rows,fast=8,slow=30,fee_bps=8,slippage_bps=4)
        self.assertEqual(result["engine"],"HAMRAH-EMA-EXPANDING-WALK-FORWARD-v1")
        self.assertEqual(len(result["folds"]),4)
        self.assertTrue(result["evaluation"]["folds_are_disjoint"])
        self.assertEqual(result["evaluation"]["out_of_sample_candles"],240)
        for previous,current in zip(result["folds"],result["folds"][1:]):
            self.assertEqual(previous["last_test_index"]+1,current["first_test_index"])
        self.assertEqual(result["metrics"]["trade_count"],len(result["trades"]))
        self.assertEqual(result["metrics"]["drawdown_aggregation"],
                         "maximum_single_fold_drawdown; folds are evaluated independently")
        self.assertEqual(result["benchmark"]["name"],"buy_and_hold_per_fold")
        self.assertFalse(result["assumptions"]["short_costs_included"])
        self.assertIn("financing costs are not modeled",result["assumptions"]["short_costs_note"])

    def test_higher_timeframe_filter_uses_only_fully_closed_bars(self):
        from datetime import datetime, timezone, timedelta
        base = self.candles(400)
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        htf = []
        price = 100.0
        for i in range(220):
            price *= 1.002
            htf.append({
                "timestamp": (start + timedelta(hours=4*i)).isoformat(),
                "open": price, "high": price * 1.01,
                "low": price * 0.99, "close": price, "volume": 1.0,
            })
        result = run_ema_backtest(
            base, fast=8, slow=30, higher_timeframe_candles=htf,
            base_timeframe_seconds=3600, higher_timeframe_seconds=14400,
        )
        self.assertTrue(result["assumptions"]["higher_timeframe_filter"])
        self.assertIn("fully closed", result["assumptions"]["higher_timeframe_rule"])

    def test_future_higher_timeframe_candles_do_not_change_past_signals(self):
        from datetime import datetime, timezone, timedelta
        base = self.candles(400)
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        htf = []
        price = 100.0
        for i in range(220):
            price *= 1.002
            htf.append({
                "timestamp": (start + timedelta(hours=4*i)).isoformat(),
                "open": price, "high": price * 1.01,
                "low": price * 0.99, "close": price, "volume": 1.0,
            })
        future = []
        future_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for i in range(200):
            future.append({
                "timestamp": (future_start + timedelta(hours=4*i)).isoformat(),
                "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 1.0,
            })
        kwargs = dict(fast=8, slow=30, base_timeframe_seconds=3600)
        original = run_ema_backtest(base, higher_timeframe_candles=htf, **kwargs)
        with_future = run_ema_backtest(base, higher_timeframe_candles=htf + future, **kwargs)
        self.assertEqual(original["trades"], with_future["trades"])

    def test_short_financing_cost_is_applied_only_to_short_trades(self):
        rows = self.candles(400)
        baseline = run_ema_backtest(rows, fast=8, slow=30)
        financed = run_ema_backtest(
            rows, fast=8, slow=30, short_financing_bps_per_bar=0.1
        )
        for plain, charged in zip(baseline["trades"], financed["trades"]):
            if plain["side"] == "short":
                self.assertLessEqual(charged["net_return_pct"], plain["net_return_pct"])
                self.assertGreaterEqual(charged["short_financing_cost_pct"], 0)
            else:
                self.assertEqual(charged["net_return_pct"], plain["net_return_pct"])
                self.assertEqual(charged["short_financing_cost_pct"], 0.0)
        self.assertTrue(financed["assumptions"]["short_costs_included"])

    def test_higher_timeframe_rejects_non_chronological_data(self):
        rows = self.candles(400)
        htf = [{"timestamp":"2024-01-02T00:00:00+00:00","close":100},
               {"timestamp":"2024-01-01T00:00:00+00:00","close":101}]
        with self.assertRaises(ValueError):
            run_ema_backtest(rows, fast=8, slow=30, higher_timeframe_candles=htf)

    def test_walk_forward_never_records_zero_duration_final_bar_trade(self):
        rows=self.candles(400)
        result=run_ema_walk_forward_backtest(rows,fast=8,slow=30,fee_bps=8,slippage_bps=4)
        self.assertTrue(result["trades"])
        self.assertTrue(all(t["bars_held"] >= 1 for t in result["trades"]))
        self.assertTrue(all(t["exit_index"] > t["entry_index"] for t in result["trades"]))


    def test_trend_filter_is_opt_in_and_reports_rule(self):
        rows=self.candles(400)
        baseline=run_ema_walk_forward_backtest(rows,fast=8,slow=30,fee_bps=8,slippage_bps=4)
        filtered=run_ema_walk_forward_backtest(
            rows,fast=8,slow=30,fee_bps=8,slippage_bps=4,
            trend_filter=True,trend_lookback=10
        )
        self.assertEqual(baseline["engine"],"HAMRAH-EMA-EXPANDING-WALK-FORWARD-v1")
        self.assertEqual(filtered["engine"],"HAMRAH-EMA-TREND-FILTER-WALK-FORWARD-v1")
        self.assertTrue(filtered["assumptions"]["trend_filter"])
        self.assertEqual(filtered["assumptions"]["trend_lookback_bars"],10)
        self.assertIn("past candles only",filtered["assumptions"]["trend_filter_rule"])
        self.assertTrue(all(t["bars_held"] >= 1 for t in filtered["trades"]))

    def test_rsi_and_adx_filters_are_opt_in_and_report_assumptions(self):
        rows=self.candles(400)
        baseline=run_ema_walk_forward_backtest(rows,fast=8,slow=30)
        rsi=run_ema_walk_forward_backtest(rows,fast=8,slow=30,rsi_filter=True)
        adx=run_ema_walk_forward_backtest(rows,fast=8,slow=30,adx_filter=True)
        self.assertFalse(baseline["assumptions"]["rsi_filter"])
        self.assertTrue(rsi["assumptions"]["rsi_filter"])
        self.assertEqual(rsi["assumptions"]["rsi_period"],14)
        self.assertTrue(adx["assumptions"]["adx_filter"])
        self.assertEqual(adx["assumptions"]["adx_min"],20.0)
        self.assertTrue(all(x["bars_held"] >= 1 for x in rsi["trades"] + adx["trades"]))

    def test_rsi_adx_reject_invalid_configuration(self):
        with self.assertRaises(ValueError):
            run_ema_backtest(self.candles(),rsi_filter=True,rsi_period=2)
        with self.assertRaises(ValueError):
            run_ema_backtest(self.candles(),adx_filter=True,adx_min=2)

    def test_trend_filter_rejects_invalid_lookback(self):
        with self.assertRaises(ValueError):
            run_ema_walk_forward_backtest(self.candles(400),fast=8,slow=30,
                                          trend_filter=True,trend_lookback=1)

    def test_walk_forward_rejects_short_fold_or_training_window(self):
        with self.assertRaises(ValueError):
            run_ema_walk_forward_backtest(self.candles(180),fast=8,slow=30)
        with self.assertRaises(ValueError):
            run_ema_walk_forward_backtest(self.candles(400),fast=8,slow=30,
                                          initial_train_fraction=0.70,folds=8)

    def test_costs_are_bounded(self):
        with self.assertRaises(ValueError):
            run_ema_backtest(self.candles(),fee_bps=150)

if __name__=="__main__":
    unittest.main()
