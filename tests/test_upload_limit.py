"""Uploads near Discord's limits, with real discord.Guild objects and a fake channel.

Discord documents a limit per file (https://docs.discord.com/developers/reference#uploading-files):
20 MiB, or 50 and 100 MiB at boost levels 2 and 3. Its Create Message page also names a 25 MiB
maximum per request. Which of them applies on boosted servers is unknown, so the tests cover both.
"""

import asyncio
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands
from PIL import Image

from cogs.media import MediaCog
from media.dialogue import CAIM_DIALOGUE
from media.transcode import compress_video_to_limit

MIB = 1024 * 1024
DEFAULT_LIMIT = int(19.8 * MIB)
# Boost level (None for a direct message) -> largest file Discord accepts from a bot
DISCORD_LIMITS = {None: 20 * MIB, 0: 20 * MIB, 1: 20 * MIB, 2: 50 * MIB, 3: 100 * MIB}
# Largest file the bot sends; it stays 0.2 MiB below the default limit
BOT_LIMITS = {
    None: DEFAULT_LIMIT,
    0: DEFAULT_LIMIT,
    1: DEFAULT_LIMIT,
    2: 50 * MIB,
    3: 100 * MIB,
}


def request_over_25_mib(sizes: list[int]) -> bool:
    return sum(sizes) > 25 * MIB


class UploadTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        bot = MagicMock(spec=commands.Bot)
        bot.user = SimpleNamespace(id=999999, name="Caim-kun")
        bot.tree = MagicMock()
        bot.http_session = None
        bot.wait_until_ready = lambda: asyncio.Event().wait()
        with (
            patch("cogs.media.load_ignored_channels", return_value=set()),
            patch("cogs.media.load_user_prefs", return_value={}),
            patch("cogs.media.load_guild_settings", return_value={}),
            patch("cogs.media.load_json_file", return_value={}),
            patch("cogs.media.GDL_CONFIG_FILE", Path(tmp_dir.name) / "gdl.json"),
        ):
            self.cog = MediaCog(bot)
        self.addAsyncCleanup(self.cog.cog_unload)
        # None: a video ffmpeg cannot help with, such as one over ten minutes long
        self.compress = AsyncMock(return_value=None)

    async def post(
        self,
        boost_level: int | None,
        *files: tuple[str, int],
        rejects=lambda sizes: False,
        error_status: int = 413,
        caption: str = "below",
        spoiler: bool = False,
        slash_command: bool = False,
        delete_link_during: int | None = None,
        button_edit_fails: bool = False,
    ) -> str:
        """Handles a link to files of the given sizes.

        self.attempts holds the sizes of every message tried, self.messages the names and sizes
        of those Discord took, self.captions and self.views who got them, self.replies the bot's
        status texts. ``rejects`` adds a rule to the documented limit per file.
        ``delete_link_during`` is the number of the message during which the link is deleted.
        """
        self.attempts: list[list[int]] = []
        self.messages: dict[int, list[tuple[str, int]]] = {}
        self.captions: list[int] = []
        self.views: dict[int, discord.ui.View] = {}
        self.replies: list[str] = []
        self.embeds_suppressed: list[bool] = []
        self.deleted: set[int] = set()
        self.status_shown = False

        def download(entries, target_dir, tracker):
            paths = [target_dir / name for name, _ in files]
            for path, (_, size) in zip(paths, files):
                path.touch()
                if path.suffix != ".mp4":
                    Image.new("RGB", (32, 32), "teal").save(path)
                with path.open("r+b") as fp:
                    fp.seek(size - 1)  # image decoders ignore the padding
                    fp.write(b"\0")
            return paths

        async def send(content=None, files=(), view=None, suppress_embeds=False, **kwargs):
            if content and not files and view is None:  # a slash command's status text
                return await reply(content)
            if delete_link_during == len(self.messages) + 1:
                await self.delete_link()
            sent = [(f.filename, os.fstat(f.fp.fileno()).st_size) for f in files]
            for file in files:
                file.close()
            sizes = [size for _, size in sent]
            if sent:
                self.attempts.append(sizes)
            limit = DISCORD_LIMITS[boost_level]
            if any(size > limit for size in sizes) or rejects(sizes):
                response = SimpleNamespace(status=error_status, reason="Rejected")
                raise discord.HTTPException(response, "Rejected")
            msg_id = 7001 + len(self.messages)
            self.messages[msg_id] = sent
            self.embeds_suppressed.append(suppress_embeds)
            if content:
                self.captions.append(msg_id)

            async def edit_sent(*, view):
                if button_edit_fails:
                    response = SimpleNamespace(status=500, reason="Server Error")
                    raise discord.DiscordServerError(response, "Server Error")
                self.views[msg_id] = view

            if view:
                self.views[msg_id] = view
            return SimpleNamespace(
                id=msg_id,
                channel=message.channel,
                edit=edit_sent,
                delete=partial_message(msg_id).delete,
            )

        def partial_message(msg_id):
            async def delete():
                self.deleted.add(msg_id)

            return SimpleNamespace(delete=delete)

        async def edit(*, content, **kwargs):
            self.replies.append(content)

        async def delete_status():
            self.status_shown = False

        async def reply(content, **kwargs):
            self.replies.append(content)
            self.status_shown = True
            return SimpleNamespace(
                id=6001, channel=message.channel, edit=edit, delete=delete_status
            )

        message = MagicMock(spec=discord.Message)
        message.id = 5001
        message.author = SimpleNamespace(id=1001, bot=False, display_name="Alice")
        message.channel = MagicMock(send=send, get_partial_message=partial_message)
        self.cog.bot.get_channel.return_value = message.channel
        message.reply = reply
        message.guild = None
        if boost_level is not None:
            data = {"id": "4001", "name": "Guild", "premium_tier": boost_level}
            message.guild = discord.Guild(data=data, state=MagicMock())
            self.cog.guild_settings = {4001: {"caption_position": caption}}

        entries = [([f"https://example.com/{name}"], {}) for name, _ in files]
        with (
            patch.object(
                self.cog,
                "resolve_gallery_dl",
                AsyncMock(return_value=(entries, None, None)),
            ),
            patch.object(
                self.cog, "parallel_download_urls", AsyncMock(side_effect=download)
            ),
            patch("cogs.media.compress_video_to_limit", self.compress),
        ):
            return await self.cog.handle_url(
                message,
                "https://example.com/post/1",
                spoiler,
                synthetic_source=slash_command,
            )

    async def delete_link(self):
        await self.cog.on_raw_message_delete(SimpleNamespace(message_id=5001))

    @property
    def posted(self) -> list[tuple[str, int]]:
        return [file for sent in self.messages.values() for file in sent]

    def assert_reply(self, event: str, **values):
        expected = {
            line.format(user="Alice", **values)
            for mode in CAIM_DIALOGUE.values()
            for line in mode[event]
        }
        self.assertIn(self.replies[-1], expected)


