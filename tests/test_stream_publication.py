import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from cogs import media

# The responses are simulated, so nothing connects to this address. As a public IP
# address it passes the bot's address check without a DNS lookup.
SITE = "https://1.1.1.1"


class MediaLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_uses_the_successful_responses_media_type(self):
        async def interrupted(size):
            yield b"partial"
            raise OSError("interrupted")

        async def complete(size):
            yield b"complete"

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            cog = Mock(cookies_file=folder / "missing", spec=media.MediaCog)
            requests = []
            for content_type, chunks in (("image/jpeg", interrupted), ("image/png", complete)):
                response = Mock(status=200, headers={"Content-Type": content_type})
                response.content.iter_chunked = chunks
                request = MagicMock()
                request.__aenter__.return_value = response
                requests.append(request)
            cog.get_http_session.return_value.get.side_effect = requests
            with patch.object(asyncio, "sleep", AsyncMock()):
                result = await media.MediaCog.parallel_download_urls(
                    cog, [([f"{SITE}/clip"], {})], folder, Mock()
                )
            expected = folder / "0000.png"
            self.assertEqual(result, [expected])
            self.assertEqual(list(folder.iterdir()), [expected])
            self.assertEqual(expected.read_bytes(), b"complete")

    def download(self, folder, chunks):
        cog = Mock(cookies_file=folder / "missing", spec=media.MediaCog)
        response = Mock(status=200, headers={"Content-Type": "image/jpeg"})
        response.content.iter_chunked = chunks
        session = Mock()
        session.get.return_value = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        cog.get_http_session.return_value = session
        return media.MediaCog.parallel_download_urls(
            cog, [([f"{SITE}/clip.jpg"], {})], folder, Mock()
        )

    async def test_interrupted_response_is_invisible_to_fallback(self):
        attempts = []

        async def chunks(size):
            attempts.append(size)
            yield b"partial"
            raise OSError("interrupted stream")

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            result = await self.download(folder, chunks)
            self.assertEqual(result, [])
            self.assertEqual(list(folder.glob("*.jpg")), [])
            self.assertEqual(list(folder.glob("*.part")), [])
            self.assertEqual(len(attempts), 2)

    async def test_cancel_during_stream(self):
        for locked in (False, True):
            writing = asyncio.Event()

            async def chunks(size):
                yield b"partial"
                writing.set()
                await asyncio.Future()

            with self.subTest(locked=locked), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                task = asyncio.create_task(self.download(folder, chunks))
                await asyncio.wait_for(writing.wait(), 2)
                partial, = folder.glob("*.part")
                if locked:
                    with patch.object(Path, "unlink", side_effect=PermissionError("locked")), self.assertLogs("caim.media", "WARNING"):
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(task, 2)
                else:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 2)
                self.assertEqual(partial.exists(), locked)
                self.assertEqual(list(folder.glob("*.jpg")), [])

    async def test_failed_unlink_keeps_original_retry_diagnostic(self):
        async def chunks(size):
            yield b"partial"
            raise OSError("stream interrupted")

        with tempfile.TemporaryDirectory() as directory, patch.object(
            Path, "unlink", side_effect=PermissionError("locked")
        ), patch.object(asyncio, "sleep", AsyncMock()), self.assertLogs("caim.media", "INFO") as logs:
            self.assertEqual(await self.download(Path(directory), chunks), [])
            retries = [line for line in logs.output if "Fetch attempt" in line]
            self.assertEqual(len(retries), 2)
            self.assertTrue(all("OSError: stream interrupted" in line for line in retries))
