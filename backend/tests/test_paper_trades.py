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


class HttpOnlyOwnerSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="https://test",
        )
        self.token_patcher = patch.dict(
            "os.environ", {"AI_DASHBOARD_TOKEN": "session-test-token"}
        )
        self.token_patcher.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.token_patcher.stop()

    async def test_login_issues_http_only_secure_cookie_and_cookie_authorizes_api(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-test-token"},
        )
        self.assertEqual(login.status_code, 200, login.text)
        cookie = self.client.cookies.get("hamrah_owner_session")
        self.assertTrue(cookie)
        set_cookie = login.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie)
        self.assertIn("secure", set_cookie)
        self.assertIn("samesite=none", set_cookie)

        config = await self.client.get("/api/risk/config")
        self.assertEqual(config.status_code, 200, config.text)
        self.assertFalse(config.json()["live_trading"])

    async def test_invalid_token_cannot_create_session(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "wrong-token"},
        )
        self.assertEqual(login.status_code, 401)
        self.assertIsNone(self.client.cookies.get("hamrah_owner_session"))

    async def test_logout_revokes_browser_session(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-test-token"},
        )
        self.assertEqual(login.status_code, 200)
        logout = await self.client.post("/api/auth/logout")
        self.assertEqual(logout.status_code, 200)
        config = await self.client.get("/api/risk/config")
        self.assertEqual(config.status_code, 401)

    async def test_expired_or_tampered_session_is_rejected(self):
        self.client.cookies.set(
            "hamrah_owner_session", "1.not-a-valid-signature", domain="test", path="/"
        )
        config = await self.client.get("/api/risk/config")
        self.assertEqual(config.status_code, 401)
