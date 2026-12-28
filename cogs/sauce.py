import io
import logging
import os
import random
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from media.dialogue import get_sauce_line
from media.extractors import fetch_og_image_from_url, fetch_twitter_details
from media.network import SSRFBlockedError, create_safe_http_session, safe_request
from media.state import DEFAULT_USER_AGENT
from media.urls import (
    IMAGE_EXTS,
    URL_REGEX,
    clean_extracted_url,
    host_matches,
    is_safe_public_url,
    validate_public_url,
)

logger = logging.getLogger("caim.sauce")

SAUCE_IMAGE_EXTS = tuple(IMAGE_EXTS) + (".gif",)
MAX_DISCORD_BUTTON_URL_LEN = 512
MAX_SAUCE_IMAGE_BYTES = 10 * 1024 * 1024


def is_direct_image_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return path.endswith(SAUCE_IMAGE_EXTS)


def extract_image_url(message: discord.Message) -> str | None:
    """Finds the first image URL from attachments, embeds, or direct image links in content."""
    for att in message.attachments:
        if att.content_type and att.content_type.startswith("image/"):
            return att.url
        if att.filename.lower().endswith(SAUCE_IMAGE_EXTS):
            return att.url

    for emb in message.embeds:
        if emb.image and emb.image.url:
            return emb.image.url
        if emb.thumbnail and emb.thumbnail.url:
            return emb.thumbnail.url

    if message.content:
        for raw_url in URL_REGEX.findall(message.content):
            candidate = raw_url[1] if isinstance(raw_url, tuple) else raw_url
            clean = clean_extracted_url(candidate)
            if is_direct_image_url(clean):
                return clean

    return None


class ReverseSearchView(discord.ui.View):
    def __init__(self, image_url: str):
        super().__init__(timeout=None)
        if host_matches(image_url, ("pximg.net",)):
            return

        encoded = quote_plus(image_url)
        buttons = [
            ("SauceNAO", f"https://saucenao.com/search.php?url={encoded}"),
            ("ASCII2D", f"https://ascii2d.net/search/url/{encoded}"),
            ("Google Lens", f"https://lens.google.com/uploadbyurl?url={encoded}"),
        ]
        for label, target in buttons:
            if len(target) <= MAX_DISCORD_BUTTON_URL_LEN:
                self.add_item(
                    discord.ui.Button(
                        style=discord.ButtonStyle.link,
                        label=label,
                        url=target,
                    )
                )


class SauceCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._own_session: aiohttp.ClientSession | None = None
        self.ctx_menu = app_commands.ContextMenu(
            name="Find Sauce",
            callback=self.find_sauce_context,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )
        self.bot.tree.add_command(self.ctx_menu)

    def get_http_session(self) -> aiohttp.ClientSession:
        """Returns the bot's shared aiohttp ClientSession, creating a fallback if needed."""
        session = getattr(self.bot, "http_session", None)
        if session is not None and not session.closed:
            return session
        if self._own_session is None or self._own_session.closed:
            self._own_session = create_safe_http_session()
        return self._own_session

    async def cog_unload(self):
        self.bot.tree.remove_command(self.ctx_menu.name, type=self.ctx_menu.type)
        if self._own_session is not None and not self._own_session.closed:
            await self._own_session.close()
            self._own_session = None

    async def resolve_image_from_url(self, raw_url: str) -> str | None:
        """Resolves a direct image URL from a raw image link or a webpage link (Twitter, Pixiv, etc.)."""
        url = clean_extracted_url(raw_url.strip("<>|"))
        if not is_safe_public_url(url) or not await validate_public_url(url):
            return None

        if is_direct_image_url(url):
            return url

        session = self.get_http_session()
        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None:
            if "twitter.com" in url.lower() or "x.com" in url.lower():
                try:
                    _, _, _, _, fx_entries, _ = await fetch_twitter_details(url, session)
                    for candidates, _ in fx_entries:
                        for cand in candidates:
                            if (
                                is_direct_image_url(cand) or "pbs.twimg.com" in cand
                            ) and await validate_public_url(cand):
                                return cand
                except Exception:
                    pass

            try:
                entries, _, _ = await media_cog.resolve_gallery_dl(url)
                for candidates, _ in entries:
                    for cand in candidates:
                        if cand.startswith(("http://", "https://")) and await validate_public_url(cand):
                            return cand
            except Exception:
                pass

        og_image = await fetch_og_image_from_url(url, session)
        if og_image and await validate_public_url(og_image):
            return og_image
        return None

    async def resolve_image_from_message(self, message: discord.Message) -> str | None:
        """Finds an image from a message, Caim-kun's linked upload, or a URL in the message text."""
        direct = extract_image_url(message)
        if direct:
            return direct

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and hasattr(media_cog, "get_uploaded_message_ids"):
            for mid in media_cog.get_uploaded_message_ids(message.id):
                try:
                    bot_msg = await message.channel.fetch_message(mid)
                    found = extract_image_url(bot_msg)
                    if found:
                        return found
                except discord.HTTPException:
                    continue

        if message.content:
            match = URL_REGEX.search(message.content)
            if match:
                return await self.resolve_image_from_url(match.group(2))

        return None

    async def _fetch_pixiv_bytes(self, image_url: str) -> tuple[bytes, str] | None:
        """Downloads a Pixiv image with Referer header so SauceNAO and Discord can use it."""
        if not await validate_public_url(image_url):
            return None

        session = self.get_http_session()
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.pixiv.net/",
        }
        timeout = aiohttp.ClientTimeout(total=12)
        try:
            async with safe_request(
                session, "GET", image_url, headers=headers, timeout=timeout
            ) as resp:
                if resp.status != 200:
                    return None
                buf = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    buf.extend(chunk)
                    if len(buf) > MAX_SAUCE_IMAGE_BYTES:
                        return None
                if not buf:
                    return None
                suffix = Path(urlparse(str(resp.url)).path).suffix.lower()
                ext = suffix if suffix in SAUCE_IMAGE_EXTS else ".jpg"
                return bytes(buf), ext
        except SSRFBlockedError as e:
            logger.warning(f"[Sauce] Blocked non-public Pixiv preview URL: {e}")
            return None
        except Exception as e:
            logger.info(f"[Sauce] Failed to fetch Pixiv preview: {type(e).__name__}: {e}")
            return None

    async def query_saucenao(
        self,
        image_url: str,
        image_bytes: tuple[bytes, str] | None = None,
    ) -> tuple[list[dict], str | None]:
        """Queries SauceNAO by URL or uploaded bytes, returning (matches, error_kind)."""
        api_key = os.getenv("SAUCENAO_API_KEY")
        if not api_key:
            return [], None

        session = self.get_http_session()
        timeout = aiohttp.ClientTimeout(total=12)

        try:
            if image_bytes is not None:
                raw_bytes, ext = image_bytes
                form = aiohttp.FormData()
                form.add_field("output_type", "2")
                form.add_field("api_key", api_key)
                form.add_field("numres", "3")
                form.add_field(
                    "file",
                    raw_bytes,
                    filename=f"image{ext}",
                    content_type="application/octet-stream",
                )
                req_ctx = session.post(
                    "https://saucenao.com/search.php",
                    data=form,
                    timeout=timeout,
                )
            else:
                params = {
                    "output_type": 2,
                    "api_key": api_key,
                    "numres": 3,
                    "url": image_url,
                }
                req_ctx = session.get(
                    "https://saucenao.com/search.php",
                    params=params,
                    timeout=timeout,
                )

            async with req_ctx as resp:
                if resp.status == 429:
                    return [], "rate_limited"
                if resp.status != 200:
                    logger.warning(f"[Sauce] SauceNAO HTTP {resp.status}")
                    return [], "api_error"
                data = await resp.json(content_type=None)
        except Exception as e:
            logger.warning(f"[Sauce] SauceNAO request failed: {type(e).__name__}: {e}")
            return [], "api_error"

        resp_header = data.get("header") or {}
        status_code = resp_header.get("status", 0)
        status_msg = str(resp_header.get("message") or "").lower()
        if status_code == -2 or any(
            kw in status_msg for kw in ("limit", "rate", "exceeded")
        ):
            return [], "rate_limited"
        if isinstance(status_code, (int, float)) and status_code < 0:
            logger.warning(f"[Sauce] SauceNAO error status {status_code}: {status_msg}")
            return [], "api_error"

        matches = []
        for item in data.get("results") or []:
            header = item.get("header") or {}
            body = item.get("data") or {}
            try:
                sim = float(header.get("similarity", 0))
            except (TypeError, ValueError):
                sim = 0.0
            if sim < 60.0:
                continue

            ext_urls = body.get("ext_urls") or []
            title = (
                body.get("title")
                or body.get("source")
                or body.get("material")
                or header.get("index_name")
                or "Match"
            )
            author = (
                body.get("member_name")
                or body.get("creator")
                or body.get("author_name")
                or body.get("twitter_user_handle")
            )
            if isinstance(author, list):
                author = ", ".join(str(a) for a in author if a)

            matches.append(
                {
                    "similarity": sim,
                    "title": str(title),
                    "author": str(author) if author else None,
                    "url": ext_urls[0] if ext_urls else None,
                }
            )
        return matches, None

    async def build_sauce_response(
        self, image_url: str, mode: str, user_name: str
    ) -> tuple[discord.Embed, discord.ui.View | None, discord.File | None]:
        pixiv_bytes: tuple[bytes, str] | None = None
        if host_matches(image_url, ("pximg.net",)):
            pixiv_bytes = await self._fetch_pixiv_bytes(image_url)

        matches, error_kind = await self.query_saucenao(image_url, image_bytes=pixiv_bytes)
        embed = discord.Embed(title="Sauce Lookup")

        preview_file: discord.File | None = None
        if pixiv_bytes is not None:
            raw_bytes, ext = pixiv_bytes
            fname = f"sauce_preview{ext}"
            preview_file = discord.File(io.BytesIO(raw_bytes), filename=fname)
            embed.set_thumbnail(url=f"attachment://{fname}")
        elif not host_matches(image_url, ("pximg.net",)):
            embed.set_thumbnail(url=image_url)

        if matches:
            lines = []
            for m in matches:
                safe_title = m["title"].replace("[", r"\[").replace("]", r"\]")
                if m["url"]:
                    entry = f"**{m['similarity']:.1f}%** [{safe_title}]({m['url']})"
                else:
                    entry = f"**{m['similarity']:.1f}%** {safe_title}"
                if m["author"]:
                    entry += f" by {m['author']}"
                lines.append(entry)
            embed.description = "\n".join(lines)
        elif error_kind in ("rate_limited", "api_error"):
            embed.description = get_sauce_line(mode, error_kind, user_name)
        elif os.getenv("SAUCENAO_API_KEY"):
            embed.description = get_sauce_line(mode, "no_matches", user_name)
        else:
            embed.description = get_sauce_line(mode, "no_key", user_name)

        view = ReverseSearchView(image_url)
        return embed, (view if view.children else None), preview_file

    @commands.hybrid_command(
        name="sauce",
        description="Find the artist or source of an image, link, or replied-to post",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        image_url="Direct image link or post URL (Twitter/X, Pixiv, etc.)",
        image="Upload an image file to reverse search",
    )
    async def sauce_command(
        self,
        ctx: commands.Context,
        image_url: str | None = None,
        image: discord.Attachment | None = None,
    ):
        """Works as both !sauce and /sauce."""
        mode = random.choice(("happy", "blunt"))
        user_name = ctx.author.display_name

        await ctx.defer()

        target_url = None
        if image is not None:
            target_url = image.url
        elif image_url:
            target_url = await self.resolve_image_from_url(image_url)
        elif ctx.message.reference:
            try:
                ref_msg = await ctx.channel.fetch_message(
                    ctx.message.reference.message_id
                )
                target_url = await self.resolve_image_from_message(ref_msg)
            except discord.HTTPException:
                pass
        if not target_url:
            target_url = await self.resolve_image_from_message(ctx.message)

        if not target_url:
            await ctx.reply(
                get_sauce_line(mode, "no_image_cmd", user_name),
                mention_author=False,
            )
            return

        embed, view, preview_file = await self.build_sauce_response(
            target_url, mode, user_name
        )
        send_kwargs: dict = {"embed": embed, "mention_author": False}
        if view is not None:
            send_kwargs["view"] = view
        if preview_file is not None:
            send_kwargs["file"] = preview_file
        await ctx.reply(**send_kwargs)

    async def find_sauce_context(
        self, interaction: discord.Interaction, message: discord.Message
    ):
        mode = random.choice(("happy", "blunt"))
        user_name = interaction.user.display_name

        await interaction.response.defer(ephemeral=True)
        target_url = await self.resolve_image_from_message(message)
        if not target_url:
            await interaction.followup.send(
                get_sauce_line(mode, "no_image_ctx", user_name), ephemeral=True
            )
            return

        embed, view, preview_file = await self.build_sauce_response(
            target_url, mode, user_name
        )
        send_kwargs: dict = {"embed": embed, "ephemeral": True}
        if view is not None:
            send_kwargs["view"] = view
        if preview_file is not None:
            send_kwargs["file"] = preview_file
        await interaction.followup.send(**send_kwargs)


async def setup(bot: commands.Bot):
    await bot.add_cog(SauceCog(bot))
