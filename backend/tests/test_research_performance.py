import unittest
from research_performance import summarize_paper_performance


class ResearchPerformanceTests(unittest.TestCase):
    def test_empty_history_is_explicitly_insufficient(self):
        result = summarize_paper_performance([])
        self.assertEqual(result["overall"]["trades"], 0)
        self.assertIsNone(result["overall"]["win_rate_pct"])
        self.assertEqual(result["overall"]["sample_status"], "insufficient_sample")
        self.assertFalse(result["live_trading"])

    def test_metrics_and_grouping_use_closed_trade_pnl(self):
        rows = [
            {"id": 1, "symbol": "BTCUSD", "strategy": "HAMRAH-TECH-v1", "pnl": 10, "closed_at": "2026-01-01"},
            {"id": 2, "symbol": "BTCUSD", "strategy": "HAMRAH-TECH-v1", "pnl": -5, "closed_at": "2026-01-02"},
            {"id": 3, "symbol": "XAUUSD", "strategy": None, "pnl": 0, "closed_at": "2026-01-03"},
        ]
        result = summarize_paper_performance(rows)
        overall = result["overall"]
        self.assertEqual(overall["trades"], 3)
        self.assertEqual(overall["wins"], 1)
        self.assertEqual(overall["losses"], 1)
        self.assertEqual(overall["breakeven"], 1)
        self.assertEqual(overall["net_pnl"], 5)
        self.assertEqual(overall["win_rate_pct"], 33.33)
        self.assertEqual(result["by_symbol"]["BTCUSD"]["trades"], 2)
        self.assertEqual(result["by_strategy"]["unspecified"]["trades"], 1)

    def test_forecast_accuracy_is_not_claimed(self):
        result = summarize_paper_performance([
            {"id": 1, "symbol": "ETHUSD", "pnl": 7, "closed_at": "2026-01-01"}
        ])
        self.assertEqual(result["scope"], "closed_paper_trades_only")
        self.assertIn("دقت پیش‌بینی", result["notice"])


if __name__ == "__main__":
    unittest.main()
