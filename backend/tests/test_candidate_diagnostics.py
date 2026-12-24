import unittest
from candidate_diagnostics import explain_candidate


def sample():
    return {
        "signal": "wait", "side": "long", "tradable": False,
        "data_quality": {"valid": True, "issues": []},
        "multi_timeframe": {"confirmed": True},
        "multi_agent": {
            "approved": False,
            "risk_gate": {"passed": True, "risk_pct": 0.5, "max_risk_pct": 1.0},
            "votes": [
                {"agent": "trend", "decision": "long", "reason": "trend"},
                {"agent": "momentum", "decision": "long", "reason": "momentum"},
                {"agent": "macd", "decision": "long", "reason": "macd"},
                {"agent": "volume", "decision": "wait", "reason": "volume weak"},
                {"agent": "structure", "decision": "wait", "reason": "structure unclear"},
                {"agent": "volatility", "decision": "long", "reason": "ATR valid"},
                {"agent": "risk", "decision": "long", "reason": "risk ok"},
                {"agent": "reviewer", "decision": "wait", "reason": "review veto"},
            ],
        },
        "kronos": {"status": "forecast_ready", "direction": "up"},
    }


class CandidateDiagnosticsTests(unittest.TestCase):
    def test_near_consensus_is_watchlist_only(self):
        result = explain_candidate(sample())
        self.assertEqual(result["status"], "watchlist")
        self.assertTrue(result["watchlist_eligible"])
        self.assertFalse(result["can_open_trade"])
        self.assertEqual(result["chronos_alignment"], "aligned")

    def test_risk_failure_blocks_watchlist(self):
        item = sample()
        item["multi_agent"]["risk_gate"]["passed"] = False
        result = explain_candidate(item)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["watchlist_eligible"])
        self.assertFalse(result["can_open_trade"])

    def test_stale_or_invalid_data_blocks_watchlist(self):
        item = sample()
        item["data_quality"] = {"valid": False, "issues": ["latest candle is stale"]}
        result = explain_candidate(item)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("data_quality", [x["code"] for x in result["blockers"]])

    def test_unassessed_risk_is_not_reported_as_a_risk_failure(self):
        item = sample()
        item["multi_agent"]["risk_gate"] = {
            "passed": False, "status": "not_evaluated",
            "reason": "no_directional_candidate_or_position_size",
            "risk_pct": 0.0, "max_risk_pct": 1.0,
        }
        result = explain_candidate(item)
        self.assertNotIn("risk_gate", [x["code"] for x in result["blockers"]])

    def test_vote_counts_explain_six_directional_of_eight_specialists(self):
        result = explain_candidate(sample())
        self.assertEqual(result["vote_counts"]["directional_agents"], 6)
        self.assertEqual(result["vote_counts"]["total_agents"], 8)

    def test_risk_and_reviewer_waits_are_separate_from_directional_votes(self):
        item = sample()
        next(v for v in item["multi_agent"]["votes"] if v["agent"] == "risk")["decision"] = "wait"
        result = explain_candidate(item)
        self.assertTrue(all(v["agent"] not in ("risk", "reviewer")
                            for v in result["waiting_agents"]))
        self.assertEqual({v["agent"] for v in result["control_agents"]},
                         {"risk", "reviewer"})

    def test_direction_conflict_is_not_eligible_for_near_consensus_watchlist(self):
        item = sample()
        item["side"] = "short"
        result = explain_candidate(item)
        self.assertFalse(result["watchlist_eligible"])
        self.assertIn("direction_conflict", [b["code"] for b in result["blockers"]])

    def test_chronos_conflict_is_reported_but_not_trade_authority(self):
        item = sample()
        item["kronos"]["direction"] = "down"
        result = explain_candidate(item)
        self.assertEqual(result["chronos_alignment"], "conflict")
        self.assertIn("chronos_conflict", [x["code"] for x in result["blockers"]])
        self.assertFalse(result["can_open_trade"])


if __name__ == "__main__":
    unittest.main()