class TestRejectedUploads(UploadTestCase):
    async def test_a_rejected_batch_is_split_until_every_file_arrives(self):
        files = [(f"{i}.gif", mib * MIB) for i, mib in enumerate((9, 9, 9, 9, 9))]
        status = await self.post(2, *files, rejects=request_over_25_mib)
        self.assertEqual((status, self.posted), ("ok", files))
        self.assertEqual(self.attempts[0], [9 * MIB] * 5)

    async def test_boosted_servers_get_no_smaller_batches_in_advance(self):
        files = [("1.gif", 20 * MIB), ("2.gif", 20 * MIB)]
        status = await self.post(2, *files)
        self.assertEqual((status, self.attempts), ("ok", [[20 * MIB, 20 * MIB]]))

    async def test_files_after_a_rejected_one_still_arrive(self):
        files = [("1.gif", MIB), ("2.gif", 40 * MIB), ("3.gif", MIB)]
        for order in (files, files[1:], files[:2]):  # rejected in the middle, first and last
            for caption in ("above", "below"):
                with self.subTest(files=order, caption=caption):
                    status = await self.post(
                        2, *order, rejects=request_over_25_mib, caption=caption
                    )
                    self.assertEqual(status, "partial")
                    self.assertEqual(self.posted, [f for f in order if f != files[1]])
                    self.assert_reply(
                        "partial",
                        posted=len(order) - 1,
                        total=len(order),
                        reason="the rest were too large to upload here",
                    )
                    self.assertEqual(len(self.captions), 1)
                    # One delete button, on the last message, that covers the earlier ones
                    last = max(self.messages)
                    self.assertEqual(list(self.views), [last])
                    extra_ids = self.views[last].children[-1].custom_id.split(":")[3:]
                    covered = {int(i, 36) for ids in extra_ids for i in ids.split(",")}
                    self.assertLessEqual(set(self.messages) - {last}, covered)

    async def test_files_over_the_limit_are_mentioned(self):
        status = await self.post(0, ("1.gif", MIB), ("2.gif", 30 * MIB))
        self.assertEqual((status, self.posted), ("partial", [("1.gif", MIB)]))
        self.assert_reply(
            "partial", posted=1, total=2, reason="the rest were too large to upload here"
        )

    async def test_a_lone_rejected_file_is_shrunk_to_the_default_limit(self):
        with self.subTest("image"):
            status = await self.post(2, ("1.png", 40 * MIB), rejects=request_over_25_mib)
            self.assertEqual((status, len(self.attempts)), ("ok", 2))
            self.assertEqual(self.posted[0][0], "1_opt.webp")

        async def shrink(path, max_bytes, *_):
            small = path.with_name("1_compressed.mp4")
            small.write_bytes(b"x")
            self.assertLessEqual(max_bytes, DEFAULT_LIMIT)
            return small

        with self.subTest("video"):
            self.compress.side_effect = shrink
            status = await self.post(2, ("1.mp4", 40 * MIB), rejects=request_over_25_mib)
            self.assertEqual((status, self.posted), ("ok", [("1_compressed.mp4", 1)]))

    async def test_a_rejection_of_everything_is_reported_as_too_large(self):
        for size in (40 * MIB, 5 * MIB):
            with self.subTest(size=size):
                status = await self.post(2, ("1.gif", size), rejects=lambda sizes: bool(sizes))
                self.assertEqual((status, len(self.attempts)), ("failed", 1))
                self.assertEqual(self.messages, {})
                self.assert_reply("rejected")

    async def test_other_errors_do_not_hide_what_was_already_posted(self):
        files = [("1.gif", 10 * MIB), ("2.gif", 11 * MIB)]
        with self.assertLogs("caim", level="ERROR"):
            status = await self.post(
                0, *files, rejects=lambda sizes: 11 * MIB in sizes, error_status=500
            )
        self.assertEqual((status, self.posted), ("partial", files[:1]))
        self.assert_reply("partial", posted=1, total=2, reason="then something went wrong")

    def test_slash_command_does_not_call_a_partial_post_done(self):
        for mode in ("happy", "blunt"):
            outcome = self.cog._format_embed_outcome(["partial"], mode=mode)
            self.assertIn("not everything", outcome)
            self.assertNotEqual(outcome, self.cog._format_embed_outcome(["ok"], mode=mode))

    async def test_the_reply_counts_files_and_not_messages(self):
        status = await self.post(0, ("1.gif", MIB), ("2.gif", MIB), ("3.gif", 30 * MIB))
        self.assertEqual((status, len(self.attempts)), ("partial", 1))
        self.assert_reply(
            "partial", posted=2, total=3, reason="the rest were too large to upload here"
        )

    async def test_a_shrunk_file_keeps_its_place(self):
        files = [("1.gif", MIB), ("2.png", 40 * MIB), ("3.gif", MIB)]
        status = await self.post(2, *files, rejects=request_over_25_mib)
        names = [name for name, _ in self.posted]
        self.assertEqual((status, names), ("ok", ["1.gif", "2_opt.webp", "3.gif"]))

    async def test_slash_command_leaves_no_status_text_behind(self):
        files = [("1.gif", MIB), ("2.gif", 40 * MIB)]
        status = await self.post(
            2, *files, rejects=request_over_25_mib, slash_command=True
        )
        self.assertEqual((status, self.posted), ("partial", files[:1]))
        self.assertTrue(self.replies)
        self.assertFalse(self.status_shown)

    async def test_a_failed_button_edit_does_not_look_like_a_failed_upload(self):
        status = await self.post(
            2,
            ("1.gif", MIB),
            ("2.gif", 40 * MIB),
            rejects=request_over_25_mib,
            caption="above",
            button_edit_fails=True,
        )
        self.assertEqual((status, self.views), ("partial", {}))
        self.assert_reply(
            "partial", posted=1, total=2, reason="the rest were too large to upload here"
        )


