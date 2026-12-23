import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import main as api


class PaperWalletLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "wallet.sqlite3")
        api.init_db()
        self.auth_patcher = patch.object(api, "authorize_dashboard", lambda token: None)
        self.auth_patcher.start()
        self.env_patcher = patch.dict("os.environ", {"AI_DASHBOARD_TOKEN": "wallet-test-token"})
        self.env_patcher.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.auth_patcher.stop()
        self.env_patcher.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    def headers(self):
        return {"X-Hamrah-Token": "wallet-test-token"}

    def trade_payload(self):
        return {
            "market": "Crypto", "symbol": "BTCUSD", "side": "long",
            "balance": 1, "entry": 100, "stop_loss": 99, "take_profit": 102,
            "size": 1, "max_risk_pct": 1, "auto_manage": False
        }

    async def test_wallet_starts_with_virtual_units_and_no_live_capabilities(self):
        response = await self.client.get("/api/paper/wallet", headers=self.headers())
        self.assertEqual(response.status_code, 200, response.text)
        wallet = response.json()
        self.assertEqual(wallet["wallet_type"], "paper")
        self.assertEqual(wallet["currency"], "VUNIT")
        self.assertEqual(wallet["initial_balance"], 10000)
        self.assertEqual(wallet["balance"], 10000)
        self.assertEqual(wallet["available_balance"], 10000)
        self.assertFalse(wallet["live_trading"])
        self.assertFalse(wallet["deposits_enabled"])
        self.assertFalse(wallet["withdrawals_enabled"])

    async def test_trade_risk_uses_wallet_balance_and_close_updates_ledger_once(self):
        opened = await self.client.post(
            "/api/paper/trades", json=self.trade_payload(), headers=self.headers()
        )
        self.assertEqual(opened.status_code, 200, opened.text)
        trade_id = opened.json()["id"]
        self.assertEqual(opened.json()["risk"]["risk_pct"], 0.01)

        wallet = (await self.client.get(
            "/api/paper/wallet", headers=self.headers()
        )).json()
        self.assertEqual(wallet["reserved_risk"], 1)
        self.assertEqual(wallet["available_balance"], 9999)

        closed = await self.client.post(
            f"/api/paper/trades/{trade_id}/close",
            json={"exit_price": 101, "reason": "test"},
            headers=self.headers()
        )
        self.assertEqual(closed.status_code, 200, closed.text)
        wallet = (await self.client.get(
            "/api/paper/wallet", headers=self.headers()
        )).json()
        self.assertEqual(wallet["balance"], 10001)
        self.assertEqual(wallet["realized_pnl"], 1)
        self.assertEqual(wallet["reserved_risk"], 0)
        self.assertEqual(wallet["ledger_entries"], 1)
        self.assertEqual(wallet["entries"][0]["trade_id"], trade_id)

    async def test_wallet_endpoint_requires_owner_authentication(self):
        response = await self.client.get("/api/paper/wallet")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
