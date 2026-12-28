"""Converted gallery files must never replace, or be mistaken for, another file of the gallery."""

import asyncio
import io
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands
from PIL import Image

from cogs.media import MediaCog
from media.transcode import compress_video_to_limit, optimize_image

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
# Pictures above this size are converted in the tests, instead of above 1.5 MiB
TARGET_BYTES = 5000


def picture(name: str, color: tuple[int, int, int], *, heavy: bool = True) -> bytes:
    """A picture of one color. Decoders ignore the padding that makes it heavy."""
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, Image.registered_extensions()[Path(name).suffix])
    return buffer.getvalue() + bytes(TARGET_BYTES if heavy else 0)


def color_of(data: bytes) -> tuple[int, int, int]:
    """The nearest pure color, since WebP and JPEG shift colors slightly."""
    with Image.open(io.BytesIO(data)) as image:
        return tuple(255 * (value > 127) for value in image.convert("RGB").getpixel((16, 16)))


class TestGalleryUploads(unittest.IsolatedAsyncioTestCase):
    """Runs links through the real download fallback, sorting, conversion and upload code."""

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

    async def post(self, gallery: dict[str, bytes]) -> list[tuple[str, bytes]]:
        """Handles a link to the gallery and returns the attachments in the order sent."""
        sent: list[tuple[str, bytes]] = []

        async def gallery_dl(*cmd, **kwargs):
            folder = Path(cmd[cmd.index("-D") + 1])
            for name, data in gallery.items():
                (folder / name).write_bytes(data)
            return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

        async def send(*args, files=(), **kwargs):
            for file in files:
                sent.append((file.filename, file.fp.read()))
                file.close()
            return SimpleNamespace(id=7001, channel=message.channel)

        message = MagicMock(spec=discord.Message)
        message.id = 5001
        message.guild = None
        message.author = SimpleNamespace(id=1001, bot=False, display_name="User")
        message.channel = MagicMock(id=3001, send=AsyncMock(side_effect=send))
        message.reply = AsyncMock(return_value=MagicMock(edit=AsyncMock(), delete=AsyncMock()))
        with (
            # No direct links, so the files keep the names the site gave them
            patch.object(self.cog, "resolve_gallery_dl", AsyncMock(return_value=([], None, None))),
            patch("cogs.media.asyncio.create_subprocess_exec", gallery_dl),
            patch("cogs.media.GALLERY_OPTIMIZE_THRESHOLD", 0),
            patch("cogs.media.GALLERY_TARGET_FILE_BYTES", TARGET_BYTES),
        ):
            status = await self.cog.handle_url(message, "https://catbox.moe/c/abc123", False)
        self.assertEqual(status, "ok")
        return sent

    async def test_pictures_with_the_same_stem_are_all_posted_in_order(self):
        for label, names in {
            "same case": ("art.bmp", "art.jpg", "art.png", "b.png"),
            "other case": ("Art.bmp", "art.jpg", "ART.png", "b.png"),
        }.items():
            with self.subTest(label):
                colors = (RED, GREEN, BLUE, WHITE)
                sent = await self.post({n: picture(n, c) for n, c in zip(names, colors)})
                self.assertEqual([color_of(data) for _, data in sent], list(colors))
                # Really converted, not kept because the conversion failed
                self.assertTrue(all(name.endswith(".webp") for name, _ in sent), sent)

    async def test_a_webp_of_the_gallery_is_not_replaced(self):
        for name in ("art_opt.webp", "ART_OPT.webp"):
            with self.subTest(name):
                original = picture(name, GREEN, heavy=False)
                sent = await self.post(
                    {
                        "art.png": picture("art.png", RED),
                        name: original,
                        "b.png": picture("b.png", BLUE),
                        "c.png": picture("c.png", WHITE),
                    }
                )
                self.assertEqual([color_of(data) for _, data in sent], [RED, GREEN, BLUE, WHITE])
                self.assertEqual(sent[1], (name, original))

    async def test_a_failed_conversion_keeps_the_other_pictures(self):
        damaged = picture("art.png", RED)[:60] + bytes(TARGET_BYTES)
        original = picture("art_opt.webp", GREEN, heavy=False)
        with self.assertLogs("caim.transcode", "WARNING"):
            sent = await self.post(
                {
                    "art.png": damaged,
                    "art_opt.webp": original,
                    "b.png": picture("b.png", BLUE),
                    "c.png": picture("c.png", WHITE),
                }
            )
        self.assertEqual(sent[:2], [("art.png", damaged), ("art_opt.webp", original)])
        self.assertEqual([color_of(data) for _, data in sent[2:]], [BLUE, WHITE])

    async def test_an_ordinary_gallery_keeps_its_names_and_order(self):
        light = picture("3.jpg", BLUE, heavy=False)
        sent = await self.post(
            {
                "10.png": picture("10.png", WHITE),
                "2.jpg": picture("2.jpg", GREEN),
                "3.jpg": light,
                "1.png": picture("1.png", RED),
            }
        )
        self.assertEqual(
            [name for name, _ in sent], ["1_opt.webp", "2_opt.webp", "3.jpg", "10_opt.webp"]
        )
        self.assertEqual([color_of(data) for _, data in sent], [RED, GREEN, BLUE, WHITE])
        self.assertEqual(sent[2][1], light)


