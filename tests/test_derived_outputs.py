import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from media import transcode as media


def synthetic_probe(output, rc=0):
    proc = Mock(returncode=rc)
    proc.communicate = AsyncMock(return_value=(output, b""))
    return patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc))


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_derived_images_preserve_same_stem_gallery_items(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            original = folder / "cover_opt.webp"
            original.write_bytes(b"other gallery item")
            outputs = []
            for name, color in [("cover.png", (255, 0, 0)), ("cover.bmp", (0, 0, 255))]:
                src = folder / name
                with media.Image.new("RGB", (8, 8), color) as image:
                    image.save(src)
                output = media.optimize_image(src, 1000, 1)
                self.assertNotEqual(output, src)
                with media.Image.open(output) as converted:
                    self.assertEqual(converted.format, "WEBP")
                    self.assertEqual(converted.size, (8, 8))
                    for pixel in converted.convert("RGB").getdata():
                        self.assertTrue(all(abs(a - b) <= 8 for a, b in zip(pixel, color)))
                outputs.append(output)
            self.assertEqual(original.read_bytes(), b"other gallery item")
            self.assertEqual(len(set(outputs)), 2)
            self.assertTrue(all(path.stat().st_size for path in outputs))

    async def test_unusable_encode_output_is_discarded(self):
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "clip.mp4"
            src.write_bytes(bytes(100))
            sibling = src.with_name("clip_compressed.mp4")
            sibling.write_bytes(b"other gallery item")
            cap = 50
            for rc, size in [(1, 5), (0, 0), (0, 51), (0, None)]:
                passes = []
                async def encode(cmd, timeout):
                    passes.append(cmd[cmd.index("-pass") + 1])
                    if passes[-1] == "2":
                        if size is not None:
                            Path(cmd[-1]).write_bytes(bytes(size))
                        else:
                            Path(cmd[-1]).unlink()
                        return rc, "synthetic"
                    return 0, ""

                with (
                    self.subTest(rc=rc, size=size),
                    patch.object(media.shutil, "which", return_value="synthetic"),
                    synthetic_probe(b'{"format":{"duration":"0.001"}}'),
                    patch.object(media, "_run_proc", encode),
                ):
                    self.assertIsNone(await media.compress_video_to_limit(src, cap))
                    self.assertEqual(passes, ["1", "2"])
                    self.assertEqual(set(Path(directory).iterdir()), {src, sibling})
                    self.assertEqual(sibling.read_bytes(), b"other gallery item")
            with patch.object(media.shutil, "which", return_value=None):
                self.assertIsNone(await media.compress_video_to_limit(src, cap))

    async def test_locked_output_preserves_pass_two_exception(self):
        for error in (asyncio.CancelledError(), OSError("encode failed")):
            with self.subTest(error=type(error)), tempfile.TemporaryDirectory() as directory:
                src = Path(directory) / "clip.mp4"
                src.write_bytes(bytes(100))
                sibling = src.with_name("clip_compressed.mp4")
                sibling.write_bytes(b"sibling")
                encode = AsyncMock(side_effect=[(0, ""), error])
                with (
                    patch.object(media.shutil, "which", return_value="synthetic"),
                    synthetic_probe(b'{"format":{"duration":"0.001"}}'),
                    patch.object(media, "_run_proc", encode),
                    patch.object(Path, "unlink", side_effect=PermissionError("locked")) as unlink,
                    self.assertLogs("caim.transcode", "WARNING"),
                    self.assertRaises(type(error)) as raised,
                ):
                    await media.compress_video_to_limit(src, 50)
                self.assertIs(raised.exception, error)
                cmd = encode.await_args.args[0]
                self.assertEqual(cmd[cmd.index("-pass") + 1], "2")
                self.assertNotEqual(Path(cmd[-1]), sibling)
                unlink.assert_called_once_with(missing_ok=True)
                self.assertEqual(sibling.read_bytes(), b"sibling")

    async def test_locked_empty_encode_keeps_failure_result(self):
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "clip.mp4"
            src.write_bytes(bytes(100))
            with (
                patch.object(media.shutil, "which", return_value="synthetic"),
                synthetic_probe(b'{"format":{"duration":"0.001"}}'),
                patch.object(media, "_run_proc", AsyncMock(return_value=(0, ""))),
                patch.object(Path, "unlink", side_effect=PermissionError("locked")),
                self.assertLogs("caim.transcode", "WARNING"),
            ):
                self.assertIsNone(await media.compress_video_to_limit(src, 50))
            self.assertEqual(src.with_name("clip_compressed.mp4").stat().st_size, 0)
