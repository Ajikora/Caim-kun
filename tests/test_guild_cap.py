import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs import media


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_guild_limit_smaller_than_dm_default(self):
        cog = Mock(download_semaphore=asyncio.Semaphore(2), deleted_sources=set(), record_bot_message=AsyncMock())
        cog.resolve_gallery_dl = AsyncMock(return_value=([(["synthetic"], {})], None, None))
        async def download(entries, folder, tracker):
            path = folder / "clip.mp4"
            path.write_bytes(b"x" * 101)
            return [path]

        cog.parallel_download_urls = download
        message = Mock(id=1, add_reaction=AsyncMock(), remove_reaction=AsyncMock(),
                       edit=AsyncMock(), reply=AsyncMock())
        message.channel.send = AsyncMock()
        message.reply.return_value.edit = AsyncMock()
        message.guild.filesize_limit = 100
        message.author.id = 1
        message.author.display_name = "tester"
        with patch.object(media, "compress_video_to_limit", AsyncMock(return_value=None)) as compress:
            await media.MediaCog.handle_url(cog, message, "https://example.test/post", False)
        message.channel.send.assert_not_awaited()
        message.reply.assert_awaited_once()
        message.reply.return_value.edit.assert_awaited_once()
        compress.assert_awaited_once()
        self.assertEqual(compress.await_args.args[1], 85)
        expected = {
            template.format(user="tester", limit=1)
            for pool in media.CAIM_DIALOGUE.values() for template in pool["too_large"]
        }
        self.assertIn(message.reply.return_value.edit.await_args.kwargs["content"], expected)
