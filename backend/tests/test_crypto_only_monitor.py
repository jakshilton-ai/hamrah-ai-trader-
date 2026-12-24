import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import main as api


class CryptoOnlyPaperMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_archived_markets_are_never_queried_or_auto_managed(self):
        for market, symbol in (("Gold", "XAUUSD"), ("Forex", "EURUSD")):
            with self.subTest(market=market):
                class FakeResult:
                    def fetchall(self):
                        return [{"id": 17, "market": market, "symbol": symbol,
                                 "side": "long", "entry": 100.0,
                                 "stop_loss": 95.0, "created_at": "2026-12-24T00:00:00+00:00",
                                 "max_hold_minutes": 1440, "auto_manage": 1}]

                class FakeConnection:
                    def execute(self, query, params=()):
                        return FakeResult()

                @contextmanager
                def fake_db():
                    yield FakeConnection()

                with (
                    patch.object(api, "db", fake_db),
                    patch.object(api, "authorize_dashboard", lambda token: None),
                    patch.object(api, "crypto_price", new=AsyncMock()) as crypto_price,
                    patch.object(api, "gold_price", new=AsyncMock()) as gold_price,
                    patch.object(api, "forex_price", new=AsyncMock()) as forex_price,
                ):
                    result = await api.monitor_paper_trades()

                self.assertEqual(result["skipped"], [
                    {"id": 17, "reason": "market_disabled_crypto_only"}
                ])
                self.assertEqual(result["closed"], [])
                crypto_price.assert_not_awaited()
                gold_price.assert_not_awaited()
                forex_price.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
