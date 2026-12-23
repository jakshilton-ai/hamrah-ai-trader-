import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import main as api


class OwnerSessionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        self.original_cors_origins = api.CORS_ORIGINS.copy()
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "owner_sessions.sqlite3")
        api.init_db()
        self.env = patch.dict("os.environ", {
            "AI_DASHBOARD_TOKEN": "session-test-owner-key",
            "CORS_ORIGINS": "https://dashboard.example",
        })
        self.env.start()
        api.CORS_ORIGINS = ["https://dashboard.example"]
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="https://api.example",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        api.CORS_ORIGINS = self.original_cors_origins
        self.tmp.cleanup()

    async def test_owner_key_bootstraps_httponly_session_and_cookie_auth_works(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-test-owner-key"},
        )
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["authenticated"])
        set_cookie = login.headers.get("set-cookie", "")
        self.assertIn(api.OWNER_SESSION_COOKIE, set_cookie)
        self.assertIn("httponly", set_cookie.lower())
        self.assertIn("secure", set_cookie.lower())
        self.assertIn("samesite=none", set_cookie.lower())
        self.assertIn("partitioned", set_cookie.lower())

        status = await self.client.get("/api/auth/session")
        self.assertEqual(status.status_code, 200, status.text)
        self.assertTrue(status.json()["authenticated"])

        protected = await self.client.get("/api/owner/memory")
        self.assertEqual(protected.status_code, 200, protected.text)

    async def test_dashboard_is_served_from_api_origin(self):
        dashboard = await self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("HAMRAH PRIME", dashboard.text)
        self.assertEqual(dashboard.headers.get("cache-control"), "no-store")

        manifest = await self.client.get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertIn("application/manifest+json", manifest.headers.get("content-type", ""))

    async def test_wrong_owner_key_cannot_create_session(self):
        response = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "wrong-owner-key"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_logout_revokes_session_and_clears_cookie(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-test-owner-key"},
        )
        self.assertEqual(login.status_code, 200, login.text)

        logout = await self.client.delete(
            "/api/auth/session",
            headers={"Origin": "https://dashboard.example"},
        )
        self.assertEqual(logout.status_code, 200, logout.text)
        self.assertFalse(logout.json()["authenticated"])

        status = await self.client.get("/api/auth/session")
        self.assertEqual(status.status_code, 401)

        protected = await self.client.get("/api/owner/memory")
        self.assertEqual(protected.status_code, 401)

    async def test_cookie_authenticated_mutation_requires_allowed_origin(self):
        login = await self.client.post(
            "/api/auth/session",
            headers={"X-Hamrah-Token": "session-test-owner-key"},
        )
        self.assertEqual(login.status_code, 200, login.text)

        rejected = await self.client.post(
            "/api/owner/memory",
            json={"category": "note", "title": "test", "content": "test"},
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(rejected.status_code, 403)

        accepted = await self.client.post(
            "/api/owner/memory",
            json={"category": "note", "title": "test", "content": "test"},
            headers={"Origin": "https://dashboard.example"},
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)


if __name__ == "__main__":
    unittest.main()
