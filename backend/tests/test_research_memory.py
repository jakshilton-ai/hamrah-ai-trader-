import hashlib
import os
import tempfile
import unittest

import main


class ResearchMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        main.USE_POSTGRES = False
        main.DB_PATH = os.path.join(cls.temp_dir.name, "test-hamrah.db")
        os.environ["AI_WORKER_TOKEN"] = "worker-test-secret"
        os.environ["AI_DASHBOARD_TOKEN"] = "dashboard-test-secret"
        main.init_db()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def payload(self):
        fingerprint = hashlib.sha256(self.id().encode()).hexdigest()
        return main.ResearchObservationRequest(
            agent="market_intelligence", market="Crypto", symbol="BTCUSD",
            observed_at="2026-12-11T10:00:00+00:00",
            source="Kraken public OHLC", source_url=None,
            observation_type="candle_volatility_snapshot",
            summary="BTC candle range widened.",
            fingerprint=fingerprint,
            data={"atr_14_pct": 1.25, "trend_20": "up"},
        )

    def setUp(self):
        main.save_research_observation(self.payload(), "worker-test-secret")

    def test_worker_can_store_deduplicated_observation(self):
        first = main.save_research_observation(self.payload(), "worker-test-secret")
        second = main.save_research_observation(self.payload(), "worker-test-secret")
        self.assertTrue(first["stored"])
        self.assertFalse(second["stored"])

    def test_dashboard_can_read_persisted_memory(self):
        result = main.research_memory(limit=10, x_hamrah_token="dashboard-test-secret")
        self.assertIn("market_intelligence", result["counts"])
        self.assertGreaterEqual(result["counts"]["market_intelligence"], 1)
        self.assertEqual(result["items"][0]["data"]["trend_20"], "up")

    def test_invalid_worker_token_is_rejected(self):
        with self.assertRaises(Exception):
            main.save_research_observation(self.payload(), "wrong-secret")


if __name__ == "__main__":
    unittest.main()
