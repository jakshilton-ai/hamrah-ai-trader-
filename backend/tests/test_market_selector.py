import unittest
from market_selector import choose_ai_candidate


def candidate(symbol, approved=True, tradable=True, confidence=70):
    return {
        "scan_symbol": symbol, "symbol": symbol, "signal": "long",
        "side": "long", "tradable": tradable, "confidence": confidence,
        "size": 0.001,
        "multi_agent": {"approved": approved, "risk_gate": {"passed": approved}},
        "multi_timeframe": {"confirmed": True},
        "data_quality": {"valid": True},
        "indicators": {"volume_ratio": 1.0},
    }


class MarketSelectorTests(unittest.TestCase):
    def test_ai_can_choose_only_eligible_candidate(self):
        a, b = candidate("BTCUSD"), candidate("ETHUSD")
        chosen, meta = choose_ai_candidate([a, b], {
            "mode": "ollama_ai", "model": "qwen", "selected_symbol": "ETHUSD",
            "ranking": [{"symbol": "ETHUSD", "score": 88, "reason": "better"}],
            "summary": "ETH leads",
        })
        self.assertEqual(chosen["scan_symbol"], "ETHUSD")
        self.assertEqual(meta["mode"], "ollama_ai")
        self.assertIn("خرید/صعودی", meta["summary"])
        self.assertNotIn("ETH leads", meta["summary"])

    def test_summary_uses_selected_candidate_not_conflicting_model_text(self):
        gold = candidate("XAUUSD", confidence=100)
        gold["signal"] = "short"
        chosen, meta = choose_ai_candidate([gold], {
            "mode": "ollama_ai", "selected_symbol": "XAUUSD",
            "summary": "XAUUSD has a strong bullish signal",
        })
        self.assertEqual(chosen["signal"], "short")
        self.assertIn("فروش/نزولی", meta["summary"])
        self.assertNotIn("bullish", meta["summary"])

    def test_ai_cannot_select_candidate_rejected_by_risk_gate(self):
        a, b = candidate("BTCUSD", approved=False, confidence=99), candidate("ETHUSD")
        chosen, meta = choose_ai_candidate([a, b], {
            "mode": "ollama_ai", "selected_symbol": "BTCUSD", "ranking": []
        })
        self.assertIsNone(chosen)
        self.assertEqual(meta["mode"], "ollama_abstained")

    def test_candidate_missing_hard_gate_evidence_is_not_eligible(self):
        for gate in ("multi_timeframe", "data_quality"):
            item = candidate("BTCUSD")
            item.pop(gate)
            chosen, meta = choose_ai_candidate([item], {
                "mode": "ollama_ai", "selected_symbol": "BTCUSD"
            })
            self.assertIsNone(chosen, gate)
            self.assertEqual(meta["mode"], "ollama_abstained", gate)

    def test_no_candidate_means_no_trade(self):
        chosen, meta = choose_ai_candidate(
            [candidate("BTCUSD", approved=False)],
            {"mode": "ollama_ai", "selected_symbol": "BTCUSD"}
        )
        self.assertIsNone(chosen)
        self.assertIsNone(meta["selected_symbol"])

    def test_unknown_ai_symbol_is_rejected_without_fallback(self):
        chosen, meta = choose_ai_candidate([candidate("BTCUSD")], {
            "mode": "ollama_ai", "selected_symbol": "DOGEUSD"
        })
        self.assertIsNone(chosen)
        self.assertEqual(meta["mode"], "ollama_abstained")

    def test_ai_abstention_does_not_open_trade(self):
        chosen, meta = choose_ai_candidate([candidate("BTCUSD")], {
            "mode": "ollama_ai", "selected_symbol": None, "summary": "No clear setup"
        })
        self.assertIsNone(chosen)
        self.assertEqual(meta["mode"], "ollama_abstained")


if __name__ == "__main__":
    unittest.main()
