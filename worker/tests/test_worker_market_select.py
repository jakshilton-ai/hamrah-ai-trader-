import unittest

from market_selection import eligible_market_candidates


class WorkerMarketSelectionSafetyTests(unittest.TestCase):
    def candidate(self):
        return {
            "scan_symbol": "BTCUSD",
            "signal": "long",
            "tradable": True,
            "multi_agent": {"approved": True, "risk_gate": {"passed": True}},
            "multi_timeframe": {"confirmed": True},
            "data_quality": {"valid": True},
        }

    def test_missing_hard_gate_evidence_is_rejected(self):
        candidate = self.candidate()
        candidate.pop("multi_timeframe")
        self.assertEqual(eligible_market_candidates([candidate]), [])

    def test_all_hard_gates_must_explicitly_pass(self):
        candidate = self.candidate()
        self.assertEqual(eligible_market_candidates([candidate]), [candidate])

    def test_malformed_nested_gate_data_fails_closed(self):
        candidate = self.candidate()
        candidate["multi_agent"]["risk_gate"] = "passed"
        self.assertEqual(eligible_market_candidates([candidate]), [])

    def test_non_tradable_or_wait_candidate_is_rejected(self):
        candidate = self.candidate()
        candidate["tradable"] = False
        second = self.candidate()
        second["signal"] = "wait"
        self.assertEqual(eligible_market_candidates([candidate, second]), [])


if __name__ == "__main__":
    unittest.main()
