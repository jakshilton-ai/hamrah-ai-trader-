import asyncio
import unittest
from pydantic import ValidationError

import main as api


class CryptoOnlyMarketModeTests(unittest.TestCase):
    def test_strategy_schema_rejects_non_crypto(self):
        with self.assertRaises(ValidationError):
            api.StrategyRequest(symbol="XAUUSD")

    def test_backtest_schema_rejects_non_crypto(self):
        with self.assertRaises(ValidationError):
            api.BacktestRequest(symbol="EURUSD")

    def test_paper_trade_schema_rejects_non_crypto_market(self):
        with self.assertRaises(ValidationError):
            api.PaperTradeRequest(
                balance=1000, entry=100, stop_loss=95, size=1,
                market="Gold", symbol="XAUUSD", side="long"
            )

    def test_paper_trade_schema_accepts_crypto_display_symbol(self):
        trade = api.PaperTradeRequest(
            balance=1000, entry=100, stop_loss=95, size=1,
            market="Crypto", symbol="BTC/USD", side="long"
        )
        self.assertEqual(trade.market, "Crypto")
        self.assertEqual(trade.symbol, "BTC/USD")

    def test_candle_endpoint_rejects_gold_before_network_access(self):
        with self.assertRaises(api.HTTPException) as raised:
            asyncio.run(api.market_klines(symbol="XAUUSD", interval="1h", limit=128))
        self.assertEqual(raised.exception.status_code, 422)

    def test_candle_endpoint_rejects_forex_before_network_access(self):
        with self.assertRaises(api.HTTPException) as raised:
            asyncio.run(api.market_klines(symbol="EURUSD", interval="1h", limit=128))
        self.assertEqual(raised.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
