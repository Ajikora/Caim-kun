"""Image optimization (Pillow) and 2-pass video compression (ffmpeg)."""

import asyncio
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image

from media.urls import IMAGE_EXTS, VIDEO_EXTS  # noqa: F401

logger = logging.getLogger("caim.transcode")

GALLERY_OPTIMIZE_THRESHOLD = 12 * 1024 * 1024
GALLERY_TARGET_FILE_BYTES = int(1.5 * 1024 * 1024)
# Discord bots have a ~20 MB upload cap even on unboosted servers.
DEFAULT_DM_UPLOAD_LIMIT = 19.8 * 1024 * 1024


def _reserve_output(preferred: Path) -> Path:
    candidate = preferred
    number = 1
    while True:
        try:
            candidate.touch(exist_ok=False)
            return candidate
        except FileExistsError:
            number += 1
            candidate = preferred.with_name(f"{preferred.stem}_{number}{preferred.suffix}")


def _discard_failed_encode(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove failed encode %s", path, exc_info=True)


def optimize_image(path: Path, max_bytes: int, target_bytes: int) -> Path:
    """Converts heavy PNGs/oversized images to WebP, or JPEG for ultra-tall images (>16383px)."""
    size = path.stat().st_size
    if path.suffix.lower() not in IMAGE_EXTS or size <= target_bytes:
        return path

    out_path: Path | None = None
    try:
        with Image.open(path) as img:
            max_dim = max(img.width, img.height)
            use_jpeg = max_dim > 16383

            if use_jpeg:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                preferred = path.with_name(f"{path.stem}_opt.jpg")
                scale = min(1.0, 65500 / max_dim)
            else:
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
                preferred = path.with_name(f"{path.stem}_opt.webp")
                scale = 1.0

            out_path = _reserve_output(preferred)
            quality = 88
            while True:
                resized = (
                    img
                    if scale == 1.0
                    else img.resize(
                        (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                        Image.Resampling.BILINEAR,
                    )
                )
                if use_jpeg:
                    resized.save(out_path, format="JPEG", quality=quality, optimize=True)
                else:
                    resized.save(out_path, format="WEBP", quality=quality, method=1)

                if out_path.stat().st_size <= max_bytes or scale < 0.3:
                    break
                if quality > 68:
                    quality -= 10
                else:
                    scale *= 0.82
        return out_path
    except (OSError, Image.DecompressionBombError, ValueError) as e:
        logger.warning(f"[Media] Image optimization failed for {path.name}: {e}")
        if out_path is not None:
            _discard_failed_encode(out_path)
        return path


async def _run_proc(cmd: list[str], timeout: float = 90.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, (stderr or stdout).decode("utf-8", errors="ignore")
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "timed out"


async def compress_video_to_limit(src_path: Path, max_bytes: int) -> Path | None:
    """Compresses an oversized video into a Discord-friendly H.264 MP4 under max_bytes."""
    if not src_path.exists() or src_path.stat().st_size <= max_bytes:
        return src_path

    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        logger.info("[Media] ffmpeg/ffprobe not found; skipping video compression")
        return None

    # 1. Read duration and audio stream presence via ffprobe
    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration",
            "-show_entries", "stream=codec_type",
            "-of", "json",
            str(src_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None
        probe = json.loads(out.decode("utf-8", errors="ignore"))
        duration = float((probe.get("format") or {}).get("duration") or 0)
        streams = probe.get("streams") or []
        has_audio = any(
            isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams
        )
    except Exception:
        return None

    # Skip very long videos so the bot doesn't tie up CPU trying to cram a movie into 20 MB
    if duration <= 0 or duration > 600:
        return None

    # 2. Calculate target video + audio bitrates (reserve ~8% for MP4 container overhead)
    total_kbps = (max_bytes * 8 * 0.92) / (duration * 1000.0)
    if not has_audio:
        audio_kbps = 0
    elif total_kbps >= 1200:
        audio_kbps = 128
    elif total_kbps >= 600:
        audio_kbps = 96
    else:
        audio_kbps = 64

    video_kbps = int(total_kbps - audio_kbps)
    if video_kbps < 120:
        return None

    # Downscale based on orientation so portrait videos aren't crushed to 270x480
    if video_kbps < 450:
        vf_filter = (
            "scale=w='if(gt(iw,ih),min(854,iw),min(480,iw))':"
            "h='if(gt(iw,ih),min(480,ih),min(854,ih))':"
            "force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
    elif video_kbps < 950:
        vf_filter = (
            "scale=w='if(gt(iw,ih),min(1280,iw),min(720,iw))':"
            "h='if(gt(iw,ih),min(720,ih),min(1280,ih))':"
            "force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
    else:
        vf_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"

    with tempfile.TemporaryDirectory(prefix="caim_pass_") as pass_dir:
        passlog = str(Path(pass_dir) / "ffmpeg2pass")

        # Pass 1: analyze video
        rc1, err1 = await _run_proc(
            [
                ffmpeg_bin, "-y", "-nostdin", "-loglevel", "error",
                "-i", str(src_path),
                "-map", "0:v:0",
                "-c:v", "libx264",
                "-b:v", f"{video_kbps}k",
                "-preset", "veryfast",
                "-pix_fmt", "yuv420p",
                "-vf", vf_filter,
                "-pass", "1",
                "-passlogfile", passlog,
                "-an",
                "-f", "null",
                os.devnull,
            ],
            timeout=90.0,
        )
        if rc1 != 0:
            logger.info(f"[Media] ffmpeg pass 1 failed: {err1.strip()}")
            return None

        # Pass 2: encode final MP4 with optional AAC audio and faststart
        pass2_cmd = [
            ffmpeg_bin, "-y", "-nostdin", "-loglevel", "error",
            "-i", str(src_path),
            "-map", "0:v:0",
        ]
        if has_audio:
            pass2_cmd += ["-map", "0:a:0?"]
        pass2_cmd += [
            "-c:v", "libx264",
            "-b:v", f"{video_kbps}k",
            "-preset", "veryfast",
            "-pix_fmt", "yuv420p",
            "-vf", vf_filter,
            "-pass", "2",
            "-passlogfile", passlog,
        ]
        if has_audio:
            pass2_cmd += ["-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ac", "2"]
        else:
            pass2_cmd += ["-an"]
        out_path = _reserve_output(src_path.with_name(f"{src_path.stem}_compressed.mp4"))
        pass2_cmd += ["-movflags", "+faststart", str(out_path)]

        try:
            rc2, err2 = await _run_proc(pass2_cmd, timeout=120.0)
        except BaseException:
            _discard_failed_encode(out_path)
            raise
        if rc2 != 0:
            logger.info(f"[Media] ffmpeg pass 2 failed: {err2.strip()}")
            _discard_failed_encode(out_path)
            return None

    if out_path.exists() and 0 < out_path.stat().st_size <= max_bytes:
        logger.info(
            f"[Media] Compressed {src_path.name} from "
            f"{src_path.stat().st_size / (1024 * 1024):.1f} MB to "
            f"{out_path.stat().st_size / (1024 * 1024):.1f} MB"
        )
        return out_path

    out_path.unlink(missing_ok=True)
    return None
