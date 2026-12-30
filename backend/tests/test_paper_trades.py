import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import httpx
import main as api


class OneOpenPaperTradeIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = sqlite3.connect(Path(self.tmp.name) / "paper_trades.sqlite3")
        self.con.execute(
            "CREATE TABLE paper_trades (id INTEGER PRIMARY KEY, status TEXT NOT NULL)"
        )
        self.con.execute(
            "CREATE UNIQUE INDEX one_open_paper_trade "
            "ON paper_trades ((1)) WHERE status = 'OPEN'"
        )

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_second_open_trade_is_rejected_by_database(self):
        self.con.execute("INSERT INTO paper_trades(status) VALUES ('OPEN')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.con.execute("INSERT INTO paper_trades(status) VALUES ('OPEN')")

    def test_open_trade_allowed_after_first_is_closed(self):
        self.con.execute("INSERT INTO paper_trades(status) VALUES ('OPEN')")
        self.con.execute("UPDATE paper_trades SET status='CLOSED' WHERE id=1")
        self.con.execute("INSERT INTO paper_trades(status) VALUES ('OPEN')")
        count = self.con.execute(
            "SELECT COUNT(*) FROM paper_trades WHERE status='OPEN'"
        ).fetchone()[0]
        self.assertEqual(count, 1)


class LegacyPaperTradeMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (
            api.DATABASE_URL,
            api.USE_POSTGRES,
            api.DB_PATH,
        )
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "legacy.sqlite3")

    def tearDown(self):
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    def create_legacy_database(self, open_trades):
        con = sqlite3.connect(api.DB_PATH)
        con.execute(
            "CREATE TABLE paper_trades "
            "(id INTEGER PRIMARY KEY, status TEXT NOT NULL)"
        )
        con.executemany(
            "INSERT INTO paper_trades(status) VALUES ('OPEN')",
            [()] * open_trades,
        )
        con.commit()
        con.close()

    def test_one_legacy_open_trade_is_preserved_and_index_created(self):
        self.create_legacy_database(1)

        api.init_db()

        con = sqlite3.connect(api.DB_PATH)
        try:
            count = con.execute(
                "SELECT COUNT(*) FROM paper_trades WHERE status='OPEN'"
            ).fetchone()[0]
            index = con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='index' AND name='one_open_paper_trade'"
            ).fetchone()
        finally:
            con.close()

        self.assertEqual(count, 1)
        self.assertIsNotNone(index)

    def test_multiple_legacy_open_trades_stop_migration_without_data_loss(self):
        self.create_legacy_database(2)

        with self.assertRaisesRegex(
            RuntimeError, "found 2 existing OPEN paper trades"
        ):
            api.init_db()

        con = sqlite3.connect(api.DB_PATH)
        try:
            count = con.execute(
                "SELECT COUNT(*) FROM paper_trades WHERE status='OPEN'"
            ).fetchone()[0]
            index = con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='index' AND name='one_open_paper_trade'"
            ).fetchone()
        finally:
            con.close()

        self.assertEqual(count, 2)
        self.assertIsNone(index)


class PaperTradeAPIIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (
            api.DATABASE_URL,
            api.USE_POSTGRES,
            api.DB_PATH,
        )

        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "api_test.sqlite3")
        api.init_db()

        self.auth_patcher = patch.object(
            api, "authorize_dashboard", lambda token: None
        )
        self.auth_patcher.start()
        self.env_patcher = patch.dict(
            "os.environ", {"AI_DASHBOARD_TOKEN": "integration-test-token"}
        )
        self.env_patcher.start()

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.auth_patcher.stop()
        self.env_patcher.stop()

        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    def valid_payload(self):
        return {
            "market": "Crypto",
            "symbol": "BTCUSD",
            "side": "long",
            "balance": 10000,
            "entry": 100,
            "stop_loss": 99,
            "take_profit": 102,
            "size": 1,
            "max_risk_pct": 1,
            "auto_manage": True,
        }

    async def test_second_open_trade_returns_http_409_from_database_guard(self):
        headers = {"X-Hamrah-Token": "integration-test-token"}

        first = await self.client.post(
            "/api/paper/trades",
            json=self.valid_payload(),
            headers=headers,
        )
        self.assertEqual(first.status_code, 200, first.text)

        # Simulate two requests passing the preliminary SELECT check:
        # hide the existing OPEN row, but let the real INSERT hit the unique index.
        original_db = api.db

        @contextmanager
        def bypass_precheck_db():
            with original_db() as connection:
                class ConnectionProxy:
                    def execute(self, query, params=()):
                        if (
                            "SELECT id FROM paper_trades WHERE status='OPEN' LIMIT 1"
                            in query
                        ):
                            class EmptyResult:
                                @staticmethod
                                def fetchone():
                                    return None

                            return EmptyResult()
                        return connection.execute(query, params)

                yield ConnectionProxy()

        with patch.object(api, "db", new=bypass_precheck_db):
            second = await self.client.post(
                "/api/paper/trades",
                json=self.valid_payload(),
                headers=headers,
            )

        self.assertEqual(second.status_code, 409, second.text)
        self.assertIn("open paper trade already exists",
                      second.json()["detail"]["message"])

        health = await self.client.get("/api/health")
        self.assertFalse(health.json()["live_trading"])


class RiskEndpointAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )
        self.token_patcher = patch.dict(
            "os.environ", {"AI_DASHBOARD_TOKEN": "risk-test-token"}
        )
        self.token_patcher.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.token_patcher.stop()

    async def test_create_paper_trade_rejects_missing_token(self):
        payload = {
            "market": "Crypto",
            "symbol": "BTCUSD",
            "side": "long",
            "balance": 10000,
            "entry": 100,
            "stop_loss": 99,
            "take_profit": 102,
            "size": 1,
            "max_risk_pct": 1,
            "auto_manage": True,
        }
        response = await self.client.post(
            "/api/paper/trades", json=payload
        )
        self.assertEqual(response.status_code, 401)

    async def test_risk_endpoints_reject_missing_token_and_accept_valid_token(self):
        headers = {"X-Hamrah-Token": "risk-test-token"}

        config_without_token = await self.client.get("/api/risk/config")
        self.assertEqual(config_without_token.status_code, 401)

        config_with_token = await self.client.get(
            "/api/risk/config", headers=headers
        )
        self.assertEqual(config_with_token.status_code, 200)
        self.assertFalse(config_with_token.json()["live_trading"])

        payload = {
            "balance": 10000,
            "entry": 100,
            "stop_loss": 99,
            "size": 1,
            "max_risk_pct": 1,
        }
        check_without_token = await self.client.post(
            "/api/risk/check", json=payload
        )
        self.assertEqual(check_without_token.status_code, 401)

        check_with_token = await self.client.post(
            "/api/risk/check", json=payload, headers=headers
        )
        self.assertEqual(check_with_token.status_code, 200)
        self.assertTrue(check_with_token.json()["approved"])

    async def test_risk_check_rejects_values_above_server_cap(self):
        headers = {"X-Hamrah-Token": "risk-test-token"}
        base_payload = {
            "balance": 10000,
            "entry": 100,
            "stop_loss": 99,
            "size": 1,
        }

        for value in (1.01, 5):
            with self.subTest(max_risk_pct=value):
                response = await self.client.post(
                    "/api/risk/check",
                    json={**base_payload, "max_risk_pct": value},
                    headers=headers,
                )
                self.assertEqual(response.status_code, 422)

    async def test_strategy_analysis_rejects_values_above_server_cap(self):
        response = await self.client.post(
            "/api/strategy/analyze",
            json={"max_risk_pct": 1.01},
            headers={"X-Hamrah-Token": "risk-test-token"},
        )
        self.assertEqual(response.status_code, 422)

    async def test_risk_endpoints_return_503_when_server_token_is_unconfigured(self):
        with patch.dict("os.environ", {"AI_DASHBOARD_TOKEN": ""}):
            config = await self.client.get("/api/risk/config")
            self.assertEqual(config.status_code, 503)

            check = await self.client.post(
                "/api/risk/check",
                json={
                    "balance": 10000,
                    "entry": 100,
                    "stop_loss": 99,
                    "size": 1,
                    "max_risk_pct": 1,
                },
            )
            self.assertEqual(check.status_code, 503)


