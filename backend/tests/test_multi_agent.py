import unittest
from multi_agent import evaluate_agents

class MultiAgentTests(unittest.TestCase):
    def sample(self):
        return {"signal":"long","tradable":True,"side":"long","entry_reference":101.0,
                "stop_loss":99.0,"take_profit":105.0,"size":0.004,"risk_amount":0.008,
                "score":{"long":5,"short":0},
                "multi_timeframe":{"confirmed":True,"status":"confirmed"},
                "data_quality":{"valid":True,"score":100,"issues":[]},
                "market_structure":{"bias":"bullish","lookback":20},
                "indicators":{"ema20":100.5,"ema50":99.5,"rsi14":58.0,
                              "atr14":1.3,"macd_histogram":0.4,"volume_ratio":1.2}}
    def test_approved_consensus_has_eight_votes(self):
        result=evaluate_agents(self.sample(),1.0,1.0)
        self.assertEqual(result["agent_count"],8)
        self.assertEqual(len(result["votes"]),8)
        self.assertTrue(result["approved"])
        self.assertEqual(result["decision"],"long")
    def test_risk_gate_vetoes_oversized_trade(self):
        data=self.sample(); data["risk_amount"]=0.02
        result=evaluate_agents(data,1.0,1.0)
        self.assertFalse(result["approved"])
        self.assertEqual(result["decision"],"wait")
        self.assertFalse(result["risk_gate"]["passed"])
    def test_timeframe_wait_does_not_mislabel_valid_risk_as_failed(self):
        data = self.sample()
        data["signal"] = "wait"
        data["tradable"] = False
        result = evaluate_agents(data, 1.0, 1.0)
        self.assertFalse(result["approved"])
        self.assertTrue(result["risk_gate"]["passed"])
        self.assertEqual(result["risk_gate"]["status"], "passed")

    def test_reviewer_waits_when_higher_timeframe_is_blocked(self):
        data = self.sample()
        data["multi_timeframe"] = {"confirmed": False, "status": "blocked_conflict"}
        data["tradable"] = False
        result = evaluate_agents(data, 1.0, 1.0)
        self.assertFalse(result["approved"])
        self.assertEqual(result["votes"][-1]["agent"], "reviewer")
        self.assertEqual(result["votes"][-1]["decision"], "wait")
        self.assertTrue(result["risk_gate"]["passed"])

    def test_reviewer_waits_when_market_data_quality_is_invalid(self):
        data = self.sample()
        data["data_quality"] = {"valid": False, "issues": ["stale"]}
        data["tradable"] = False
        result = evaluate_agents(data, 1.0, 1.0)
        self.assertFalse(result["approved"])
        self.assertEqual(result["votes"][-1]["decision"], "wait")

    def test_missing_timeframe_or_quality_evidence_fails_closed(self):
        for field in ("multi_timeframe", "data_quality"):
            data = self.sample()
            data.pop(field)
            result = evaluate_agents(data, 1.0, 1.0)
            self.assertFalse(result["approved"], field)
            self.assertEqual(result["votes"][-1]["decision"], "wait", field)

    def test_incomplete_data_abstains(self):
        result=evaluate_agents({"indicators":{}},1.0,1.0)
        self.assertFalse(result["approved"])
        self.assertEqual(result["decision"],"wait")
        self.assertEqual(len(result["votes"]),8)

    def test_unassessed_risk_is_not_displayed_as_zero_percent(self):
        data = self.sample()
        data.update({"signal": "wait", "side": None, "tradable": False,
                     "size": 0, "risk_amount": 0})
        result = evaluate_agents(data, 1.0, 1.0)
        self.assertEqual(result["risk_gate"]["status"], "not_evaluated")
        self.assertIsNone(result["risk_gate"]["risk_pct"])
        self.assertIn("هنوز ارزیابی نشده", result["votes"][-2]["reason"])

    def test_missing_volume_never_receives_a_directional_vote(self):
        data = self.sample()
        data["indicators"]["volume_available"] = False
        result = evaluate_agents(data, 1.0, 1.0)
        volume_vote = next(v for v in result["votes"] if v["agent"] == "volume")
        self.assertEqual(volume_vote["decision"], "wait")
        self.assertIn("داده حجم", volume_vote["reason"])

    def test_missing_structure_evidence_does_not_reuse_indicator_score(self):
        data = self.sample()
        data.pop("market_structure")
        result = evaluate_agents(data, 1.0, 1.0)
        structure_vote = next(v for v in result["votes"] if v["agent"] == "structure")
        self.assertEqual(structure_vote["decision"], "wait")
        self.assertIn("شکست ساختار", structure_vote["reason"])

    def test_missing_risk_amount_fails_when_directional_position_exists(self):
        data = self.sample()
        data["risk_amount"] = 0
        result = evaluate_agents(data, 1.0, 1.0)
        self.assertFalse(result["approved"])
        self.assertEqual(result["risk_gate"]["status"], "failed")
        self.assertEqual(result["risk_gate"]["reason"], "risk_amount_missing")
    def test_short_consensus_is_supported(self):
        data=self.sample()
        data.update({"signal":"short","side":"short","entry_reference":99.0,
                     "stop_loss":101.0,"take_profit":95.0,
                     "market_structure":{"bias":"bearish","lookback":20},
                     "score":{"long":0,"short":5},
                     "indicators":{"ema20":99.5,"ema50":100.5,"rsi14":42.0,
                                   "atr14":1.3,"macd_histogram":-0.4,"volume_ratio":1.2}})
        result=evaluate_agents(data,1.0,1.0)
        self.assertTrue(result["approved"])
        self.assertEqual(result["decision"],"short")

if __name__ == "__main__":
    unittest.main()
