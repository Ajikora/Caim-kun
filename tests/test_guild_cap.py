import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from cogs import media


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_generic_cover_uses_guild_budget(self):
        message = Mock()
        message.guild.filesize_limit = 100
        cog = Mock(fetch_range_one_cover=AsyncMock(return_value=None))
        self.assertFalse(await media.MediaCog.handle_doujinshi_cover(cog, message, "https://example.test", False))
        self.assertEqual(cog.fetch_range_one_cover.await_args.args[2], 85)
        self.assertTrue(cog.fetch_range_one_cover.await_args.kwargs["write_metadata"])

    async def test_gallery_thumbnail_fallback_respects_cover_budget(self):
        url = "https://example.test/gallery"
        message = Mock(id=1, edit=AsyncMock())
        message.author.id = 2
        cog = Mock(deleted_sources=set(), fetch_range_one_cover=AsyncMock(return_value=None),
                   record_bot_message=AsyncMock())
        session = cog.get_http_session.return_value
        session.post.return_value = MagicMock()
        session.get.return_value = MagicMock()
        session.post.return_value.__aenter__.return_value = Mock(status=200, json=AsyncMock(
            return_value={"gmetadata": [{"thumb": "https://example.test/cover.jpg"}]}
        ))
        message.guild.filesize_limit = 100
        for size in (0, 85, 86, 101):
            async def send(**kwargs):
                if "file" in kwargs:
                    kwargs["file"].close()
            message.channel.send = AsyncMock(side_effect=send)
            consumed = []

            async def chunks(chunk_size):
                for start in range(0, size, 10):
                    consumed.append(start)
                    yield bytes(min(10, size - start))

            response = Mock(status=200, read=AsyncMock(return_value=bytes(size)))
            response.content.iter_chunked = chunks
            session.get.return_value.__aenter__.return_value = response
            with self.subTest(size=size), patch.object(media, "load_cookies_for_host", return_value={}):
                await media.MediaCog.handle_exhentai(cog, message, url, "1", "fixture", False)
                self.assertEqual(cog.fetch_range_one_cover.await_args.args[2], 85)
                message.channel.send.assert_awaited_once()
                self.assertEqual("file" in message.channel.send.await_args.kwargs, size == 85)
                self.assertEqual(consumed, list(range(0, min(size, 90), 10)))
                response.read.assert_not_awaited()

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
