import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from cogs import media


class MediaLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def download(self, folder, chunks):
        cog = Mock(cookies_file=folder / "missing", spec=media.MediaCog)
        response = Mock(status=200, headers={"Content-Type": "image/jpeg"})
        response.content.iter_chunked = chunks
        session = Mock()
        session.get.return_value = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        cog.get_http_session.return_value = session
        return media.MediaCog.parallel_download_urls(
            cog, [(["https://example.test/clip.jpg"], {})], folder, Mock()
        )

    async def test_interrupted_response_is_invisible_to_fallback(self):
        async def chunks(size):
            yield b"partial"
            raise OSError("interrupted stream")

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            result = await self.download(folder, chunks)
            self.assertEqual(result, [])
            self.assertEqual(list(folder.glob("*.jpg")), [])
            self.assertEqual(list(folder.glob("*.part")), [])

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