class TestRecoveryLimit(UploadTestCase):
    """Re-encoding blocks a download slot, so after 120 s of it a post starts no more."""

    VIDEOS = [(f"{i}.mp4", 40 * MIB) for i in range(4)]

    async def post_with_encoder(self, seconds: int, *files: tuple[str, int]) -> str:
        """Posts to a server that takes 25 MiB per message; every re-encode takes ``seconds``."""
        now = time.monotonic()

        async def shrink(path, *_):
            nonlocal now
            now += seconds
            small = path.with_name(f"{path.stem}_compressed.mp4")
            small.write_bytes(b"x")
            return small

        self.compress = AsyncMock(side_effect=shrink)
        clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
        with patch("cogs.media.time", clock):
            return await self.post(2, *files, rejects=request_over_25_mib)

    async def test_quick_re_encodes_recover_every_video(self):
        status = await self.post_with_encoder(25, *self.VIDEOS)
        self.assertEqual((status, len(self.posted)), ("ok", 4))

    async def test_slow_re_encodes_stop_but_the_other_files_still_arrive(self):
        files = [("first.gif", MIB), *self.VIDEOS, ("last.gif", MIB)]
        for attempt in ("first post", "next post"):  # every post gets its own allowance
            with self.subTest(attempt):
                status = await self.post_with_encoder(70, *files)
                self.assertEqual((status, self.compress.await_count), ("partial", 2))
                names = [name for name, _ in self.posted]
                self.assertEqual(
                    names, ["first.gif", "0_compressed.mp4", "1_compressed.mp4", "last.gif"]
                )
                self.assert_reply(
                    "partial",
                    posted=4,
                    total=6,
                    reason="the rest were too large to upload here",
                )


