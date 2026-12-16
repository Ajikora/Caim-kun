import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs import media


def synthetic_probe(output, rc=0):
    proc = Mock(returncode=rc)
    proc.communicate = AsyncMock(return_value=(output, b""))
    return patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc))


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_keeps_valid_download_among_unknown_entries(self):
        cog = Mock()
        cog._gdl_base_cmd.return_value = []
        output = b'[null, [3, "https://example.test/a.jpg", {"_http_headers": {"X-Page": "1"}}]]'
        with synthetic_probe(output):
            entries, _, _ = await media.MediaCog.resolve_gallery_dl(cog, "https://example.test/post")
        self.assertEqual(entries, [(["https://example.test/a.jpg"], {"X-Page": "1"})])

    async def test_unexpected_json_shape_allows_fallback(self):
        cog = Mock()
        cog._gdl_base_cmd.return_value = []
        for data in (b"null", b"42", b"{}", b"invalid"):
            with self.subTest(data=data), synthetic_probe(data):
                result = await media.MediaCog.resolve_gallery_dl(cog, "https://example.test/post")
                self.assertEqual(result, ([], None, None))
