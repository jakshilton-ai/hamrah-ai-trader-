import unittest
from main import RiskRequest, assess_risk, _technical_signal


class RiskEngineTests(unittest.TestCase):
    def test_one_percent_risk_is_approved(self):
        result = assess_risk(RiskRequest(balance=10000, entry=100, stop_loss=90, size=10))
        self.assertTrue(result["approved"])
        self.assertEqual(result["risk_pct"], 1.0)

    def test_over_limit_is_rejected(self):
        result = assess_risk(RiskRequest(balance=10000, entry=100, stop_loss=90, size=20))
        self.assertFalse(result["approved"])
        self.assertEqual(result["risk_pct"], 2.0)

    def test_zero_distance_is_invalid(self):
        with self.assertRaises(Exception):
            assess_risk(RiskRequest(balance=10000, entry=100, stop_loss=100, size=1))

    def test_strategy_waits_when_indicators_do_not_align(self):
        candles = []
        for i in range(128):
            close = 100 + i * 0.2
            candles.append({
                "open": close - 0.05, "high": close + 0.5,
                "low": close - 0.5, "close": close, "volume": 100
            })
        result = _technical_signal(candles, 10000, 1)
        self.assertFalse(result["tradable"])
        self.assertEqual(result["signal"], "wait")
        self.assertIn("rsi14", result["indicators"])


if __name__ == "__main__":
    unittest.main()
