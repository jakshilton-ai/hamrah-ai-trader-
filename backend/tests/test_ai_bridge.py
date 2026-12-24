import unittest
from unittest.mock import patch

import httpx
from httpx import AsyncClient as RealAsyncClient

from ai_bridge import worker_config, worker_health


class WorkerHealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_config_trims_url_and_token(self):
        with patch.dict("os.environ", {
            "AI_WORKER_URL": " https://bridge.example/ ",
            "AI_WORKER_TOKEN": " secret-token ",
        }):
            self.assertEqual(worker_config(), ("https://bridge.example", "secret-token"))

    async def test_health_returns_worker_payload(self):
        def handler(request):
            self.assertEqual(str(request.url), "https://bridge.example/health")
            self.assertEqual(request.headers["Authorization"], "Bearer secret-token")
            return httpx.Response(200, json={
                "status": "ok", "ollama": "connected",
                "forecast_status": "loaded", "forecast_model": "chronos-test",
            })

        with patch.dict("os.environ", {
            "AI_WORKER_URL": "https://bridge.example",
            "AI_WORKER_TOKEN": "secret-token",
        }), patch("ai_bridge.httpx.AsyncClient", side_effect=lambda **kwargs:
                 RealAsyncClient(transport=httpx.MockTransport(handler), **kwargs)):
            result = await worker_health()

        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["ollama"], "connected")
        self.assertEqual(result["forecast_status"], "loaded")

    async def test_timeout_has_safe_actionable_message(self):
        def handler(request):
            raise httpx.ReadTimeout("sensitive transport detail", request=request)

        with patch.dict("os.environ", {
            "AI_WORKER_URL": "https://bridge.example",
            "AI_WORKER_TOKEN": "secret-token",
        }), patch("ai_bridge.httpx.AsyncClient", side_effect=lambda **kwargs:
                 RealAsyncClient(transport=httpx.MockTransport(handler), **kwargs)):
            result = await worker_health()

        self.assertEqual(result["status"], "unreachable")
        self.assertIn("timed out", result["message"].lower())
        self.assertNotIn("sensitive", result["message"])


if __name__ == "__main__":
    unittest.main()
