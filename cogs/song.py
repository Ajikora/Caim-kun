import asyncio
import logging
import shutil
import sys
import tempfile
import random
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from shazamio import Shazam

from media.dialogue import get_song_line
from media.network import (
    LocalSSRFProxy,
    SSRFBlockedError,
    YTDLP_SAFE_ARGS,
    build_proxy_subprocess_env,
    create_safe_http_session,
    safe_request,
)
from media.state import COOKIES_FILE, DEFAULT_USER_AGENT
from media.urls import (
    URL_REGEX,
    VIDEO_EXTS,
    clean_extracted_url,
    host_matches,
    is_safe_public_url,
    normalize_url,
    validate_public_url,
)

logger = logging.getLogger("caim.song")

AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".opus", ".m4a", ".flac", ".aac", ".wma"}
SONG_MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
MAX_SONG_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_DISCORD_BUTTON_URL_LEN = 512


def is_direct_media_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in SONG_MEDIA_EXTS)


def extract_media_url(message: discord.Message) -> tuple[str, bool] | None:
    """Returns (url, is_direct) from video/audio attachments, embeds, or direct media links."""
    for att in message.attachments:
        if att.content_type and (
            att.content_type.startswith("video/")
            or att.content_type.startswith("audio/")
        ):
            return att.url, True
        if Path(att.filename).suffix.lower() in SONG_MEDIA_EXTS:
            return att.url, True

    for emb in message.embeds:
        if emb.video and emb.video.url:
            return emb.video.url, True

    if message.content:
        for match in URL_REGEX.findall(message.content):
            candidate = match[1] if isinstance(match, tuple) else match
            clean = clean_extracted_url(candidate)
            if is_direct_media_url(clean):
                return clean, True

    return None


def parse_shazam_result(result: dict | None) -> dict | None:
    """Extracts clean track metadata from a shazamio recognition response."""
    if not isinstance(result, dict):
        return None
    track = result.get("track")
    if not isinstance(track, dict) or not track.get("title"):
        return None

    title = str(track.get("title") or "").strip()
    artist = str(track.get("subtitle") or "Unknown Artist").strip()
    images = track.get("images") or {}
    cover_url = images.get("coverart") or images.get("background")
    shazam_url = track.get("url")
    genre = (track.get("genres") or {}).get("primary")

    album = None
    released = None
    for section in track.get("sections") or []:
        if not isinstance(section, dict) or section.get("type") != "SONG":
            continue
        for meta in section.get("metadata") or []:
            if not isinstance(meta, dict):
                continue
            meta_title = str(meta.get("title") or "").lower()
            meta_text = str(meta.get("text") or "").strip()
            if meta_title == "album" and meta_text:
                album = meta_text
            elif meta_title == "released" and meta_text:
                released = meta_text

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "released": released,
        "genre": str(genre).strip() if genre else None,
        "cover_url": str(cover_url) if cover_url else None,
        "shazam_url": str(shazam_url) if shazam_url else None,
    }


class SongLinksView(discord.ui.View):
    def __init__(self, track: dict):
        super().__init__(timeout=None)
        query = quote_plus(f"{track['title']} {track['artist']}")
        buttons: list[tuple[str, str]] = []
        if track.get("shazam_url"):
            buttons.append(("Shazam", track["shazam_url"]))
        buttons.append(("Spotify", f"https://open.spotify.com/search/{query}"))
        buttons.append(("YouTube", f"https://www.youtube.com/results?search_query={query}"))

        for label, target in buttons:
            if len(target) <= MAX_DISCORD_BUTTON_URL_LEN:
                self.add_item(
                    discord.ui.Button(
                        style=discord.ButtonStyle.link,
                        label=label,
                        url=target,
                    )
                )


class SongCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._own_session: aiohttp.ClientSession | None = None
        self._own_proxy: LocalSSRFProxy | None = None
        self.shazam = Shazam()
        self.ctx_menu = app_commands.ContextMenu(
            name="Find Song",
            callback=self.find_song_context,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )
        self.bot.tree.add_command(self.ctx_menu)

    def get_http_session(self) -> aiohttp.ClientSession:
        session = getattr(self.bot, "http_session", None)
        if session is not None and not session.closed:
            return session
        if self._own_session is None or self._own_session.closed:
            self._own_session = create_safe_http_session()
        return self._own_session

    async def get_egress_proxy_url(self) -> str | None:
        proxy = getattr(self.bot, "egress_proxy", None)
        if proxy is not None and proxy.proxy_url:
            return proxy.proxy_url
        if self._own_proxy is None:
            self._own_proxy = LocalSSRFProxy()
        if not self._own_proxy.proxy_url:
            await self._own_proxy.start()
        return self._own_proxy.proxy_url

    async def cog_unload(self):
        self.bot.tree.remove_command(self.ctx_menu.name, type=self.ctx_menu.type)
        if self._own_proxy is not None:
            await self._own_proxy.close()
            self._own_proxy = None
        if self._own_session is not None and not self._own_session.closed:
            await self._own_session.close()
            self._own_session = None

    async def resolve_target_from_message(
        self, message: discord.Message
    ) -> tuple[str, bool] | None:
        """Finds a direct media URL or webpage URL from a message or Caim's linked upload."""
        direct = extract_media_url(message)
        if direct:
            return direct

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and hasattr(media_cog, "get_uploaded_message_ids"):
            for mid in media_cog.get_uploaded_message_ids(message.id):
                try:
                    bot_msg = await message.channel.fetch_message(mid)
                    found = extract_media_url(bot_msg)
                    if found:
                        return found
                except discord.HTTPException:
                    continue

        if message.content:
            match = URL_REGEX.search(message.content)
            if match:
                clean = clean_extracted_url(match.group(2))
                if clean:
                    return normalize_url(clean), is_direct_media_url(clean)

        return None

    async def _download_direct_media(
        self, url: str, target_dir: Path
    ) -> Path | None:
        if not is_safe_public_url(url) or not await validate_public_url(url):
            return None

        session = self.get_http_session()
        timeout = aiohttp.ClientTimeout(total=30, sock_read=15)
        try:
            async with safe_request(session, "GET", url, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                if not await validate_public_url(str(resp.url)):
                    return None
                cl_header = resp.headers.get("Content-Length")
                if cl_header:
                    try:
                        if int(cl_header) > MAX_SONG_DOWNLOAD_BYTES:
                            return None
                    except ValueError:
                        pass

                suffix = Path(urlparse(str(resp.url)).path).suffix.lower()
                if suffix not in SONG_MEDIA_EXTS:
                    suffix = ".mp4"
                out_path = target_dir / f"source{suffix}"
                written = 0
                with out_path.open("wb") as fp:
                    async for chunk in resp.content.iter_chunked(65536):
                        written += len(chunk)
                        if written > MAX_SONG_DOWNLOAD_BYTES:
                            out_path.unlink(missing_ok=True)
                            return None
                        fp.write(chunk)
                return out_path if written > 0 else None
        except SSRFBlockedError as e:
            logger.warning(f"[Song] Blocked non-public direct media URL {url}: {e}")
            return None
        except Exception as e:
            logger.info(f"[Song] Direct download failed: {type(e).__name__}: {e}")
            return None

    async def _download_with_ytdlp(self, url: str, target_dir: Path) -> Path | None:
        if not is_safe_public_url(url) or not await validate_public_url(url):
            return None

        proxy_url = await self.get_egress_proxy_url()
        yt_cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            *YTDLP_SAFE_ARGS,
            "--no-playlist",
            "--max-filesize",
            "50M",
            "-f",
            "ba[filesize_approx<20M]/b[filesize_approx<40M]/ba/b",
            "-o",
            str(target_dir / "source.%(ext)s"),
        ]
        if proxy_url:
            yt_cmd += ["--proxy", proxy_url]
        if host_matches(url, ("bilibili.com", "b23.tv")):
            yt_cmd += [
                "--add-headers",
                "Referer:https://www.bilibili.com/",
                "--user-agent",
                DEFAULT_USER_AGENT,
            ]
        if COOKIES_FILE.exists():
            yt_cmd += ["--cookies", str(COOKIES_FILE)]
        yt_cmd.append(url)

        proc = await asyncio.create_subprocess_exec(
            *yt_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=build_proxy_subprocess_env(proxy_url),
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=45)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            logger.info(f"[Song] yt-dlp timed out for {url}")
            return None

        files = [
            p
            for p in target_dir.iterdir()
            if p.is_file() and p.stat().st_size > 0
        ]
        if not files and stderr:
            err_str = stderr.decode("utf-8", errors="replace").strip()
            logger.info(f"[Song] yt-dlp failed: {err_str[:250]}")
        return files[0] if files else None

    async def _extract_audio_clip(self, src_path: Path, target_dir: Path) -> Path | None:
        """Extracts up to 25 seconds of mono MP3 audio via ffmpeg for reliable Shazam matching."""
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return src_path

        clip_path = target_dir / "clip.mp3"
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-y",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            str(src_path),
            "-vn",
            "-t",
            "25",
            "-ac",
            "1",
            "-ar",
            "44100",
            "-b:a",
            "128k",
            str(clip_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=25)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None

        if proc.returncode != 0 or not clip_path.exists() or clip_path.stat().st_size == 0:
            if stderr:
                logger.info(
                    f"[Song] ffmpeg audio extract failed: {stderr.decode('utf-8', errors='ignore').strip()}"
                )
            return None
        return clip_path

    async def recognize_from_target(
        self, url: str, is_direct: bool
    ) -> tuple[dict | None, str | None]:
        """Downloads media, extracts audio, and queries Shazam. Returns (track, error_kind)."""
        with tempfile.TemporaryDirectory(prefix="caim_song_") as tmp:
            tmp_path = Path(tmp)
            media_path = (
                await self._download_direct_media(url, tmp_path)
                if is_direct
                else await self._download_with_ytdlp(url, tmp_path)
            )
            if media_path is None and is_direct:
                media_path = await self._download_with_ytdlp(url, tmp_path)
            if media_path is None:
                return None, "error"

            clip_path = await self._extract_audio_clip(media_path, tmp_path)
            if clip_path is None:
                return None, "error"

            try:
                raw = await asyncio.wait_for(self.shazam.recognize(clip_path), timeout=20)
            except Exception as e:
                logger.warning(f"[Song] Shazam recognition failed: {type(e).__name__}: {e}")
                return None, "error"

            track = parse_shazam_result(raw)
            if not track:
                return None, "no_match"
            return track, None

    def build_song_response(
        self,
        track: dict | None,
        error_kind: str | None,
        mode: str,
        user_name: str,
    ) -> tuple[discord.Embed | None, discord.ui.View | None, str | None]:
        if track is None:
            event = "no_match" if error_kind == "no_match" else "error"
            return None, None, get_song_line(mode, event, user_name)

        embed = discord.Embed(
            title=track["title"],
            url=track.get("shazam_url") or None,
            description=get_song_line(mode, "found", user_name),
        )
        embed.add_field(name="Artist", value=track["artist"], inline=True)
        if track.get("album"):
            embed.add_field(name="Album", value=track["album"], inline=True)
        if track.get("genre"):
            embed.add_field(name="Genre", value=track["genre"], inline=True)
        if track.get("released"):
            embed.add_field(name="Released", value=track["released"], inline=True)
        if track.get("cover_url"):
            embed.set_thumbnail(url=track["cover_url"])

        view = SongLinksView(track)
        return embed, (view if view.children else None), None

    @commands.hybrid_command(
        name="song",
        description="Identify the song playing in a video, audio file, or link",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        url="Direct video/audio URL or post link (TikTok, X/Twitter, Bilibili, etc.)",
        media="Upload a video or audio clip to identify",
    )
    async def song_command(
        self,
        ctx: commands.Context,
        url: str | None = None,
        media: discord.Attachment | None = None,
    ):
        """Works as both !song and /song."""
        mode = random.choice(("happy", "blunt"))
        user_name = ctx.author.display_name

        await ctx.defer()

        target: tuple[str, bool] | None = None
        if media is not None:
            target = (media.url, True)
        elif url:
            clean = clean_extracted_url(url.strip("<>|"))
            if clean:
                target = (normalize_url(clean), is_direct_media_url(clean))
        elif ctx.message.reference:
            try:
                ref_msg = await ctx.channel.fetch_message(
                    ctx.message.reference.message_id
                )
                target = await self.resolve_target_from_message(ref_msg)
            except discord.HTTPException:
                pass
        if target is None:
            target = await self.resolve_target_from_message(ctx.message)

        if target is None:
            await ctx.reply(
                get_song_line(mode, "no_media_cmd", user_name),
                mention_author=False,
            )
            return

        track, error_kind = await self.recognize_from_target(target[0], target[1])
        embed, view, text = self.build_song_response(track, error_kind, mode, user_name)
        if embed is None:
            await ctx.reply(text, mention_author=False)
            return

        send_kwargs: dict = {"embed": embed, "mention_author": False}
        if view is not None:
            send_kwargs["view"] = view
        await ctx.reply(**send_kwargs)

    async def find_song_context(
        self, interaction: discord.Interaction, message: discord.Message
    ):
        mode = random.choice(("happy", "blunt"))
        user_name = interaction.user.display_name

        await interaction.response.defer(ephemeral=True)
        target = await self.resolve_target_from_message(message)
        if target is None:
            await interaction.followup.send(
                get_song_line(mode, "no_media_ctx", user_name),
                ephemeral=True,
            )
            return

        track, error_kind = await self.recognize_from_target(target[0], target[1])
        embed, view, text = self.build_song_response(track, error_kind, mode, user_name)
        if embed is None:
            await interaction.followup.send(text, ephemeral=True)
            return

        send_kwargs: dict = {"embed": embed, "ephemeral": True}
        if view is not None:
            send_kwargs["view"] = view
        await interaction.followup.send(**send_kwargs)


async def setup(bot: commands.Bot):
    await bot.add_cog(SongCog(bot))
