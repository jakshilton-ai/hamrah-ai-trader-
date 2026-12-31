import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import main as api


class ResearchHistoryDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "history_diagnostics.sqlite3")
        api.init_db()
        self.env = patch.dict("os.environ", {
            "AI_DASHBOARD_TOKEN": "history-diagnostics-owner-key",
        })
        self.env.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    async def test_endpoint_requires_owner_authentication(self):
        response = await self.client.get("/api/research/history/diagnostics")
        self.assertEqual(response.status_code, 401, response.text)

    async def test_endpoint_reports_persisted_candle_quality_without_mutation(self):
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        latest_open = now - timedelta(hours=1)
        rows = []
        for index in range(70):
            stamp = (latest_open - timedelta(hours=69 - index)).isoformat()
            close = 100.0 + index
            rows.append((
                "BTCUSD", "1h", stamp, close - 0.2, close + 1.0,
                close - 1.0, close, 1000.0,
                "Coinbase Exchange public historical candles", now.isoformat(),
            ))

        with api.db() as con:
            con.executemany(
                """INSERT INTO historical_market_candles
                   (symbol, interval, candle_time, open, high, low, close,
                    volume, source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )

        headers = {"X-Hamrah-Token": "history-diagnostics-owner-key"}
        response = await self.client.get(
            "/api/research/history/diagnostics?symbol=BTCUSD&interval=1h",
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["candle_count"], 70)
        self.assertEqual(result["symbol"], "BTCUSD")
        self.assertEqual(result["interval"], "1h")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["live_trading"])
        self.assertTrue(result["quality"]["valid"], result["quality"])
        self.assertEqual(result["quality"]["gap_count"], 0)
        self.assertEqual(
            result["source_counts"],
            {"Coinbase Exchange public historical candles": 70},
        )

        with api.db() as con:
            count = con.execute(
                "SELECT COUNT(*) AS count FROM historical_market_candles "
                "WHERE symbol=? AND interval=?",
                ("BTCUSD", "1h"),
            ).fetchone()["count"]
        self.assertEqual(count, 70)

    async def test_endpoint_rejects_unapproved_symbol_or_interval(self):
        headers = {"X-Hamrah-Token": "history-diagnostics-owner-key"}
        bad_symbol = await self.client.get(
            "/api/research/history/diagnostics?symbol=SOLUSD",
            headers=headers,
        )
        bad_interval = await self.client.get(
            "/api/research/history/diagnostics?interval=15m",
            headers=headers,
        )
        self.assertEqual(bad_symbol.status_code, 422)
        self.assertEqual(bad_interval.status_code, 422)


if __name__ == "__main__":
    unittest.main()
