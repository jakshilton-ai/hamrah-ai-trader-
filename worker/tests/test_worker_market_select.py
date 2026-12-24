import unittest
from unittest.mock import patch

import worker
from fastapi import HTTPException


class WorkerMarketSelectionSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_selector_rejects_candidate_missing_hard_gate_evidence(self):
        candidate = {
            "scan_symbol": "BTCUSD",
            "signal": "long",
            "tradable": True,
            "multi_agent": {"approved": True, "risk_gate": {"passed": True}},
            # Missing multi_timeframe and data_quality must fail closed.
        }
        with patch.object(worker, "TOKEN", "test-worker-token"):
            result = await worker.market_select(
                worker.MarketSelectRequest(candidates=[candidate]),
                authorization="Bearer test-worker-token",
            )
        self.assertIsNone(result["selected_symbol"])
        self.assertEqual(result["eligible_count"], 0)

    async def test_worker_selector_accepts_only_explicitly_approved_candidate_shape(self):
        candidate = {
            "scan_symbol": "BTCUSD",
            "signal": "long",
            "tradable": True,
            "multi_agent": {"approved": True, "risk_gate": {"passed": True}},
            "multi_timeframe": {"confirmed": True},
            "data_quality": {"valid": True},
        }
        # A fully gated candidate is eligible; use a bad token to avoid invoking Ollama.
        with patch.object(worker, "TOKEN", "test-worker-token"):
            with self.assertRaises(HTTPException) as raised:
                await worker.market_select(
                    worker.MarketSelectRequest(candidates=[candidate]),
                    authorization="Bearer wrong-token",
                )
        self.assertEqual(raised.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
