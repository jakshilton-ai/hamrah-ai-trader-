import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import cloudflare_relay as relay


class HeartbeatLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_acknowledged_heartbeat_keeps_connection_open(self):
        ack = asyncio.Event()
        ws = AsyncMock()
        ws.send.side_effect = lambda _message: ack.set()

        with patch.object(
            relay.asyncio,
            "sleep",
            new=AsyncMock(side_effect=[None, asyncio.CancelledError]),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await relay.heartbeat_loop(ws, asyncio.Lock(), ack)

        ws.send.assert_awaited_once()
        ws.close.assert_not_awaited()

    async def test_missing_ack_closes_connection_and_raises_timeout(self):
        ack = asyncio.Event()
        ws = AsyncMock()

        async def raise_timeout(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError

        with patch.object(relay.asyncio, "sleep", new=AsyncMock()):
            with patch.object(relay.asyncio, "wait_for", new=raise_timeout):
                with self.assertRaises(asyncio.TimeoutError):
                    await relay.heartbeat_loop(ws, asyncio.Lock(), ack)

        ws.send.assert_awaited_once()
        ws.close.assert_awaited_once_with(
            code=1011,
            reason="Relay heartbeat acknowledgement failed",
        )


class RelayRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unsupported_path_without_local_request(self):
        client = AsyncMock()
        ws = AsyncMock()

        await relay.handle_packet(
            {"type": "request", "id": "req-1", "path": "/trade/order", "method": "POST"},
            client, ws, asyncio.Lock(),
        )

        client.request.assert_not_awaited()
        packet = __import__("json").loads(ws.send.await_args.args[0])
        self.assertEqual(packet["status"], 400)
        self.assertFalse(packet["body"]["live_trading"])

    async def test_forwards_allowed_post_with_local_bearer_token(self):
        from unittest.mock import Mock
        import json

        client = AsyncMock()
        response = Mock(status_code=200, text="")
        response.json.return_value = {"ok": True}
        client.request.return_value = response
        ws = AsyncMock()

        with patch.object(relay, "LOCAL_TOKEN", "local-test-token"):
            await relay.handle_packet(
                {
                    "type": "request", "id": "req-2", "path": "/ollama/chat",
                    "method": "POST", "payload": {"message": "hello"},
                },
                client, ws, asyncio.Lock(),
            )

        client.request.assert_awaited_once_with(
            "POST", relay.LOCAL_URL + "/ollama/chat",
            json={"message": "hello"},
            headers={"Authorization": "Bearer local-test-token"},
        )
        packet = json.loads(ws.send.await_args.args[0])
        self.assertEqual(packet["status"], 200)
        self.assertEqual(packet["body"], {"ok": True})

    async def test_health_request_uses_get_without_json_body(self):
        from unittest.mock import Mock
        import json

        client = AsyncMock()
        response = Mock(status_code=200, text="")
        response.json.return_value = {"status": "ok", "live_trading": False}
        client.request.return_value = response
        ws = AsyncMock()

        with patch.object(relay, "LOCAL_TOKEN", "local-test-token"):
            await relay.handle_packet(
                {"type": "request", "id": "req-3", "path": "/health", "method": "GET"},
                client, ws, asyncio.Lock(),
            )

        client.request.assert_awaited_once_with(
            "GET", relay.LOCAL_URL + "/health", json=None,
            headers={"Authorization": "Bearer local-test-token"},
        )
        packet = json.loads(ws.send.await_args.args[0])
        self.assertEqual(packet["body"]["status"], "ok")

    async def test_local_failure_returns_generic_502_without_exception_detail(self):
        import json

        client = AsyncMock()
        client.request.side_effect = RuntimeError("private endpoint detail")
        ws = AsyncMock()

        await relay.handle_packet(
            {"type": "request", "id": "req-4", "path": "/health", "method": "GET"},
            client, ws, asyncio.Lock(),
        )

        packet = json.loads(ws.send.await_args.args[0])
        self.assertEqual(packet["status"], 502)
        self.assertNotIn("private endpoint detail", json.dumps(packet))
        self.assertFalse(packet["body"]["live_trading"])

    def test_websocket_url_uses_secure_transport_by_default(self):
        with patch.object(relay, "BRIDGE_URL", "https://bridge.example"):
            self.assertEqual(relay.websocket_url(), "wss://bridge.example/connect")

    def test_websocket_url_rejects_unsupported_scheme(self):
        with patch.object(relay, "BRIDGE_URL", "ftp://bridge.example"):
            with self.assertRaisesRegex(ValueError, "must start with"):
                relay.websocket_url()


if __name__ == "__main__":
    unittest.main()