class FiniteInputValidationTests(unittest.TestCase):
    def test_risk_request_rejects_non_finite_values(self):
        from pydantic import ValidationError

        base = dict(balance=1000, entry=100, stop_loss=95, size=1)
        for field in ("balance", "entry", "stop_loss", "size", "max_risk_pct"):
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValidationError):
                        api.RiskRequest(**{**base, field: value})

    def test_close_trade_rejects_non_finite_exit_price(self):
        from pydantic import ValidationError

        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    api.CloseTradeRequest(exit_price=value)


class OwnerGlobalAPIGateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )
        self.token_patcher = patch.dict(
            "os.environ", {"AI_DASHBOARD_TOKEN": "owner-gate-test-token"}
        )
        self.token_patcher.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.token_patcher.stop()

    async def test_public_market_api_is_locked_without_owner_token(self):
        response = await self.client.get("/api/markets")
        self.assertEqual(response.status_code, 401)
        self.assertIn("Owner authentication", response.json()["detail"])

    async def test_health_check_remains_available_without_owner_token(self):
        response = await self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["live_trading"])


if __name__ == "__main__":
    unittest.main()


class ResearchEndpointAuthBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (
            api.DATABASE_URL,
            api.USE_POSTGRES,
            api.DB_PATH,
        )
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "research_auth.sqlite3")
        api.init_db()

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )
        self.env_patcher = patch.dict(
            "os.environ",
            {
                "AI_DASHBOARD_TOKEN": "owner-boundary-test-token",
                "AI_WORKER_TOKEN": "worker-boundary-test-token",
            },
        )
        self.env_patcher.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env_patcher.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    def _insert_autonomous_research_candles(self, malformed=False):
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        aligned_now = datetime.fromtimestamp(int(now.timestamp() // 3600) * 3600, tz=timezone.utc)
        start = aligned_now - timedelta(days=40)
        rows = []
        for i in range(300):
            stamp = (start + timedelta(hours=i)).isoformat()
            opening = 100.0 + i * 0.1
            closing = opening + 0.05
            high = opening - 1.0 if malformed and i == 0 else closing + 0.1
            rows.append((
                "BTCUSD", "1h", stamp, opening, high,
                opening - 0.1, closing, 10.0, "unit-test", stamp,
            ))
        with api.db() as con:
            con.executemany(
                """INSERT INTO historical_market_candles
                (symbol, interval, candle_time, open, high, low, close,
                 volume, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )

    async def test_autonomous_research_refreshes_history_when_only_stale(self):
        from datetime import datetime, timedelta, timezone

        self._insert_autonomous_research_candles()
        now = datetime.now(timezone.utc)
        fresh = []
        start = now - timedelta(hours=300)
        for i in range(300):
            opening = 100.0 + i * 0.1
            fresh.append({
                "timestamp": (start + timedelta(hours=i)).isoformat(),
                "open": opening, "high": opening + 0.2,
                "low": opening - 0.2, "close": opening + 0.05,
                "volume": 10.0,
            })

        with patch.object(api, "market_klines", new=AsyncMock(return_value={
            "candles": fresh,
            "quality": {"valid": True, "issues": [], "score": 100},
            "source": "Kraken public OHLC",
        })) as market_mock, patch.object(
            api, "run_autonomous_ema_research",
            return_value={"action": "wait", "reason": "test"},
        ):
            response = await self.client.post(
                "/api/research/autonomous",
                headers={"X-Hamrah-Token": "owner-boundary-test-token"},
                json={"symbol": "BTCUSD", "interval": "1h"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["history_mode"], "recent_provider_fallback")
        self.assertEqual(body["data_source"], "Kraken public OHLC")
        self.assertTrue(body["research_only"])
        self.assertEqual(market_mock.await_count, 1)
        self.assertNotIn("paper_trade_created", body)

    async def test_autonomous_research_fingerprint_tracks_exact_dataset(self):
        from datetime import datetime, timedelta, timezone

        self._insert_autonomous_research_candles()
        now = datetime.now(timezone.utc)
        aligned_now = datetime.fromtimestamp(int(now.timestamp() // 3600) * 3600, tz=timezone.utc)
        start = aligned_now - timedelta(hours=300)
        fresh = []
        for i in range(300):
            opening = 100.0 + i * 0.1
            fresh.append({
                "timestamp": (start + timedelta(hours=i)).isoformat(),
                "open": opening, "high": opening + 0.2,
                "low": opening - 0.2, "close": opening + 0.05,
                "volume": 10.0,
            })

        changed = [dict(candle) for candle in fresh]
        changed[-1]["close"] += 0.01
        provider_result = {
            "quality": {"valid": True, "issues": [], "score": 100},
            "source": "Kraken public OHLC",
        }
        responses = [
            {**provider_result, "candles": fresh},
            {**provider_result, "candles": fresh},
            {**provider_result, "candles": changed},
        ]

        with patch.object(
            api, "market_klines", new=AsyncMock(side_effect=responses)
        ), patch.object(
            api, "run_autonomous_ema_research",
            return_value={"action": "wait", "reason": "test"},
        ):
            bodies = []
            for _ in range(3):
                response = await self.client.post(
                    "/api/research/autonomous",
                    headers={"X-Hamrah-Token": "owner-boundary-test-token"},
                    json={"symbol": "BTCUSD", "interval": "1h"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                bodies.append(response.json())

        fingerprints = [body["dataset_fingerprint"] for body in bodies]
        self.assertRegex(fingerprints[0], r"^[0-9a-f]{64}$")
        self.assertEqual(fingerprints[0], fingerprints[1])
        self.assertNotEqual(fingerprints[0], fingerprints[2])
        self.assertEqual(
            bodies[0]["latest_candle_timestamp"], fresh[-1]["timestamp"]
        )

    async def test_autonomous_research_rejects_structurally_invalid_history(self):
        self._insert_autonomous_research_candles(malformed=True)

        with patch.object(api, "market_klines", new=AsyncMock()) as market_mock:
            response = await self.client.post(
                "/api/research/autonomous",
                headers={"X-Hamrah-Token": "owner-boundary-test-token"},
                json={"symbol": "BTCUSD", "interval": "1h"},
            )

        self.assertEqual(response.status_code, 422, response.text)
        market_mock.assert_not_awaited()

    async def test_research_memory_requires_owner_token(self):
        response = await self.client.get("/api/research/memory")
        self.assertEqual(response.status_code, 401)

        response = await self.client.get(
            "/api/research/memory",
            headers={"X-Hamrah-Token": "owner-boundary-test-token"},
        )
        self.assertEqual(response.status_code, 200)

    async def test_research_ingest_requires_separate_worker_token(self):
        payload = {
            "agent": "market_intelligence",
            "market": "Crypto",
            "symbol": "BTCUSD",
            "observed_at": "2026-12-23T00:00:00+00:00",
            "source": "unit-test",
            "observation_type": "test",
            "summary": "Authentication boundary test",
            "fingerprint": "research-auth-boundary-test-0001",
            "data": {},
        }

        missing = await self.client.post(
            "/api/research/observations", json=payload
        )
        self.assertEqual(missing.status_code, 401)

        owner_only = await self.client.post(
            "/api/research/observations",
            json=payload,
            headers={"X-Hamrah-Token": "owner-boundary-test-token"},
        )
        self.assertEqual(owner_only.status_code, 401)

        worker = await self.client.post(
            "/api/research/observations",
            json=payload,
            headers={"X-Research-Token": "worker-boundary-test-token"},
        )
        self.assertEqual(worker.status_code, 200, worker.text)
        self.assertTrue(worker.json()["stored"])

    async def test_worker_token_does_not_unlock_owner_api(self):
        response = await self.client.get(
            "/api/markets",
            headers={"X-Research-Token": "worker-boundary-test-token"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_owner_api_rejects_wrong_token(self):
        response = await self.client.get(
            "/api/risk/config",
            headers={"X-Hamrah-Token": "wrong-owner-token"},
        )
        self.assertEqual(response.status_code, 401)


    async def test_backfill_requires_worker_token_and_rejects_owner_token(self):
        missing = await self.client.post(
            "/api/research/history/backfill/next"
        )
        self.assertEqual(missing.status_code, 401)

        owner = await self.client.post(
            "/api/research/history/backfill/next",
            headers={"X-Hamrah-Token": "owner-boundary-test-token"},
        )
        self.assertEqual(owner.status_code, 401)

        wrong = await self.client.post(
            "/api/research/history/backfill/next",
            headers={"X-Research-Token": "wrong-worker-token"},
        )
        self.assertEqual(wrong.status_code, 401)

    async def test_backfill_short_history_does_not_advance_progress(self):
        with patch.object(
            api, "fetch_coinbase_history", new=AsyncMock(return_value=[])
        ) as fetch:
            response = await self.client.post(
                "/api/research/history/backfill/next",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(fetch.await_count, 1)
        args = fetch.await_args.args
        kwargs = fetch.await_args.kwargs
        self.assertIn(args[0], ("BTCUSD", "ETHUSD"))
        self.assertIn(args[1], ("1h", "1d"))
        self.assertEqual(args[2], 90)
        self.assertEqual(kwargs["end_days_ago"], 0)

        with api.db() as con:
            rows = con.execute(
                """SELECT next_segment_index, status
                   FROM research_history_backfill_progress
                   WHERE status='error'"""
            ).fetchall()
            candle_count = con.execute(
                "SELECT COUNT(*) AS count FROM historical_market_candles"
            ).fetchone()["count"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["next_segment_index"], 0)
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(candle_count, 0)

    async def test_backfill_unexpected_provider_error_does_not_advance_progress(self):
        with patch.object(
            api, "fetch_coinbase_history",
            new=AsyncMock(side_effect=RuntimeError("unexpected provider failure")),
        ):
            response = await self.client.post(
                "/api/research/history/backfill/next",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )

        self.assertEqual(response.status_code, 500)

        with api.db() as con:
            rows = con.execute(
                """SELECT next_segment_index, status, last_error
                   FROM research_history_backfill_progress
                   WHERE status='error'"""
            ).fetchall()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["next_segment_index"], 0)
        self.assertEqual(rows[0]["status"], "error")
        self.assertIn("unexpected provider failure", rows[0]["last_error"])

    async def test_backfill_success_stores_one_segment_and_advances_once(self):
        from datetime import datetime, timedelta, timezone
        interval_seconds = {"1h": 3600, "1d": 86400}
        now = datetime.now(timezone.utc)

        async def fake_fetch(symbol, interval, days, end_days_ago=0):
            step = interval_seconds[interval]
            aligned_now = datetime.fromtimestamp(int(now.timestamp() // step) * step, tz=timezone.utc)
            candles = []
            for index in range(90):
                timestamp = aligned_now - timedelta(seconds=step * (90 - index))
                candles.append({
                    "timestamp": timestamp.isoformat(),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 10.0,
                })
            return candles

        with patch.object(
            api, "fetch_coinbase_history", new=AsyncMock(side_effect=fake_fetch)
        ) as fetch:
            response = await self.client.post(
                "/api/research/history/backfill/next",
                headers={"X-Research-Token": "worker-boundary-test-token"},
                json={"symbol": "XRPUSD", "interval": "4h", "days": 730},
            )

        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertIn(result["symbol"], ("BTCUSD", "ETHUSD"))
        self.assertIn(result["interval"], ("1h", "1d"))
        self.assertEqual(result["segment_index"], 0)
        self.assertEqual(result["segments_completed"], 1)
        self.assertEqual(result["requested_days"], 90)
        self.assertEqual(result["end_days_ago"], 0)
        self.assertTrue(result["research_only"])
        self.assertFalse(result["live_trading"])
        self.assertEqual(fetch.await_count, 1)

        with api.db() as con:
            progress = con.execute(
                """SELECT next_segment_index, status
                   FROM research_history_backfill_progress
                   WHERE symbol=? AND interval=?""",
                (result["symbol"], result["interval"]),
            ).fetchone()
            stored = con.execute(
                """SELECT COUNT(*) AS count FROM historical_market_candles
                   WHERE symbol=? AND interval=?""",
                (result["symbol"], result["interval"]),
            ).fetchone()["count"]

        self.assertEqual(progress["next_segment_index"], 1)
        self.assertEqual(progress["status"], "pending")
        self.assertEqual(stored, 90)



    async def test_backfill_insert_failure_rolls_back_progress_atomically(self):
        from datetime import datetime, timedelta, timezone

        interval_seconds = {"1h": 3600, "1d": 86400}
        now = datetime.now(timezone.utc)

        async def fake_fetch(symbol, interval, days, end_days_ago=0):
            step = interval_seconds[interval]
            aligned_now = datetime.fromtimestamp(int(now.timestamp() // step) * step, tz=timezone.utc)
            return [
                {
                    "timestamp": (
                        aligned_now - timedelta(seconds=step * (90 - index))
                    ).isoformat(),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 10.0,
                }
                for index in range(90)
            ]

        with api.db() as con:
            con.execute("""
                CREATE TRIGGER fail_backfill_insert
                BEFORE INSERT ON historical_market_candles
                BEGIN
                    SELECT RAISE(ABORT, 'forced backfill insert failure');
                END
            """)

        with patch.object(
            api, "fetch_coinbase_history",
            new=AsyncMock(side_effect=fake_fetch),
        ) as fetch:
            with self.assertRaises(sqlite3.IntegrityError):
                await self.client.post(
                    "/api/research/history/backfill/next",
                    headers={
                        "X-Research-Token": "worker-boundary-test-token"
                    },
                )

        self.assertEqual(fetch.await_count, 1)
        symbol, interval = fetch.await_args.args[:2]

        with api.db() as con:
            progress = con.execute(
                """SELECT next_segment_index, status
                   FROM research_history_backfill_progress
                   WHERE symbol=? AND interval=?""",
                (symbol, interval),
            ).fetchone()
            stored = con.execute(
                """SELECT COUNT(*) AS count
                   FROM historical_market_candles
                   WHERE symbol=? AND interval=?""",
                (symbol, interval),
            ).fetchone()["count"]

        self.assertIsNotNone(progress)
        self.assertEqual(progress["next_segment_index"], 0)
        self.assertEqual(progress["status"], "pending")
        self.assertEqual(stored, 0)


class OwnerSessionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "owner_sessions.sqlite3")
        api.init_db()
        self.env_patcher = patch.dict(
            "os.environ", {"AI_DASHBOARD_TOKEN": "session-bootstrap-owner-key"}
        )
        self.env_patcher.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="https://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env_patcher.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    async def test_owner_key_exchanges_for_http_only_session_and_revokes(self):
        created = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-bootstrap-owner-key"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["authenticated"])
        cookie = created.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", cookie)
        self.assertIn("secure", cookie)
        self.assertIn("samesite=none", cookie)
        self.assertIn("partitioned", cookie)
        self.assertIn("__host-hamrah_owner_session", cookie)

        # The short-lived cookie alone must unlock protected owner routes.
        protected = await self.client.get("/api/risk/config")
        self.assertEqual(protected.status_code, 200, protected.text)

        revoked = await self.client.delete(
            "/api/auth/session",
            headers={"Origin": "https://jakshilton-ai.github.io"},
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)

        denied = await self.client.get("/api/risk/config")
        self.assertEqual(denied.status_code, 401)


    async def test_cookie_session_rejects_untrusted_origin_on_mutations(self):
        created = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-bootstrap-owner-key"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/risk/check",
            json={
                "balance": 1000,
                "entry": 100,
                "stop_loss": 99,
                "size": 1,
                "max_risk_pct": 1,
            },
            headers={"Origin": "https://attacker.invalid"},
        )
        self.assertEqual(response.status_code, 403)

    async def test_session_creation_rejects_invalid_owner_key(self):
        response = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "not-the-owner-key"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("hamrah_owner_session", response.headers.get("set-cookie", ""))


class WorkerPaperDecisionAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "worker_paper_decision.sqlite3")
        api.init_db()
        self.env_patcher = patch.dict(
            "os.environ",
            {
                "AI_DASHBOARD_TOKEN": "worker-paper-owner-token",
                "AI_WORKER_TOKEN": "worker-paper-worker-token",
            },
        )
        self.env_patcher.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env_patcher.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    async def test_worker_can_request_proposal_but_cannot_unlock_owner_apis(self):
        with patch.object(api, "monitor_paper_trades", new=AsyncMock(return_value={
            "checked": 0, "closed": [], "failed": [], "skipped": [], "healthy": True,
        })), patch.object(api, "scan_strategies", new=AsyncMock(return_value={
            "selection": {"mode": "no_eligible_candidate"}, "best": None,
        })):
            response = await self.client.post(
                "/api/paper/auto-cycle",
                headers={"X-Research-Token": "worker-paper-worker-token"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["action"], "ai_selection_required")
        self.assertNotIn("paper_trade_created", response.json())

        owner_only = await self.client.get(
            "/api/risk/config",
            headers={"X-Research-Token": "worker-paper-worker-token"},
        )
        self.assertEqual(owner_only.status_code, 401)
