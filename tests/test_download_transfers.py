import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from cogs import media

real_sleep = asyncio.sleep


def body_of(name):
    return f"content of {name} ".encode() * 10_000


class DownloadTransferTests(unittest.IsolatedAsyncioTestCase):
    """Downloads over real HTTP from a local server that can break off a response."""

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        app = web.Application()
        app.router.add_get("/{kind}/{name}", self.answer)
        self.server = TestServer(app)
        self.addAsyncCleanup(self.server.close)
        await self.server.start_server()

    async def answer(self, request):
        kind, name = request.match_info["kind"], request.match_info["name"]
        body = b"" if kind == "empty" else body_of(name)
        response = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
        if kind != "unsized":
            response.content_length = len(body)
        await response.prepare(request)
        if kind == "cut":
            await response.write(body[: len(body) // 2])
            request.transport.close()
            return response
        await response.write(body)
        return response

    async def download(self, *paths):
        entries = [([str(self.server.make_url(path))], {}) for path in paths]
        async with aiohttp.ClientSession() as session:
            cog = Mock(spec=media.MediaCog, cookies_file=self.folder / "missing")
            cog.get_http_session.return_value = session
            # Retry at once instead of after half a second
            with patch.object(asyncio, "sleep", lambda delay: real_sleep(0)):
                return await media.MediaCog.parallel_download_urls(
                    cog, entries, self.folder, Mock(update=AsyncMock())
                )

    async def test_a_cut_connection_leaves_no_file(self):
        self.assertEqual(await self.download("/cut/a.jpg"), [])
        self.assertEqual(list(self.folder.iterdir()), [])

    async def test_a_gallery_keeps_every_complete_file(self):
        names = [f"{number}.jpg" for number in range(8)]
        files = await self.download(*(f"/{'cut' if name == '3.jpg' else 'whole'}/{name}" for name in names))

        expected = {f"000{name}": body_of(name) for name in names if name != "3.jpg"}
        self.assertEqual({file.name: file.read_bytes() for file in files}, expected)
        self.assertEqual({file.name for file in self.folder.iterdir()}, set(expected))

    async def test_empty_and_oversized_responses_leave_no_file(self):
        with patch.object(media, "MAX_DOWNLOAD_BYTES", 100_000):
            self.assertEqual(await self.download("/empty/a.jpg", "/unsized/b.jpg"), [])
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
