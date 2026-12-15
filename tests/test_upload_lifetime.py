import asyncio
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import AsyncMock, Mock

from cogs import media


class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlapping_updates_share_a_single_reply(self):
        source = Mock()
        reply = Mock(edit=AsyncMock())
        entered = asyncio.Event()
        release = asyncio.Event()

        async def send(*args, **kwargs):
            entered.set()
            await asyncio.wait_for(release.wait(), 2)
            return reply

        source.reply = AsyncMock(side_effect=send)
        tracker = media.StatusTracker(source)
        first = asyncio.create_task(tracker.update("starting", force=True))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(tracker.update("uploading", force=True))
        release.set()
        await asyncio.gather(first, second)
        self.assertEqual(source.reply.await_count, 1)
        reply.edit.assert_awaited_once_with(content="uploading", view=None)

    async def test_identical_requests_isolate_files_when_one_upload_fails(self):
        cog = Mock(download_semaphore=asyncio.Semaphore(2), deleted_sources=set(), record_bot_message=AsyncMock())
        cog.resolve_gallery_dl = AsyncMock(return_value=([(["synthetic"], {})], None, None))
        folders = []
        both_started = asyncio.Event()
        handles = []

        async def download(entries, folder, tracker):
            path = folder / "0000.jpg"
            path.write_bytes(bytes([tracker.source_message.id]))
            folders.append(folder)
            if len(folders) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), 2)
            return [path]

        cog.parallel_download_urls = download

        def message(number):
            msg = Mock(id=number, guild=None, add_reaction=AsyncMock(), edit=AsyncMock(),
                       remove_reaction=AsyncMock(), reply=AsyncMock())
            msg.author.id = number
            msg.author.display_name = "tester"

            async def send(**kwargs):
                if "files" in kwargs:
                    file, = kwargs["files"]
                    handles.append(file)
                    self.assertEqual(file.fp.read(), bytes([number]))
                    if number == 1:
                        raise RuntimeError("synthetic upload failure")
                    file.close()
                return Mock(id=100 + number)

            msg.channel.send = AsyncMock(side_effect=send)
            return msg

        bad, good = message(1), message(2)
        try:
            with self.assertLogs(media.logger, "ERROR") as errors, redirect_stderr(io.StringIO()):
                await asyncio.gather(*(
                    media.MediaCog.handle_url(cog, msg, "https://example.test/post", False)
                    for msg in (bad, good)
                ))
            self.assertEqual(str(errors.records[0].exc_info[1]), "synthetic upload failure")
            self.assertEqual(good.channel.send.await_count, 2)
            self.assertEqual(len(set(folders)), 2)
            self.assertTrue(all(f.fp.closed for f in handles))
            self.assertFalse(any(folder.exists() for folder in folders))
        finally:
            for file in handles:
                file.close()
