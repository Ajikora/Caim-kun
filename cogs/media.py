import asyncio
import html
import json
import logging
import mimetypes
import random
import re
import sys
import tempfile
import time
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import aiohttp
import discord
import gallery_dl.config
import gallery_dl.extractor
from discord.ext import commands, tasks

from media.captions import (
    clean_caption_text,
    expand_short_urls,
    extract_metadata_from_dir,
    format_post_header,
    translate_to_english,
    wrap_spoiler,
)
from media.dialogue import CAIM_DIALOGUE, get_caim_line
from media.extractors import (
    COOKIE_ERROR_MARKERS,
    check_public_ehentai_mirror,
    fetch_bilibili_dynamic_fallback,
    fetch_rednote_fallback,
    fetch_twitter_details,
)
from media.state import (
    COOKIES_FILE,
    DEFAULT_USER_AGENT,
    GDL_CONFIG_FILE,
    IGNORED_CHANNELS_FILE,
    MAINTENANCE_FILE,
    load_cookies_for_host,
    load_ignored_channels,
    load_json_file,
)
from media.transcode import (
    DEFAULT_DM_UPLOAD_LIMIT,
    GALLERY_OPTIMIZE_THRESHOLD,
    GALLERY_TARGET_FILE_BYTES,
    compress_video_to_limit,
    optimize_image,
)
from media.ui import DELETE_BTN_PREFIX, SourceLinkView, StatusTracker
from media.urls import (
    BASE_EMBED_FIXER_MAP,
    BILIBILI_DYNAMIC_REGEX,
    DOUJINSHI_COVER_DOMAINS,
    EMBED_FIXER_MAP,
    EXHENTAI_GALLERY_REGEX,
    EXTRA_DOMAINS,
    FIXERS_CACHE_FILE,
    FIXERS_MD_URL,
    IGNORED_DOMAINS,
    IMAGE_EXTS,
    MEDIA_EXTS,
    TWITTER_STATUS_REGEX,
    URL_REGEX,
    VIDEO_EXTS,
    clean_doujin_search_query,
    clean_extracted_url,
    host_matches,
    natural_sort_key,
    normalize_url,
    parse_fixers_markdown,
    to_bilibili_embed_url,
    to_pixiv_master_url,
)

logger = logging.getLogger("caim.media")

CONCURRENT_DOWNLOADS = 6
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024


class MediaCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.gdl_config = GDL_CONFIG_FILE
        self.cookies_file = COOKIES_FILE
        self.maintenance_file = MAINTENANCE_FILE
        self.ignored_channels_file = IGNORED_CHANNELS_FILE
        self.ignored_channels: set[int] = load_ignored_channels()
        self.sent_messages: OrderedDict[int, tuple[int, list[int]]] = OrderedDict()
        self.deleted_sources: deque[int] = deque(maxlen=200)
        self.download_semaphore = asyncio.Semaphore(2)
        self.cookie_alert_cooldowns: dict[str, float] = {}
        self.maint_notice_cooldowns: dict[int, float] = {}
        self.greet_cooldowns: dict[int, float] = {}
        self._greet_bag: list[str] = []
        self._last_greet: str | None = None
        self._own_session: aiohttp.ClientSession | None = None

        if self.gdl_config.exists() and self.gdl_config.stat().st_size > 2:
            try:
                gallery_dl.config.load((str(self.gdl_config),))
            except Exception as e:
                logger.info(f"[Media] Could not preload gallery-dl config: {e}")

        cached_fixers = load_json_file(FIXERS_CACHE_FILE, {})
        if isinstance(cached_fixers, dict):
            EMBED_FIXER_MAP.update(cached_fixers)
        self.sync_fixers_task.start()

    def get_http_session(self) -> aiohttp.ClientSession:
        """Returns the bot's shared aiohttp ClientSession, creating a fallback if needed."""
        session = getattr(self.bot, "http_session", None)
        if session is not None and not session.closed:
            return session
        if self._own_session is None or self._own_session.closed:
            self._own_session = aiohttp.ClientSession(
                headers={"User-Agent": DEFAULT_USER_AGENT}
            )
        return self._own_session

    def get_uploaded_message_ids(self, source_id: int) -> list[int]:
        """Returns bot upload message IDs associated with a source message ID."""
        entry = self.sent_messages.get(source_id)
        return list(entry[1]) if entry else []

    async def cog_unload(self):
        self.sync_fixers_task.cancel()
        if self._own_session is not None and not self._own_session.closed:
            await self._own_session.close()
            self._own_session = None

    @tasks.loop(hours=24)
    async def sync_fixers_task(self):
        """Fetches the latest FIXERS.md from GitHub once a day and updates the local cache."""
        try:
            session = self.get_http_session()
            timeout = aiohttp.ClientTimeout(total=15)
            async with session.get(FIXERS_MD_URL, timeout=timeout) as resp:
                if resp.status != 200:
                    logger.info(f"[Media] FIXERS.md fetch returned HTTP {resp.status}")
                    return
                md_text = await resp.text()

            fetched = parse_fixers_markdown(md_text)
            if not fetched:
                return

            EMBED_FIXER_MAP.clear()
            EMBED_FIXER_MAP.update(fetched)
            EMBED_FIXER_MAP.update(BASE_EMBED_FIXER_MAP)

            FIXERS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            FIXERS_CACHE_FILE.write_text(
                json.dumps(EMBED_FIXER_MAP, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            logger.info(
                f"[Media] Synced {len(EMBED_FIXER_MAP)} embed fixer domains from FIXERS.md"
            )
        except Exception as e:
            logger.info(f"[Media] Could not sync FIXERS.md ({type(e).__name__}: {e})")

    @sync_fixers_task.before_loop
    async def before_sync_fixers(self):
        await self.bot.wait_until_ready()

    def get_maintenance_state(self) -> tuple[bool, str]:
        data = load_json_file(self.maintenance_file, {})
        if isinstance(data, dict) and data.get("enabled"):
            return True, str(
                data.get("reason") or "Caim-kun is currently down for maintenance!"
            )
        return False, ""

    async def notify_cookie_expiry(self, url: str, err_text: str):
        """DMs the bot owner once every 6 hours per domain if stderr looks like expired cookies."""
        lower = err_text.lower()
        if not any(marker in lower for marker in COOKIE_ERROR_MARKERS):
            return

        domain = urlparse(url).netloc.lower() or "unknown"
        now = time.monotonic()
        if now - self.cookie_alert_cooldowns.get(domain, 0.0) < 6 * 3600:
            return
        self.cookie_alert_cooldowns[domain] = now

        try:
            app_info = await self.bot.application_info()
            owner = app_info.owner
            if owner:
                snippet = err_text.strip()[:300]
                await owner.send(
                    f"⚠️ **Possible expired cookies for `{domain}`**\n"
                    f"URL: <{url}>\n```log\n{snippet}\n```"
                )
        except discord.Forbidden:
            logger.info(
                f"[Media] Could not DM owner about cookie expiry for {domain} (DMs closed)."
            )
        except Exception as e:
            logger.info(f"[Media] Failed to send cookie alert: {type(e).__name__}: {e}")

    async def record_bot_message(self, source_id: int, bot_msg: discord.Message):
        """Tracks a bot upload against the user's link message, deleting immediately if already removed."""
        if source_id in self.deleted_sources:
            try:
                await bot_msg.delete()
            except discord.HTTPException:
                pass
            return

        if source_id in self.sent_messages:
            _, msg_ids = self.sent_messages[source_id]
            if bot_msg.id not in msg_ids:
                msg_ids.append(bot_msg.id)
            self.sent_messages.move_to_end(source_id)
        else:
            self.sent_messages[source_id] = (bot_msg.channel.id, [bot_msg.id])
            while len(self.sent_messages) > 500:
                self.sent_messages.popitem(last=False)

    async def delete_tracked_messages(self, source_id: int) -> bool:
        """Deletes all bot messages associated with a source message ID."""
        entry = self.sent_messages.pop(source_id, None)
        if not entry:
            return False

        channel_id, bot_msg_ids = entry
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                return False

        for mid in bot_msg_ids:
            try:
                await channel.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass
        return True

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        """Deletes all bot uploads tied to a user's link message when that original message is deleted."""
        source_id = payload.message_id
        self.deleted_sources.append(source_id)
        await self.delete_tracked_messages(source_id)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """Handles persistent 🗑️ delete buttons across bot restarts without a database."""
        if interaction.type != discord.InteractionType.component:
            return
        data = interaction.data or {}
        custom_id = data.get("custom_id")
        if not isinstance(custom_id, str) or not custom_id.startswith(
            DELETE_BTN_PREFIX
        ):
            return

        parts = custom_id[len(DELETE_BTN_PREFIX) :].split(":")
        if len(parts) < 2:
            return
        try:
            author_id = int(parts[0], 36)
            source_msg_id = int(parts[1], 36)
            extra_msg_ids = (
                [int(tok, 36) for tok in parts[2].split(",") if tok]
                if len(parts) >= 3 and parts[2]
                else []
            )
        except ValueError:
            return

        is_poster = interaction.user.id == author_id
        is_mod = bool(
            interaction.guild and interaction.permissions.manage_messages
        )
        is_owner = await self.bot.is_owner(interaction.user)
        if not (is_poster or is_mod or is_owner):
            await interaction.response.send_message(
                "Only the person who posted the link (or a moderator) can remove this embed.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        deleted = await self.delete_tracked_messages(source_msg_id)
        if deleted:
            return

        channel = interaction.channel
        if channel is not None:
            for mid in extra_msg_ids:
                if interaction.message and mid == interaction.message.id:
                    continue
                try:
                    await channel.get_partial_message(mid).delete()
                except discord.HTTPException:
                    pass
        try:
            if interaction.message:
                await interaction.message.delete()
        except discord.HTTPException:
            pass

    def _gdl_base_cmd(self) -> list[str]:
        cmd = [sys.executable, "-m", "gallery_dl"]
        if self.gdl_config.exists() and self.gdl_config.stat().st_size > 2:
            cmd += ["-c", str(self.gdl_config)]
        if self.cookies_file.exists():
            cmd += ["--cookies", str(self.cookies_file)]
        return cmd

    def extract_matching_urls(self, content: str) -> list[tuple[str, bool]]:
        matches: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for left_bracket, url, right_bracket in URL_REGEX.findall(content):
            if left_bracket == "<" and right_bracket == ">":
                continue

            clean_url = clean_extracted_url(url)
            if not clean_url:
                continue
            normalized = normalize_url(clean_url)
            host = urlparse(normalized).netloc.lower()

            if any(host == d or host.endswith(f".{d}") for d in IGNORED_DOMAINS):
                continue

            is_extra = any(host == d or host.endswith(f".{d}") for d in EXTRA_DOMAINS)
            is_gdl = False
            if not is_extra:
                try:
                    is_gdl = gallery_dl.extractor.find(normalized) is not None
                except Exception:
                    is_gdl = False

            if not (is_extra or is_gdl):
                continue

            if normalized in seen:
                continue
            seen.add(normalized)

            is_spoiler = bool(
                re.search(rf"\|\|[^|]*{re.escape(clean_url)}[^|]*\|\|", content)
            )
            matches.append((normalized, is_spoiler))
        return matches

    async def fetch_range_one_cover(
        self, url: str, target_dir: Path, max_file_bytes: int, write_metadata: bool = False
    ) -> Path | None:
        """Uses gallery-dl --range 1 to grab the full-resolution page 1 cover."""
        cmd = self._gdl_base_cmd() + ["--range", "1", "--filesize-max", "150M"]
        if write_metadata:
            cmd.append("--write-metadata")
        cmd += ["-D", str(target_dir), url]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            await asyncio.wait_for(proc.communicate(), timeout=25)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None

        files = [
            p
            for p in target_dir.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS and p.stat().st_size > 0
        ]
        if not files:
            return None

        cover = await asyncio.to_thread(
            optimize_image, files[0], max_file_bytes, max_file_bytes
        )
        return cover if cover.stat().st_size <= max_file_bytes else None

    async def handle_exhentai(
        self,
        message: discord.Message,
        url: str,
        gid: str,
        token: str,
        is_spoiler: bool,
    ):
        """Posts a cover + metadata embed using E-Hentai's gdata API, plus a public mirror or alternative link."""
        api_url = "https://api.e-hentai.org/api.php"
        payload = {
            "method": "gdata",
            "gidlist": [[int(gid), token]],
            "namespace": 1,
        }
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT)
            if message.guild
            else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_file_bytes = int(guild_limit * 0.85)
        is_ex = "exhentai.org" in urlparse(url).netloc.lower()

        session = self.get_http_session()
        timeout = aiohttp.ClientTimeout(total=15)
        async with session.post(
            api_url, json=payload, headers=headers, timeout=timeout
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"E-Hentai API returned HTTP {resp.status}")
            data = await resp.json(content_type=None)

        gmeta_list = data.get("gmetadata") or []
        if not gmeta_list or "error" in gmeta_list[0]:
            err = gmeta_list[0].get("error") if gmeta_list else "Gallery not found"
            raise RuntimeError(f"E-Hentai API error: {err}")

        meta = gmeta_list[0]
        title = html.unescape(meta.get("title") or "Untitled Gallery")
        if len(title) > 256:
            title = title[:253] + "..."

        category = meta.get("category") or "Unknown"
        rating = meta.get("rating") or "N/A"
        uploader = meta.get("uploader") or "Unknown"
        filecount = meta.get("filecount") or "?"
        tags = meta.get("tags") or []
        thumb_url = meta.get("thumb") or ""

        grouped: dict[str, list[str]] = {}
        for tag in tags:
            if ":" in tag:
                ns, val = tag.split(":", 1)
            else:
                ns, val = "misc", tag
            grouped.setdefault(ns, []).append(val)

        tag_lines = [f"{ns}: {', '.join(vals)}" for ns, vals in grouped.items()]
        tag_text = "\n".join(tag_lines)
        if len(tag_text) > 1024:
            tag_text = tag_text[:1021] + "..."

        embed = discord.Embed(title=title, url=url)
        embed.add_field(name="Category", value=str(category), inline=True)
        embed.add_field(name="Rating", value=str(rating), inline=True)
        embed.add_field(name="Uploader", value=str(uploader), inline=True)
        if tag_text:
            embed.add_field(name="Tags", value=tag_text, inline=False)
        embed.set_footer(text=f"{filecount} pages")

        extra_buttons: list[tuple[str, str]] = []

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            if is_ex:
                cover_path, public_mirror = await asyncio.gather(
                    self.fetch_range_one_cover(url, tmp_path, max_file_bytes),
                    check_public_ehentai_mirror(session, gid, token),
                )
                if public_mirror:
                    extra_buttons.append(("Public Mirror (E-Hentai)", public_mirror))
                else:
                    q = quote_plus(clean_doujin_search_query(title))
                    extra_buttons.append(
                        ("Find Alternative", f"https://nhentai.net/search/?q={q}")
                    )
            else:
                cover_path = await self.fetch_range_one_cover(
                    url, tmp_path, max_file_bytes
                )

            if cover_path is None and thumb_url:
                candidates = [thumb_url]
                if "s.exhentai.org" in thumb_url:
                    candidates.insert(
                        0, thumb_url.replace("s.exhentai.org", "ehgt.org")
                    )

                for cand in candidates:
                    cand_host = urlparse(cand).netloc
                    cand_cookies = load_cookies_for_host(self.cookies_file, cand_host)
                    try:
                        async with session.get(
                            cand,
                            headers=headers,
                            cookies=cand_cookies or None,
                            timeout=timeout,
                        ) as t_resp:
                            if t_resp.status == 200:
                                raw = await t_resp.read()
                                if raw:
                                    suffix = Path(urlparse(cand).path).suffix.lower()
                                    ext = suffix if suffix in IMAGE_EXTS else ".jpg"
                                    cover_path = tmp_path / f"cover{ext}"
                                    cover_path.write_bytes(raw)
                                    break
                    except Exception:
                        continue

            if message.id in self.deleted_sources:
                return

            view = SourceLinkView(
                url,
                extra_buttons=extra_buttons,
                author_id=message.author.id,
                source_msg_id=message.id,
                cog=self,
            )
            if cover_path and cover_path.exists():
                out_name = f"cover{cover_path.suffix.lower()}"
                cover_file = discord.File(
                    str(cover_path),
                    filename=out_name,
                    spoiler=is_spoiler,
                )
                if is_spoiler:
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
                else:
                    embed.set_image(url=f"attachment://{out_name}")
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
            else:
                sent = await message.channel.send(embed=embed, view=view)

            await self.record_bot_message(message.id, sent)

        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass

    async def handle_doujinshi_cover(
        self, message: discord.Message, url: str, is_spoiler: bool
    ) -> bool:
        """Generic cover + metadata embed for nhentai, hitomi, and myreadingmanga via gallery-dl --range 1."""
        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT)
            if message.guild
            else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_file_bytes = int(guild_limit * 0.85)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cover_path = await self.fetch_range_one_cover(
                url, tmp_path, max_file_bytes, write_metadata=True
            )

            meta: dict = {}
            for jf in sorted(tmp_path.glob("*.json"), key=natural_sort_key):
                try:
                    meta = json.loads(jf.read_text(encoding="utf-8"))
                    break
                except Exception:
                    continue

            if not cover_path and not meta:
                return False

            if message.id in self.deleted_sources:
                return True

            title = str(meta.get("title") or meta.get("title_en") or "Gallery")
            title = html.unescape(title).strip()
            if len(title) > 256:
                title = title[:253] + "..."

            embed = discord.Embed(title=title, url=url)

            artists = meta.get("artist") or meta.get("artists") or meta.get("author")
            if isinstance(artists, list):
                artist_str = ", ".join(str(a) for a in artists if a)
            elif isinstance(artists, dict):
                artist_str = str(artists.get("name") or "")
            else:
                artist_str = str(artists or "")
            if artist_str:
                embed.add_field(name="Artist", value=artist_str[:256], inline=True)

            lang = meta.get("language") or meta.get("lang")
            if lang:
                embed.add_field(name="Language", value=str(lang), inline=True)

            count = meta.get("count") or meta.get("num_pages")
            if count:
                embed.set_footer(text=f"{count} pages")

            raw_tags = meta.get("tags") or []
            if isinstance(raw_tags, list) and raw_tags:
                tag_str = ", ".join(str(t) for t in raw_tags)
                if len(tag_str) > 1024:
                    tag_str = tag_str[:1021] + "..."
                embed.add_field(name="Tags", value=tag_str, inline=False)

            view = SourceLinkView(
                url,
                author_id=message.author.id,
                source_msg_id=message.id,
                cog=self,
            )
            if cover_path and cover_path.exists():
                out_name = f"cover{cover_path.suffix.lower()}"
                cover_file = discord.File(
                    str(cover_path), filename=out_name, spoiler=is_spoiler
                )
                if is_spoiler:
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
                else:
                    embed.set_image(url=f"attachment://{out_name}")
                    sent = await message.channel.send(
                        embed=embed, file=cover_file, view=view
                    )
            else:
                sent = await message.channel.send(embed=embed, view=view)

            await self.record_bot_message(message.id, sent)

        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass
        return True

    async def post_bilibili_embed_fallback(
        self,
        message: discord.Message,
        url: str,
        is_spoiler: bool,
        tracker: StatusTracker,
    ) -> bool:
        """Posts a playable vxbilibili/fxbilibili link when direct Bilibili download is blocked or too large."""
        embed_url = to_bilibili_embed_url(url)
        if not embed_url or message.id in self.deleted_sources:
            return False

        content = f"||{embed_url}||" if is_spoiler else f"[Bilibili]({embed_url})"
        view = SourceLinkView(
            url,
            author_id=message.author.id,
            source_msg_id=message.id,
            cog=self,
        )
        sent = await message.channel.send(
            content=content,
            view=view,
            suppress_embeds=False,
        )
        await self.record_bot_message(message.id, sent)
        try:
            await message.edit(suppress=True)
        except discord.HTTPException:
            pass
        await tracker.delete()
        return True

    async def resolve_gallery_dl(
        self, url: str
    ) -> tuple[list[tuple[list[str], dict]], str | None, str | None]:
        """Resolves direct media URLs (with fast candidates first), headers, author, and caption."""
        cmd = self._gdl_base_cmd() + ["-J", url]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return [], None, None

        if stderr:
            err_str = stderr.decode("utf-8", errors="replace").strip()
            await self.notify_cookie_expiry(url, err_str)

        if proc.returncode != 0 or not stdout:
            return [], None, None

        try:
            items = json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return [], None, None

        media_entries: list[tuple[list[str], dict]] = []
        best_author = None
        best_body = None

        from media.captions import parse_author_and_body

        for entry in items:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            code = entry[0]
            meta = None

            if code == 3 and isinstance(entry[1], str):
                media_url = entry[1]
                meta = (
                    entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
                )
                headers = {}
                if isinstance(meta.get("_http_headers"), dict):
                    headers.update(
                        {str(k): str(v) for k, v in meta["_http_headers"].items()}
                    )
                if "pixiv" in url.lower() or "pximg.net" in media_url.lower():
                    headers.setdefault("Referer", "https://www.pixiv.net/")

                candidates = []
                master_url = to_pixiv_master_url(media_url, meta)
                if master_url and master_url != media_url:
                    candidates.append(master_url)
                candidates.append(media_url)

                media_entries.append((candidates, headers))
            elif code == 2 and isinstance(entry[1], dict):
                meta = entry[1]

            if meta:
                author, body = parse_author_and_body(meta)
                if author and not best_author:
                    best_author = author
                if body and not best_body:
                    best_body = body

        return media_entries, best_author, best_body

    async def parallel_download_urls(
        self,
        entries: list[tuple[list[str], dict]],
        target_dir: Path,
        tracker: StatusTracker,
    ) -> list[Path]:
        """Downloads resolved direct URLs concurrently with automatic candidate fallback & retry."""
        semaphore = asyncio.Semaphore(CONCURRENT_DOWNLOADS)
        timeout = aiohttp.ClientTimeout(total=45, sock_read=20)
        session = self.get_http_session()
        total = len(entries)
        completed = 0

        async def fetch_one(
            idx: int,
            candidate_urls: list[str],
            extra_headers: dict,
        ) -> Path | None:
            nonlocal completed

            async with semaphore:
                for media_url in candidate_urls:
                    if not media_url.startswith(("http://", "https://")):
                        continue

                    parsed = urlparse(media_url)
                    suffix = Path(parsed.path).suffix.lower()
                    if suffix not in MEDIA_EXTS:
                        suffix = ""

                    for attempt in range(2):
                        try:
                            req_cookies = load_cookies_for_host(
                                self.cookies_file, parsed.netloc
                            )
                            async with session.get(
                                media_url,
                                headers=extra_headers or None,
                                cookies=req_cookies or None,
                                timeout=timeout,
                            ) as resp:
                                if resp.status != 200:
                                    logger.info(
                                        f"[Media] HTTP {resp.status} for {media_url}"
                                    )
                                    break

                                cl_header = resp.headers.get("Content-Length")
                                if cl_header:
                                    try:
                                        if int(cl_header) > MAX_DOWNLOAD_BYTES:
                                            logger.warning(
                                                f"[Media] Skipping oversized download ({cl_header} bytes) for {media_url}"
                                            )
                                            break
                                    except ValueError:
                                        pass

                                ctype = (
                                    resp.headers.get("Content-Type", "")
                                    .split(";")[0]
                                    .strip()
                                    .lower()
                                )
                                if ctype and (
                                    ctype.startswith("text/")
                                    or "html" in ctype
                                    or "json" in ctype
                                ):
                                    logger.info(
                                        f"[Media] Skipping non-media response ({ctype}) for {media_url}"
                                    )
                                    break

                                if not suffix:
                                    guessed = mimetypes.guess_extension(ctype) or ""
                                    suffix = ".jpg" if guessed == ".jpe" else guessed
                                if suffix.lower() not in MEDIA_EXTS:
                                    break

                                out_path = target_dir / f"{idx:04d}{suffix.lower()}"
                                partial = out_path.with_suffix(".part")
                                try:
                                    bytes_written = 0
                                    oversized = False
                                    with partial.open("wb") as fp:
                                        async for chunk in resp.content.iter_chunked(65536):
                                            bytes_written += len(chunk)
                                            if bytes_written > MAX_DOWNLOAD_BYTES:
                                                oversized = True
                                                break
                                            fp.write(chunk)

                                    if oversized:
                                        logger.warning(
                                            f"[Media] Aborted download exceeding {MAX_DOWNLOAD_BYTES} bytes for {media_url}"
                                        )
                                    elif bytes_written == 0:
                                        logger.info(
                                            f"[Media] Empty 0-byte response for {media_url}"
                                        )
                                    else:
                                        partial.replace(out_path)
                                except BaseException:
                                    try:
                                        partial.unlink(missing_ok=True)
                                    except OSError:
                                        logger.warning("Could not remove partial download %s", partial, exc_info=True)
                                    raise
                                if oversized or bytes_written == 0:
                                    partial.unlink(missing_ok=True)
                                    break

                                completed += 1
                                if total > 4:
                                    await tracker.update(
                                        f"⏳ Downloading files... ({completed}/{total})"
                                    )
                                return out_path
                        except Exception as e:
                            logger.info(
                                f"[Media] Fetch attempt {attempt + 1} failed for {media_url}: "
                                f"{type(e).__name__}: {e}"
                            )
                            if attempt == 0:
                                await asyncio.sleep(0.5)

            return None

        tasks_list = [
            fetch_one(i, candidates, hdrs)
            for i, (candidates, hdrs) in enumerate(entries)
        ]
        results = await asyncio.gather(*tasks_list)

        downloaded = [
            p for p in results if p is not None and p.exists() and p.stat().st_size > 0
        ]
        return sorted(downloaded, key=natural_sort_key)

    async def fallback_cli_download(
        self, url: str, target_dir: Path, max_file_mb: int
    ) -> tuple[list[Path], str | None, str | None]:
        """Fallback for complex extractors (ugoira, m3u8 streams, yt-dlp videos)."""
        files: list[Path] = []

        try:
            has_gdl_extractor = gallery_dl.extractor.find(url) is not None
        except Exception:
            has_gdl_extractor = False

        if has_gdl_extractor:
            gdl_cmd = self._gdl_base_cmd() + [
                "--filesize-max",
                "150M",
                "--write-metadata",
                "-D",
                str(target_dir),
                url,
            ]
            proc = await asyncio.create_subprocess_exec(
                *gdl_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, gdl_err = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError("Download timed out after 2 minutes.")

            files = [
                p
                for p in target_dir.iterdir()
                if p.is_file() and p.suffix.lower() in MEDIA_EXTS and p.stat().st_size > 0
            ]
            if not files and gdl_err:
                gdl_err_str = gdl_err.decode("utf-8", errors="replace").strip()
                logger.info(f"[gallery-dl stderr] {gdl_err_str}")
                await self.notify_cookie_expiry(url, gdl_err_str)

        if not files:
            vid_cap = max(1, max_file_mb - 1)
            fmt = (
                f"bv*[filesize_approx<{vid_cap}M]+ba[filesize_approx<2M]/"
                f"b[filesize_approx<{max_file_mb}M]/"
                f"bv*[height<=480]+ba/b[height<=480]/"
                f"bv*[height<=360]+ba/b[height<=360]/b"
            )
            yt_cmd = [
                sys.executable,
                "-m",
                "yt_dlp",
                "--write-info-json",
                "--no-playlist",
                "-f",
                fmt,
                "--merge-output-format",
                "mp4",
                "-o",
                str(target_dir / "%(id)s.%(ext)s"),
            ]
            if host_matches(url, ("bilibili.com", "b23.tv")):
                yt_cmd += [
                    "--http-chunk-size",
                    "10M",
                    "--add-headers",
                    "Referer:https://www.bilibili.com/",
                    "--user-agent",
                    DEFAULT_USER_AGENT,
                ]
            if self.cookies_file.exists():
                yt_cmd += ["--cookies", str(self.cookies_file)]
            yt_cmd.append(url)

            proc = await asyncio.create_subprocess_exec(
                *yt_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, yt_err = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError("Video download timed out after 2 minutes.")

            if yt_err:
                yt_err_str = yt_err.decode("utf-8", errors="replace").strip()
                logger.info(f"[yt-dlp stderr] {yt_err_str}")
                await self.notify_cookie_expiry(url, yt_err_str)

            files = [
                p
                for p in target_dir.iterdir()
                if p.is_file() and p.suffix.lower() in MEDIA_EXTS and p.stat().st_size > 0
            ]

        author, body = extract_metadata_from_dir(target_dir)
        return sorted(files, key=natural_sort_key), author, body

    async def prompt_large_upload(
        self, message: discord.Message, count: int, mode: str, user_name: str
    ) -> tuple[bool, discord.Message]:
        from media.ui import ConfirmUploadView

        deadline_ts = int(time.time()) + 30
        deadline_str = f"<t:{deadline_ts}:R>"
        view = ConfirmUploadView(message.author.id, count, mode, user_name)
        prompt_text = get_caim_line(
            mode, "prompt", count=count, deadline=deadline_str, user=user_name
        )
        prompt_msg = await message.reply(
            prompt_text, view=view, mention_author=False
        )
        await self.record_bot_message(message.id, prompt_msg)
        await view.wait()
        if not view.confirmed:
            if view.confirmed is None:
                try:
                    await prompt_msg.edit(
                        content=get_caim_line(mode, "timeout", user=user_name),
                        view=None,
                    )
                except discord.HTTPException:
                    pass
            return False, prompt_msg
        return True, prompt_msg

    async def process_message_targets(
        self, message: discord.Message, targets: list[tuple[str, bool]]
    ):
        if not targets:
            return

        in_maint, maint_reason = self.get_maintenance_state()
        if in_maint:
            now = time.monotonic()
            last_sent = self.maint_notice_cooldowns.get(message.channel.id, 0.0)
            if now - last_sent >= 60.0:
                self.maint_notice_cooldowns[message.channel.id] = now
                try:
                    sent = await message.reply(
                        f"🔧 **{maint_reason}** (Auto-embedding is paused until I'm back!)",
                        mention_author=False,
                    )
                    await self.record_bot_message(message.id, sent)
                except discord.HTTPException:
                    pass
            return

        for url, is_spoiler in targets:
            if message.id in self.deleted_sources:
                break
            await self.handle_url(message, url, is_spoiler)

    def next_greeting(self, user_name: str) -> str:
        """Cycles through Caim's greeting lines in shuffled order without back-to-back repeats."""
        if not self._greet_bag:
            pool = (
                list(CAIM_DIALOGUE["happy"]["greet"])
                + list(CAIM_DIALOGUE["blunt"]["greet"])
            )
            random.shuffle(pool)
            if len(pool) > 1 and pool[-1] == self._last_greet:
                pool[0], pool[-1] = pool[-1], pool[0]
            self._greet_bag = pool
        template = self._greet_bag.pop()
        self._last_greet = template
        return template.format(user=user_name)

    @commands.hybrid_command(
        name="hi",
        aliases=["hello", "hey", "yo"],
        description="Say hi to Caim! (or check if he's awake).",
    )
    async def greet_command(self, ctx: commands.Context):
        """Quick alive-check / in-character greeting from Caim."""
        await ctx.reply(
            self.next_greeting(ctx.author.display_name),
            mention_author=False,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.content:
            return

        if message.channel.id in self.ignored_channels:
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        targets = self.extract_matching_urls(message.content)
        if targets:
            await self.process_message_targets(message, targets)
            return

        if self.bot.user is not None:
            uid = self.bot.user.id
            is_direct_mention = (
                f"<@{uid}>" in message.content or f"<@!{uid}>" in message.content
            )
            if is_direct_mention and not message.content.lstrip().startswith("!"):
                now = time.monotonic()
                if now - self.greet_cooldowns.get(message.channel.id, 0.0) >= 3.0:
                    self.greet_cooldowns[message.channel.id] = now
                    try:
                        await message.reply(
                            self.next_greeting(message.author.display_name),
                            mention_author=False,
                        )
                    except discord.HTTPException:
                        pass

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if after.author.bot or not after.content:
            return

        if before.content == after.content:
            return

        if after.channel.id in self.ignored_channels:
            return

        before_urls = {url for url, _ in self.extract_matching_urls(before.content or "")}
        after_targets = self.extract_matching_urls(after.content)
        new_targets = [
            (url, is_spoiler)
            for url, is_spoiler in after_targets
            if url not in before_urls
        ]
        await self.process_message_targets(after, new_targets)

    async def handle_url(self, message: discord.Message, url: str, is_spoiler: bool):
        try:
            await message.add_reaction("⏳")
        except discord.HTTPException:
            pass

        mode = random.choice(("happy", "blunt"))
        user_name = message.author.display_name
        tracker = StatusTracker(message, cog=self)
        tracker.start_watchdog(mode, user_name)
        prompted = False

        guild_limit = (
            max(message.guild.filesize_limit, DEFAULT_DM_UPLOAD_LIMIT)
            if message.guild
            else DEFAULT_DM_UPLOAD_LIMIT
        )
        max_batch_bytes = int(guild_limit * 0.90)
        max_file_bytes = int(guild_limit * 0.85)
        max_file_mb = max(1, int(guild_limit / (1024 * 1024)))
        is_bilibili = host_matches(url, ("bilibili.com", "b23.tv"))
        session = self.get_http_session()

        sem_held = False
        try:
            await self.download_semaphore.acquire()
            sem_held = True

            eh_match = EXHENTAI_GALLERY_REGEX.search(url)
            if eh_match:
                gid, token = eh_match.groups()
                await self.handle_exhentai(message, url, gid, token, is_spoiler)
                await tracker.delete()
                return

            if host_matches(url, DOUJINSHI_COVER_DOMAINS):
                handled = await self.handle_doujinshi_cover(message, url, is_spoiler)
                if handled:
                    await tracker.delete()
                    return

            is_twitter = bool(TWITTER_STATUS_REGEX.search(url))
            fx_author = None
            fx_body = None
            ref_author = None
            ref_body = None
            fx_media_entries: list[tuple[list[str], dict]] = []
            fx_ok = False

            t0 = time.monotonic()
            if is_twitter:
                (media_entries, pre_author, pre_body), (
                    fx_author,
                    fx_body,
                    ref_author,
                    ref_body,
                    fx_media_entries,
                    fx_ok,
                ) = await asyncio.gather(
                    self.resolve_gallery_dl(url),
                    fetch_twitter_details(url, session),
                )
                if not media_entries and fx_media_entries:
                    logger.info(
                        f"[Media] Using fxtwitter media fallback ({len(fx_media_entries)} URLs)"
                    )
                    media_entries = fx_media_entries
            else:
                media_entries, pre_author, pre_body = await self.resolve_gallery_dl(url)

            logger.info(
                f"[Media] Resolved {len(media_entries)} URLs in {time.monotonic() - t0:.1f}s"
            )

            if message.id in self.deleted_sources:
                return

            if len(media_entries) > 10:
                prompted = True
                await tracker.delete()
                self.download_semaphore.release()
                sem_held = False
                confirmed, prompt_msg = await self.prompt_large_upload(
                    message, len(media_entries), mode, user_name
                )
                tracker.msg = prompt_msg
                if not confirmed or message.id in self.deleted_sources:
                    return
                await self.download_semaphore.acquire()
                sem_held = True
                tracker.start_watchdog(mode, user_name)

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                files: list[Path] = []
                dl_author = None
                dl_body = None

                t1 = time.monotonic()
                if media_entries:
                    files = await self.parallel_download_urls(
                        media_entries, tmp_path, tracker
                    )
                    logger.info(
                        f"[Media] Parallel downloaded {len(files)}/{len(media_entries)} "
                        f"in {time.monotonic() - t1:.1f}s"
                    )

                if message.id in self.deleted_sources:
                    return

                if not files and not (is_twitter and fx_ok and not fx_media_entries):
                    logger.info("[Media] Falling back to CLI downloader...")
                    files, dl_author, dl_body = await self.fallback_cli_download(
                        url, tmp_path, max_file_mb
                    )

                if not files and (
                    "xhslink.com" in url.lower() or "xiaohongshu.com" in url.lower()
                ):
                    logger.info("[Media] Trying fxrednote fallback...")
                    xhs_entries, xhs_author, xhs_body = await fetch_rednote_fallback(
                        url, session
                    )
                    if xhs_entries:
                        files = await self.parallel_download_urls(
                            xhs_entries, tmp_path, tracker
                        )
                        dl_author = dl_author or xhs_author
                        dl_body = dl_body or xhs_body

                if not files and BILIBILI_DYNAMIC_REGEX.search(url):
                    logger.info("[Media] Trying Bilibili dynamic API fallback...")
                    bili_entries, bili_author, bili_body = (
                        await fetch_bilibili_dynamic_fallback(
                            url, session, self.cookies_file
                        )
                    )
                    if bili_entries:
                        files = await self.parallel_download_urls(
                            bili_entries, tmp_path, tracker
                        )
                    dl_author = dl_author or bili_author
                    dl_body = dl_body or bili_body

                if message.id in self.deleted_sources:
                    return

                author = dl_author or pre_author or fx_author
                body = dl_body or pre_body or fx_body

                if body:
                    body = await expand_short_urls(body, session)
                if ref_body:
                    ref_body = await expand_short_urls(ref_body, session)

                translation = None
                ref_translation = None
                tl_tasks = []
                if body:
                    tl_tasks.append(translate_to_english(body, session))
                if ref_body:
                    tl_tasks.append(translate_to_english(ref_body, session))

                if tl_tasks:
                    tl_results = await asyncio.gather(*tl_tasks)
                    idx_tl = 0
                    if body:
                        translation = tl_results[idx_tl]
                        idx_tl += 1
                    if ref_body:
                        ref_translation = tl_results[idx_tl]

                header, preview_urls = format_post_header(
                    author,
                    body,
                    url,
                    translation=translation,
                    ref_author=ref_author,
                    ref_body=ref_body,
                    ref_translation=ref_translation,
                    is_spoiler=is_spoiler,
                )
                if is_spoiler:
                    header = wrap_spoiler(header)

                link_view = SourceLinkView(
                    url,
                    author_id=message.author.id,
                    source_msg_id=message.id,
                    cog=self,
                )

                if not files:
                    if is_bilibili and await self.post_bilibili_embed_fallback(
                        message, url, is_spoiler, tracker
                    ):
                        return
                    if is_twitter and (translation or ref_translation or ref_body):
                        allow_embed = bool(preview_urls) and not is_spoiler
                        sent = await message.channel.send(
                            content=header,
                            view=link_view,
                            suppress_embeds=not allow_embed,
                        )
                        await self.record_bot_message(message.id, sent)
                        try:
                            await message.edit(suppress=True)
                        except discord.HTTPException:
                            pass
                        await tracker.delete()
                    elif not is_twitter or not fx_ok or fx_media_entries or tracker.msg:
                        await tracker.update(
                            get_caim_line(mode, "fail", user=user_name), force=True
                        )
                    return

                if not prompted and len(files) > 10:
                    await tracker.delete()
                    self.download_semaphore.release()
                    sem_held = False
                    confirmed, prompt_msg = await self.prompt_large_upload(
                        message, len(files), mode, user_name
                    )
                    tracker.msg = prompt_msg
                    if not confirmed or message.id in self.deleted_sources:
                        return
                    await self.download_semaphore.acquire()
                    sem_held = True
                    tracker.start_watchdog(mode, user_name)

                raw_total_bytes = sum(f.stat().st_size for f in files)
                raw_mb = raw_total_bytes / (1024 * 1024)

                if len(files) > 3 and raw_total_bytes > GALLERY_OPTIMIZE_THRESHOLD:
                    target_bytes = min(max_file_bytes, GALLERY_TARGET_FILE_BYTES)
                else:
                    target_bytes = max_file_bytes

                has_oversized_video = any(
                    f.suffix.lower() in VIDEO_EXTS
                    and f.stat().st_size > max_file_bytes
                    for f in files
                )
                if tracker.msg is not None or raw_mb > 15 or has_oversized_video:
                    status_label = (
                        f"⏳ Compressing video ({raw_mb:.1f} MB)..."
                        if has_oversized_video and len(files) == 1
                        else f"⏳ Optimizing {len(files)} files ({raw_mb:.1f} MB total)..."
                    )
                    await tracker.update(status_label, force=True)

                async def _optimize_one(f: Path) -> Path:
                    try:
                        if (
                            f.suffix.lower() in VIDEO_EXTS
                            and f.stat().st_size > max_file_bytes
                        ):
                            shrunk = await compress_video_to_limit(f, max_file_bytes)
                            return shrunk if shrunk is not None else f
                        return await asyncio.to_thread(
                            optimize_image, f, max_file_bytes, target_bytes
                        )
                    except Exception as e:
                        logger.warning(f"[Media] Optimization error for {f.name}: {e}")
                        return f

                t2 = time.monotonic()
                compressed = await asyncio.gather(
                    *(_optimize_one(f) for f in files)
                )
                processed_files = [
                    p for p in compressed if p.stat().st_size <= max_file_bytes
                ]
                final_mb = sum(p.stat().st_size for p in processed_files) / (
                    1024 * 1024
                )
                logger.info(
                    f"[Media] Optimized {raw_mb:.1f} MB -> {final_mb:.1f} MB "
                    f"in {time.monotonic() - t2:.1f}s"
                )

                if not processed_files:
                    if is_bilibili and await self.post_bilibili_embed_fallback(
                        message, url, is_spoiler, tracker
                    ):
                        return
                    await tracker.update(
                        get_caim_line(
                            mode, "too_large", user=user_name, limit=max_file_mb
                        ),
                        force=True,
                    )
                    return

                batches: list[list[Path]] = []
                current_batch: list[Path] = []
                current_size = 0

                for path in processed_files:
                    size = path.stat().st_size
                    if current_batch and (
                        len(current_batch) >= 10
                        or current_size + size > max_batch_bytes
                    ):
                        batches.append(current_batch)
                        current_batch = []
                        current_size = 0
                    current_batch.append(path)
                    current_size += size

                if current_batch:
                    batches.append(current_batch)

                uploaded_any = False
                batch_msg_ids: list[int] = []
                for idx, batch in enumerate(batches):
                    if message.id in self.deleted_sources:
                        break
                    if tracker.msg is not None or len(batches) > 1:
                        await tracker.update(
                            f"⏳ Uploading batch {idx + 1}/{len(batches)} to Discord "
                            f"({len(batch)} files)...",
                            force=True,
                        )
                    t_up = time.monotonic()
                    discord_files = [
                        discord.File(str(path), spoiler=is_spoiler) for path in batch
                    ]
                    sent = await message.channel.send(
                        files=discord_files,
                        suppress_embeds=True,
                    )
                    await self.record_bot_message(message.id, sent)
                    batch_msg_ids.append(sent.id)
                    logger.info(
                        f"[Media] Uploaded batch {idx + 1}/{len(batches)} "
                        f"in {time.monotonic() - t_up:.1f}s"
                    )
                    uploaded_any = True

                if uploaded_any and message.id not in self.deleted_sources:
                    allow_embed = bool(preview_urls) and not is_spoiler
                    header_view = SourceLinkView(
                        url,
                        author_id=message.author.id,
                        source_msg_id=message.id,
                        cog=self,
                        extra_msg_ids=batch_msg_ids,
                    )
                    sent_header = await message.channel.send(
                        content=header,
                        view=header_view,
                        suppress_embeds=not allow_embed,
                    )
                    await self.record_bot_message(message.id, sent_header)
                    try:
                        await message.edit(suppress=True)
                    except discord.HTTPException:
                        pass
                    await tracker.delete()

        except discord.Forbidden:
            logger.info(
                f"[Media] Missing channel permissions in #{getattr(message.channel, 'name', message.channel.id)}"
            )
            try:
                await message.add_reaction("🚫")
            except discord.HTTPException:
                pass
        except Exception as e:
            logger.exception(f"Error handling {url}")
            if message.id not in self.deleted_sources:
                if "timed out" in str(e).lower():
                    await tracker.update(
                        get_caim_line(mode, "timeout_dl", user=user_name), force=True
                    )
                else:
                    await tracker.update(
                        get_caim_line(mode, "fail", user=user_name),
                        force=True,
                    )
        finally:
            if sem_held:
                self.download_semaphore.release()
            tracker.stop_watchdog()
            if self.bot.user is not None:
                try:
                    await message.remove_reaction("⏳", self.bot.user)
                except discord.HTTPException:
                    pass


async def setup(bot: commands.Bot):
    await bot.add_cog(MediaCog(bot))