class TestSplitPosts(UploadTestCase):
    """What every message of a post must keep, whether it was split in advance or on rejection."""

    CASES = (
        (0, [("1.gif", 10 * MIB), ("2.gif", 10 * MIB), ("3.gif", 10 * MIB)]),
        (2, [("1.gif", 20 * MIB), ("2.gif", 20 * MIB)]),
    )

    async def test_deleting_the_link_later_removes_every_message(self):
        for boost_level, files in self.CASES:
            for caption in ("above", "below"):
                with self.subTest(boost_level=boost_level, caption=caption):
                    status = await self.post(
                        boost_level, *files, rejects=request_over_25_mib, caption=caption
                    )
                    self.assertEqual((status, self.posted), ("ok", files))
                    self.assertFalse(self.deleted & set(self.messages))
                    await self.delete_link()
                    self.assertLessEqual(set(self.messages), self.deleted)
                    self.cog.deleted_sources.clear()

    async def test_deleting_the_link_during_an_upload_ends_the_post(self):
        _, files = self.CASES[0]
        for caption in ("above", "below"):
            for number in (1, 3):  # the first and the last file
                with self.subTest(caption=caption, during=number):
                    status = await self.post(
                        0, *files, caption=caption, delete_link_during=number
                    )
                    self.assertEqual((status, len(self.attempts)), ("cancelled", number))
                    self.assertEqual(len(self.captions), 1 if caption == "above" else 0)
                    self.assertLessEqual(set(self.messages), self.deleted)
                    self.cog.deleted_sources.clear()

    async def test_deleting_the_link_while_a_file_is_shrunk_ends_the_post(self):
        async def shrink(path, *_):
            await self.delete_link()
            small = path.with_name("1_compressed.mp4")
            small.write_bytes(b"x")
            return small

        self.compress.side_effect = shrink
        status = await self.post(2, ("1.mp4", 40 * MIB), rejects=request_over_25_mib)
        self.assertEqual((status, len(self.attempts)), ("cancelled", 1))
        self.assertEqual(self.messages, {})

    async def test_every_message_keeps_the_spoiler_and_hides_link_previews(self):
        for boost_level, files in (*self.CASES, (2, [("1.png", 40 * MIB)])):
            for caption in ("above", "below"):
                with self.subTest(files=files, caption=caption):
                    await self.post(
                        boost_level,
                        *files,
                        rejects=request_over_25_mib,
                        caption=caption,
                        spoiler=True,
                    )
                    self.assertEqual(len(self.posted), len(files))
                    for name, _ in self.posted:
                        self.assertTrue(name.startswith("SPOILER_"), name)
                    self.assertEqual(set(self.embeds_suppressed), {True})


