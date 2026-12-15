import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
class FFmpegPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_and_audio_only_inputs_do_not_produce_an_upload(self):
        from media import transcode as media

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            malformed = folder / "broken.mp4"
            malformed.write_bytes(b"invalid" * 100)
            audio = folder / "audio.wav"
            with wave.open(str(audio), "wb") as stream:
                stream.setparams((1, 2, 44100, 0, "NONE", ""))
                stream.writeframes(bytes(8820))
            for path, cap in [(malformed, 100), (audio, 4000)]:
                with self.subTest(path=path.name):
                    self.assertIsNone(await media.compress_video_to_limit(path, cap))
                    self.assertTrue(path.is_file())
                    self.assertFalse(path.with_name(path.stem + "_compressed.mp4").exists())

    async def test_compresses_synthetic_clip_in_unicode_path(self):
        from media import transcode as media

        with tempfile.TemporaryDirectory(prefix="Caim \u96ea ") as directory:
            src = Path(directory) / "Caf\u00e9 \u96ea's clip & [1].avi"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                 "-i", "testsrc2=size=128x96:rate=10", "-t", "1",
                 "-c:v", "rawvideo", str(src)],
                check=True, timeout=15, capture_output=True,
            )
            cap = 80_000
            self.assertGreater(src.stat().st_size, cap)
            # Exercise the two-pass statistics path as well as input and output.
            with patch.object(tempfile, "tempdir", directory):
                output = await media.compress_video_to_limit(src, cap)
            self.assertEqual(output, src.with_name(src.stem + "_compressed.mp4"))
            self.assertGreater(output.stat().st_size, 0)
            self.assertLessEqual(output.stat().st_size, cap)
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=codec_name", "-of", "csv=p=0", str(output)],
                check=True, timeout=10, capture_output=True,
            )
            self.assertEqual(result.stdout.strip(), b"h264")
