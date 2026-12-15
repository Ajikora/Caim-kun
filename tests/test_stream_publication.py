import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from cogs import media


class MediaLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupted_response_is_invisible_to_fallback(self):
        async def chunks(size):
            yield b"partial"
            raise OSError("interrupted stream")

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            cog = Mock(cookies_file=folder / "missing", spec=media.MediaCog)
            response = Mock(status=200, headers={"Content-Type": "image/jpeg"})
            response.content.iter_chunked = chunks
            session = Mock()
            session.get.return_value = MagicMock()
            session.get.return_value.__aenter__.return_value = response
            cog.get_http_session.return_value = session
            result = await media.MediaCog.parallel_download_urls(
                    cog, [(["https://example.test/clip.jpg"], {})], folder, Mock()
                )
            self.assertEqual(result, [])
            self.assertEqual(list(folder.glob("*.jpg")), [])
