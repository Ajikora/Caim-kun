import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import json
from media import transcode as media


def synthetic_probe(output, rc=0):
    proc = Mock(returncode=rc)
    proc.communicate = AsyncMock(return_value=(output, b""))
    return patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc))


class MediaBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_and_empty_files_are_unusable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            self.assertIsNone(await media.compress_video_to_limit(path, 100))
            path.touch()
            self.assertIsNone(await media.compress_video_to_limit(path, 100))
            path.write_bytes(b"small")
            self.assertEqual(await media.compress_video_to_limit(path, 100), path)

    async def test_probe_must_report_a_usable_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clip.mp4"
            path.write_bytes(b"x" * 100)
            for rc, duration in [(0, b"N/A"), (0, b"nan"), (0, b"1e-310"), (1, b"0.001")]:
                with (
                    self.subTest(rc=rc, duration=duration),
                    patch.object(media.shutil, "which", return_value="synthetic"),
                    synthetic_probe(json.dumps({"format":{"duration":duration.decode()}}).encode(), rc),
                    patch.object(media, "_run_proc", AsyncMock()) as encode,
                ):
                    self.assertIsNone(await media.compress_video_to_limit(path, 50))
                    encode.assert_not_awaited()
