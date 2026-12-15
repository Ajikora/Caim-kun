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
            for name, color in [("cover.png", "red"), ("cover.bmp", "blue")]:
                src = folder / name
                with media.Image.new("RGB", (8, 8), color) as image:
                    image.save(src)
                outputs.append(media.optimize_image(src, 1000, 1))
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
                async def encode(cmd, timeout):
                    if cmd[cmd.index("-pass") + 1] == "2":
                        if size is not None:
                            Path(cmd[-1]).write_bytes(bytes(size))
                        return rc, "synthetic"
                    return 0, ""

                with (
                    self.subTest(rc=rc, size=size),
                    patch.object(media.shutil, "which", return_value="synthetic"),
                    synthetic_probe(b'{"format":{"duration":"0.001"}}'),
                    patch.object(media, "_run_proc", encode),
                ):
                    self.assertIsNone(await media.compress_video_to_limit(src, cap))
                    self.assertEqual(set(Path(directory).iterdir()), {src, sibling})
                    self.assertEqual(sibling.read_bytes(), b"other gallery item")
            with patch.object(media.shutil, "which", return_value=None):
                self.assertIsNone(await media.compress_video_to_limit(src, cap))
