import unittest
from main import RiskRequest, assess_risk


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


if __name__ == "__main__":
    unittest.main()