class TestConversions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.folder = Path(tmp_dir.name)

    async def test_conversions_at_the_same_moment_get_separate_files(self):
        both_ready = threading.Barrier(2)
        real_save = Image.Image.save

        def save(*args, **kwargs):
            both_ready.wait(10)  # both have picked their output file by now
            return real_save(*args, **kwargs)

        for name, color in (("Art.png", RED), ("art.jpg", GREEN)):
            (self.folder / name).write_bytes(picture(name, color))
        with patch.object(Image.Image, "save", save):
            outputs = await asyncio.gather(
                *(
                    asyncio.to_thread(optimize_image, self.folder / name, 10**6, TARGET_BYTES)
                    for name in ("Art.png", "art.jpg")
                )
            )
        self.assertEqual([color_of(path.read_bytes()) for path in outputs], [RED, GREEN])

    async def test_a_failed_conversion_leaves_only_the_gallery_files(self):
        files = {
            "art.png": picture("art.png", RED)[:60] + bytes(TARGET_BYTES),
            "art_opt.webp": b"another picture",
        }
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        with self.assertLogs("caim.transcode", "WARNING"):
            output = optimize_image(self.folder / "art.png", 10**6, TARGET_BYTES)
        self.assertEqual(output, self.folder / "art.png")
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, files)

    async def test_very_tall_pictures_get_separate_files(self):
        (self.folder / "art_opt.jpg").write_bytes(b"another picture")
        Image.new("RGB", (1, 16384), RED).save(self.folder / "art.png")
        output = optimize_image(self.folder / "art.png", 10**6, 1)
        with Image.open(output) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (1, 16384)))
        self.assertEqual((self.folder / "art_opt.jpg").read_bytes(), b"another picture")

    async def compress(self, *names: str, failing_pass: str | None = None) -> list[Path | None]:
        """Compresses videos with a fake ffmpeg whose result is the start of its input."""

        async def ffmpeg(cmd, timeout):
            if cmd[cmd.index("-pass") + 1] == failing_pass:
                return 1, "failed"
            if cmd[-1] != os.devnull:
                await asyncio.sleep(0)  # lets the other video's encode start
                Path(cmd[-1]).write_bytes(Path(cmd[cmd.index("-i") + 1]).read_bytes()[:50])
            return 0, ""

        probe = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(b'{"format": {"duration": "0.001"}}', b"")),
        )
        with (
            patch("media.transcode.shutil.which", return_value="ffmpeg"),
            patch("media.transcode.asyncio.create_subprocess_exec", AsyncMock(return_value=probe)),
            patch("media.transcode._run_proc", ffmpeg),
        ):
            return await asyncio.gather(
                *(compress_video_to_limit(self.folder / name, 50) for name in names)
            )

    async def test_videos_with_the_same_stem_get_separate_files(self):
        (self.folder / "Clip.mp4").write_bytes(b"1" * 100)
        (self.folder / "clip.mov").write_bytes(b"2" * 100)
        outputs = await self.compress("Clip.mp4", "clip.mov")
        self.assertEqual([path.read_bytes() for path in outputs], [b"1" * 50, b"2" * 50])

    async def test_a_failed_encode_leaves_only_the_gallery_files(self):
        (self.folder / "clip.mov").write_bytes(b"1" * 100)
        (self.folder / "clip_compressed.mp4").write_bytes(b"another video")
        for failing_pass in ("1", "2"):
            with self.subTest(failing_pass=failing_pass):
                self.assertEqual(
                    await self.compress("clip.mov", failing_pass=failing_pass), [None]
                )
                self.assertEqual(
                    {path.name: path.read_bytes() for path in self.folder.iterdir()},
                    {"clip.mov": b"1" * 100, "clip_compressed.mp4": b"another video"},
                )


if __name__ == "__main__":
    unittest.main()
