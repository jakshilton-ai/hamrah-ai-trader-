import unittest

from order_book_collector import collect_public_order_book


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def get(self, url, params):
        self.calls.append((url, params))
        return FakeResponse(self.payload)


class OrderBookCollectorTests(unittest.IsolatedAsyncioTestCase):
    def payload(self):
        return {"pricebook": {
            "product_id": "BTC-USD",
            "bids": [{"price": "99", "size": "2"}, {"price": "98", "size": "3"}],
            "asks": [{"price": "101", "size": "4"}, {"price": "102", "size": "5"}],
        }, "sequence": 123}

    async def test_collects_allowlisted_public_book_and_marks_receipt_time(self):
        client = FakeClient(self.payload())
        result = await collect_public_order_book(
            client, "btcusd", observed_at="2026-12-25T10:00:00Z"
        )
        self.assertEqual(client.calls[0][1], {"product_id": "BTC-USD", "limit": 50})
        self.assertEqual(result["symbol"], "BTCUSD")
        self.assertEqual(result["timestamp_basis"], "client_received_utc")
        self.assertEqual(result["bids"][0], [99.0, 2.0])
        self.assertEqual(result["sequence"], 123)

    async def test_eth_mapping(self):
        payload = self.payload()
        payload["pricebook"]["product_id"] = "ETH-USD"
        client = FakeClient(payload)
        result = await collect_public_order_book(client, "ETHUSD")
        self.assertEqual(result["product_id"], "ETH-USD")

    async def test_rejects_symbols_outside_allowlist_before_network(self):
        client = FakeClient(self.payload())
        with self.assertRaises(ValueError):
            await collect_public_order_book(client, "SOLUSD")
        self.assertEqual(client.calls, [])

    async def test_rejects_crossed_or_unsorted_book(self):
        payload = self.payload()
        payload["pricebook"]["asks"][0]["price"] = "98"
        with self.assertRaises(ValueError):
            await collect_public_order_book(FakeClient(payload), "BTCUSD")
        payload = self.payload()
        payload["pricebook"]["bids"].reverse()
        with self.assertRaises(ValueError):
            await collect_public_order_book(FakeClient(payload), "BTCUSD")

    async def test_rejects_nonfinite_and_naive_timestamp(self):
        payload = self.payload()
        payload["pricebook"]["bids"][0]["size"] = "nan"
        with self.assertRaises(ValueError):
            await collect_public_order_book(FakeClient(payload), "BTCUSD")
        with self.assertRaises(ValueError):
            await collect_public_order_book(
                FakeClient(self.payload()), "BTCUSD", observed_at="2026-12-25T10:00:00"
            )

    async def test_rejects_mismatched_product(self):
        payload = self.payload()
        payload["pricebook"]["product_id"] = "ETH-USD"
        with self.assertRaises(ValueError):
            await collect_public_order_book(FakeClient(payload), "BTCUSD")


if __name__ == "__main__":
    unittest.main()
