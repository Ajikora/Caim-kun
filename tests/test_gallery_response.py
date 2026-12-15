import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from cogs import media


def synthetic_probe(output, rc=0):
    proc = Mock(returncode=rc)
    proc.communicate = AsyncMock(return_value=(output, b""))
    return patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc))


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_json_shape_allows_fallback(self):
        cog = Mock()
        cog._gdl_base_cmd.return_value = []
        for data in (b"null", b"42", b"{}", b"invalid"):
            with self.subTest(data=data), synthetic_probe(data):
                result = await media.MediaCog.resolve_gallery_dl(cog, "https://example.test/post")
                self.assertEqual(result, ([], None, None))
