import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import main as api


class OwnerMemoryAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_settings = (api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH)
        api.DATABASE_URL = ""
        api.USE_POSTGRES = False
        api.DB_PATH = str(Path(self.tmp.name) / "owner_memory.sqlite3")
        api.init_db()
        self.env = patch.dict("os.environ", {"AI_DASHBOARD_TOKEN": "owner-memory-test-token"})
        self.env.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        )
        self.headers = {"X-Hamrah-Token": "owner-memory-test-token"}

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()
        api.DATABASE_URL, api.USE_POSTGRES, api.DB_PATH = self.original_settings
        self.tmp.cleanup()

    async def test_owner_can_create_list_and_delete_private_memory(self):
        payload = {
            "category": "instruction",
            "title": "Trading safety",
            "content": "Live trading must remain disabled.",
        }
        created = await self.client.post("/api/owner/memory", json=payload, headers=self.headers)
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["stored"])
        memory_id = created.json()["id"]

        listed = await self.client.get("/api/owner/memory", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 1)
        self.assertEqual(listed.json()["items"][0]["content"], payload["content"])

        deleted = await self.client.delete(
            f"/api/owner/memory/{memory_id}", headers=self.headers
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(deleted.json()["deleted"])

        empty = await self.client.get("/api/owner/memory", headers=self.headers)
        self.assertEqual(empty.json()["total"], 0)

    async def test_owner_memory_rejects_unauthenticated_access(self):
        response = await self.client.get("/api/owner/memory")
        self.assertEqual(response.status_code, 401)

    async def test_owner_memory_rejects_invalid_category_and_blank_content(self):
        invalid_category = await self.client.post(
            "/api/owner/memory",
            json={"category": "secret", "title": "x", "content": "y"},
            headers=self.headers,
        )
        self.assertEqual(invalid_category.status_code, 422)

        blank_content = await self.client.post(
            "/api/owner/memory",
            json={"category": "note", "title": "x", "content": "   "},
            headers=self.headers,
        )
        self.assertEqual(blank_content.status_code, 422)


if __name__ == "__main__":
    unittest.main()
