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

        with patch.object(relay.asyncio, "sleep", new=AsyncMock()):
            with patch.object(
                relay.asyncio,
                "wait_for",
                new=AsyncMock(side_effect=asyncio.TimeoutError),
            ):
                with self.assertRaises(asyncio.TimeoutError):
                    await relay.heartbeat_loop(ws, asyncio.Lock(), ack)

        ws.send.assert_awaited_once()
        ws.close.assert_awaited_once_with(
            code=1011,
            reason="Relay heartbeat acknowledgement failed",
        )


if __name__ == "__main__":
    unittest.main()