class TestUploadLimit(UploadTestCase):
    async def test_files_up_to_the_limit_are_posted_unchanged(self):
        cases = [(level, "anim.gif", size) for level, size in BOT_LIMITS.items()]
        cases += [(0, "art.png", DEFAULT_LIMIT), (0, "long.mp4", DEFAULT_LIMIT)]
        for boost_level, name, size in cases:
            with self.subTest(boost_level=boost_level, file=name):
                status = await self.post(boost_level, (name, size))
                self.assertEqual((status, self.posted), ("ok", [(name, size)]))
        self.compress.assert_not_awaited()

    async def test_files_over_the_limit_are_refused_and_the_reply_states_it(self):
        for boost_level, limit in BOT_LIMITS.items():
            for size in {limit + 1, DISCORD_LIMITS[boost_level] + 1}:
                with self.subTest(boost_level=boost_level, size=size):
                    status = await self.post(boost_level, ("anim.gif", size))
                    self.assertEqual((status, self.attempts), ("failed", []))
                    stated = re.search(r"\*\*([\d.]+) MiB\*\*", self.replies[-1])
                    self.assertEqual(int(float(stated.group(1)) * MIB), limit)

    async def test_videos_over_the_limit_are_compressed_to_85_percent_of_it(self):
        for boost_level, limit in BOT_LIMITS.items():
            with self.subTest(boost_level=boost_level):
                await self.post(boost_level, ("clip.mp4", limit + 1))
                sizes = self.compress.await_args.args[1:]
                self.assertEqual(sizes, (int(limit * 0.85), limit))

    async def test_default_limit_batches_fit_the_documented_request_maximum(self):
        for sizes in ((1, 18), (19, 19), (9, 9, 9, 1)):
            with self.subTest(sizes=sizes):
                files = [(f"{i}.gif", mib * MIB) for i, mib in enumerate(sizes)]
                status = await self.post(0, *files)
                self.assertEqual((status, self.posted), ("ok", files))
                self.assertFalse(any(map(request_over_25_mib, self.attempts)))

    async def test_a_boosted_upload_still_arrives_if_only_25_mib_are_accepted(self):
        for name, size in (("art.png", 44 * MIB), ("art.png", 50 * MIB)):
            with self.subTest(size=size):
                status = await self.post(2, (name, size), rejects=request_over_25_mib)
                self.assertEqual((status, self.posted[0][0]), ("ok", "art_opt.webp"))
        files = [("1.gif", MIB), ("2.gif", 48 * MIB), ("3.gif", MIB)]
        status = await self.post(2, *files, rejects=request_over_25_mib)
        self.assertEqual((status, self.posted), ("partial", [files[0], files[2]]))


class TestEncodedVideoSize(unittest.IsolatedAsyncioTestCase):
    async def encode(self, encoded_size: int, *limits: int) -> int | None:
        """Runs the real compression with a fake ffmpeg that writes encoded_size bytes."""
        probe = {"format": {"duration": "2"}, "streams": [{"codec_type": "video"}]}
        ffprobe = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(json.dumps(probe).encode(), b""))
        )

        async def ffmpeg(cmd, timeout):
            if cmd[-1] != os.devnull:
                with open(cmd[-1], "wb") as fp:
                    fp.truncate(encoded_size)
            return 0, ""

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("media.transcode.shutil.which", return_value="tool"),
            patch("asyncio.create_subprocess_exec", AsyncMock(return_value=ffprobe)),
            patch("media.transcode._run_proc", ffmpeg),
        ):
            source = Path(tmp) / "clip.mp4"
            with source.open("wb") as fp:
                fp.truncate(limits[0] + 1)
            result = await compress_video_to_limit(source, *limits)
            kept = None if result is None else result.stat().st_size
            self.assertEqual(len(list(Path(tmp).iterdir())), 1 if kept is None else 2)
            return kept

    async def test_a_result_between_target_and_limit_is_kept(self):
        target, limit = 850_000, 1_000_000
        for size in (target, target + 1, limit):
            with self.subTest(size=size):
                self.assertEqual(await self.encode(size, target, limit), size)
        for size in (0, limit + 1):
            with self.subTest(size=size):
                self.assertIsNone(await self.encode(size, target, limit))

    async def test_without_a_limit_the_target_decides(self):
        self.assertEqual(await self.encode(850_000, 850_000), 850_000)
        self.assertIsNone(await self.encode(850_001, 850_000))


if __name__ == "__main__":
    unittest.main()
