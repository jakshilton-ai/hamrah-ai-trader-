import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch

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


    async def test_execution_book_collection_requires_worker_token_and_deduplicates(self):
        sample = {
            "pricebook": {
                "product_id": "BTC-USD",
                "time": "2026-12-25T10:00:00Z",
                "bids": [{"price": "99000", "size": "1.5"}],
                "asks": [{"price": "99100", "size": "2.0"}],
            }
        }

        async def fake_fetch(product_id):
            self.assertEqual(product_id, "BTC-USD")
            return sample

        missing = await self.client.post(
            "/api/research/execution-quality/collect?symbol=BTCUSD"
        )
        self.assertEqual(missing.status_code, 401)

        with patch.object(api, "fetch_coinbase_product_book", new=fake_fetch):
            headers = {"X-Research-Token": "worker-boundary-test-token"}
            first = await self.client.post(
                "/api/research/execution-quality/collect?symbol=BTCUSD",
                headers=headers,
            )
            self.assertEqual(first.status_code, 200, first.text)
            self.assertTrue(first.json()["stored"])
            self.assertEqual(first.json()["bid_levels"], 1)
            self.assertEqual(first.json()["ask_levels"], 1)
            self.assertEqual(first.json()["storage"], "research_only")
            self.assertIs(first.json()["usable_for_execution_decision"], False)

            second = await self.client.post(
                "/api/research/execution-quality/collect?symbol=BTCUSD",
                headers=headers,
            )
            self.assertEqual(second.status_code, 200, second.text)
            self.assertFalse(second.json()["stored"])

        with api.db() as con:
            rows = con.execute(
                "SELECT COUNT(*) AS total FROM market_observations "
                "WHERE observation_type='execution_quality_order_book'"
            ).fetchone()
        self.assertEqual(rows["total"], 1)

    async def test_research_order_book_does_not_change_auto_cycle_entry_gate(self):
        sample = {
            "pricebook": {
                "product_id": "BTC-USD",
                "time": "2026-12-25T10:00:00Z",
                "bids": [{"price": "99000", "size": "1.5"}],
                "asks": [{"price": "99100", "size": "2.0"}],
            }
        }

        async def fake_fetch(product_id):
            self.assertEqual(product_id, "BTC-USD")
            return sample

        with patch.object(api, "fetch_coinbase_product_book", new=fake_fetch):
            collected = await self.client.post(
                "/api/research/execution-quality/collect?symbol=BTCUSD",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )

        self.assertEqual(collected.status_code, 200, collected.text)
        self.assertEqual(collected.json()["storage"], "research_only")
        self.assertIs(collected.json()["usable_for_execution_decision"], False)

        candidate = {
            "symbol": "BTCUSD",
            "market": "Crypto",
            "side": "long",
            "entry": 99000,
            "stop_loss": 98000,
            "take_profit": 101000,
            "size": 0.001,
        }
        calls = {"monitor": 0, "scan": 0}

        async def fake_monitor(x_hamrah_token=None):
            calls["monitor"] += 1
            return {"checked": 0, "closed": [], "failed": [], "skipped": [], "healthy": True}

        async def fake_scan(x_hamrah_token=None):
            calls["scan"] += 1
            return {
                "selection": {"mode": "ollama_ai"},
                "best": candidate,
            }

        with api.db() as con:
            trades_before = con.execute(
                "SELECT COUNT(*) AS total FROM paper_trades"
            ).fetchone()["total"]

        with patch.object(api, "monitor_paper_trades", new=fake_monitor), \
             patch.object(api, "scan_strategies", new=fake_scan):
            response = await self.client.post(
                "/api/paper/auto-cycle",
                headers={"X-Hamrah-Token": "owner-boundary-test-token"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["action"], "awaiting_owner_approval")
        self.assertEqual(result["selected"]["symbol"], "BTCUSD")
        self.assertEqual(calls, {"monitor": 1, "scan": 1})

        with api.db() as con:
            trades_after = con.execute(
                "SELECT COUNT(*) AS total FROM paper_trades"
            ).fetchone()["total"]

        self.assertEqual(trades_after, trades_before)

    async def test_execution_book_isolated_from_trade_and_signal_state(self):
        sample = {
            "pricebook": {
                "product_id": "BTC-USD",
                "time": "2026-12-25T10:00:00Z",
                "bids": [{"price": "99000", "size": "1.5"}],
                "asks": [{"price": "99100", "size": "2.0"}],
            }
        }

        async def fake_fetch(product_id):
            self.assertEqual(product_id, "BTC-USD")
            return sample

        with api.db() as con:
            trades_before = con.execute(
                "SELECT COUNT(*) AS total FROM paper_trades"
            ).fetchone()["total"]
            signals_before = con.execute(
                "SELECT COUNT(*) AS total FROM research_signal_snapshots"
            ).fetchone()["total"]

        with patch.object(api, "fetch_coinbase_product_book", new=fake_fetch):
            response = await self.client.post(
                "/api/research/execution-quality/collect?symbol=BTCUSD",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["stored"])
        self.assertEqual(response.json()["storage"], "research_only")
        self.assertIs(response.json()["usable_for_execution_decision"], False)

        memory = await self.client.get(
            "/api/research/memory?limit=100",
            headers={"X-Hamrah-Token": "owner-boundary-test-token"},
        )
        self.assertEqual(memory.status_code, 200, memory.text)
        order_book_items = [
            item for item in memory.json()["items"]
            if item["observation_type"] == "execution_quality_order_book"
        ]
        self.assertTrue(order_book_items)
        self.assertEqual(order_book_items[0]["data"]["storage"], "research_only")
        self.assertIs(
            order_book_items[0]["data"]["usable_for_execution_decision"], False
        )

        with api.db() as con:
            trades_after = con.execute(
                "SELECT COUNT(*) AS total FROM paper_trades"
            ).fetchone()["total"]
            signals_after = con.execute(
                "SELECT COUNT(*) AS total FROM research_signal_snapshots"
            ).fetchone()["total"]

        self.assertEqual(trades_after, trades_before)
        self.assertEqual(signals_after, signals_before)


    async def test_execution_book_collection_rejects_invalid_book(self):
        invalid = {
            "pricebook": {
                "product_id": "ETH-USD",
                "time": "2026-12-25T10:00:00Z",
                "bids": [{"price": "0", "size": "1"}],
                "asks": [{"price": "101", "size": "1"}],
            }
        }

        async def fake_fetch(product_id):
            self.assertEqual(product_id, "ETH-USD")
            return invalid

        with patch.object(api, "fetch_coinbase_product_book", new=fake_fetch):
            response = await self.client.post(
                "/api/research/execution-quality/collect?symbol=ETHUSD",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )
        self.assertEqual(response.status_code, 502)

    async def test_execution_book_invalid_timestamp_uses_server_time(self):
        sample = {
            "pricebook": {
                "product_id": "BTC-USD",
                "time": "not-a-valid-timestamp",
                "bids": [{"price": "99000", "size": "1.5"}],
                "asks": [{"price": "99100", "size": "2.0"}],
            }
        }

        async def fake_fetch(product_id):
            self.assertEqual(product_id, "BTC-USD")
            return sample

        with patch.object(api, "fetch_coinbase_product_book", new=fake_fetch):
            response = await self.client.post(
                "/api/research/execution-quality/collect?symbol=BTCUSD",
                headers={"X-Research-Token": "worker-boundary-test-token"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        observed_at = response.json()["observed_at"]
        parsed = api.datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(parsed.tzinfo, api.timezone.utc)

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
