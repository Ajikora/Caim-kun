import html
import os
import random
import re
from urllib.parse import quote_plus, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

URL_REGEX = re.compile(r"https?://[^\s<>]+")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")

SAUCE_DIALOGUE = {
    "happy": {
        "no_image_cmd": [
            "Reply to an image with `!sauce` or pass an image/link, {user}! (・ω・)ノ",
            "Huh? I don't see an image there, {user}! Reply to one with `!sauce` or attach it to `/sauce` so I can look it up! (・・?)",
        ],
        "no_image_ctx": [
            "Oops, I couldn't find an image on that message, {user}! (；・∀・)",
            "There's no image here to search! Try right-clicking a message with a picture instead. (´･ω･)",
        ],
        "no_matches": [
            "Aww, SauceNAO didn't find a strong match, {user}. Try the manual buttons below! (；´Д｀)",
            "Hmm, nothing came up on SauceNAO... Maybe one of the links below will catch it! (´• ω •)",
        ],
        "no_key": [
            "Here you go, {user}! Use the buttons below to track down the artist! (ﾉ´ヮ´)ﾉ",
            "Ready to hunt for the source! Pick a search engine below, {user}! ٩(ˊᗜˋ)و",
        ],
    },
    "blunt": {
        "no_image_cmd": [
            "Sigh... You need to reply to an image, attach one, or give me a link, {user}. I'm not a mind reader. (ಠ_ಠ)",
            "There's nothing for me to search here, {user}. Give me an actual image next time. ( ￣っ￣)",
        ],
        "no_image_ctx": [
            "That message doesn't even have an image on it, {user}. How inefficient. (눈_눈)",
            "Hmph. No image found. Don't waste my time on text-only messages. (｀へ´)",
        ],
        "no_matches": [
            "SauceNAO turned up nothing useful. You'll have to check the links below yourself, {user}. (￣ヘ￣)",
            "No solid matches. My simulations can't fix a dead end, so try the buttons below. (¬⤙¬)",
        ],
        "no_key": [
            "Use the links below to find the artist yourself, {user}. (Add `SAUCENAO_API_KEY` to `.env` if you want me to do your dirty work.) (¬_¬)",
            "Here are your search links, {user}. Don't say I never do anything for you. (￣^￣)",
        ],
    },
}


def get_sauce_line(mode: str, event: str, user: str) -> str:
    pool = SAUCE_DIALOGUE.get(mode, SAUCE_DIALOGUE["happy"])[event]
    return random.choice(pool).format(user=user)


def is_direct_image_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return path.endswith(IMAGE_EXTS)


def extract_image_url(message: discord.Message) -> str | None:
    """Finds the first image URL from attachments, embeds, or direct image links in content."""
    for att in message.attachments:
        if att.content_type and att.content_type.startswith("image/"):
            return att.url
        if att.filename.lower().endswith(IMAGE_EXTS):
            return att.url

    for emb in message.embeds:
        if emb.image and emb.image.url:
            return emb.image.url
        if emb.thumbnail and emb.thumbnail.url:
            return emb.thumbnail.url

    if message.content:
        for raw_url in URL_REGEX.findall(message.content):
            clean = raw_url.rstrip("|")
            if is_direct_image_url(clean):
                return clean

    return None


class ReverseSearchView(discord.ui.View):
    def __init__(self, image_url: str):
        super().__init__(timeout=None)
        encoded = quote_plus(image_url)
        self.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="SauceNAO",
                url=f"https://saucenao.com/search.php?url={encoded}",
            )
        )
        self.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="ASCII2D",
                url=f"https://ascii2d.net/search/url/{encoded}",
            )
        )
        self.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="Google Lens",
                url=f"https://lens.google.com/uploadbyurl?url={encoded}",
            )
        )


class SauceCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.ctx_menu = app_commands.ContextMenu(
            name="Find Sauce",
            callback=self.find_sauce_context,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )
        self.bot.tree.add_command(self.ctx_menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.ctx_menu.name, type=self.ctx_menu.type)

    async def resolve_image_from_url(self, raw_url: str) -> str | None:
        """Resolves a direct image URL from a raw image link or a webpage link (Twitter, Pixiv, etc.)."""
        url = raw_url.strip("<>|")
        if not url.startswith(("http://", "https://")):
            return None

        if is_direct_image_url(url):
            return url

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None:
            if "twitter.com" in url.lower() or "x.com" in url.lower():
                try:
                    _, _, _, _, fx_entries = await media_cog.fetch_twitter_details(url)
                    for candidates, _ in fx_entries:
                        for cand in candidates:
                            if is_direct_image_url(cand) or "pbs.twimg.com" in cand:
                                return cand
                except Exception:
                    pass

            try:
                entries, _, _ = await media_cog.resolve_gallery_dl(url)
                for candidates, _ in entries:
                    for cand in candidates:
                        if cand.startswith(("http://", "https://")):
                            return cand
            except Exception:
                pass

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        try:
            timeout = aiohttp.ClientTimeout(total=8)
            async with aiohttp.ClientSession(
                timeout=timeout, headers=headers
            ) as session:
                async with session.get(url, allow_redirects=True) as resp:
                    if resp.status != 200:
                        return None
                    ctype = resp.headers.get("Content-Type", "").lower()
                    if ctype.startswith("image/"):
                        return str(resp.url)
                    page = await resp.text(errors="ignore")
        except Exception:
            return None

        for prop in ("og:image:secure_url", "og:image", "twitter:image"):
            m = re.search(
                rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
                page,
                re.IGNORECASE,
            )
            if not m:
                m = re.search(
                    rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
                    page,
                    re.IGNORECASE,
                )
            if m:
                return html.unescape(m.group(1)).strip()

        return None

    async def resolve_image_from_message(self, message: discord.Message) -> str | None:
        """Finds an image from a message, Caim-kun's linked upload, or a URL in the message text."""
        direct = extract_image_url(message)
        if direct:
            return direct

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and message.id in getattr(
            media_cog, "sent_messages", {}
        ):
            _, bot_msg_ids = media_cog.sent_messages[message.id]
            for mid in bot_msg_ids:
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
                return await self.resolve_image_from_url(match.group(0))

        return None

    async def query_saucenao(self, image_url: str) -> list[dict]:
        api_key = os.getenv("SAUCENAO_API_KEY")
        if not api_key:
            return []

        params = {
            "output_type": 2,
            "api_key": api_key,
            "numres": 3,
            "url": image_url,
        }
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    "https://saucenao.com/search.php", params=params
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json(content_type=None)
        except Exception:
            return []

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
        return matches

    async def build_sauce_response(
        self, image_url: str, mode: str, user_name: str
    ) -> tuple[discord.Embed, discord.ui.View]:
        matches = await self.query_saucenao(image_url)
        embed = discord.Embed(title="Sauce Lookup")
        embed.set_thumbnail(url=image_url)

        if matches:
            lines = []
            for m in matches:
                title = m["title"]
                if m["url"]:
                    entry = f"**{m['similarity']:.1f}%** [{title}]({m['url']})"
                else:
                    entry = f"**{m['similarity']:.1f}%** {title}"
                if m["author"]:
                    entry += f" by {m['author']}"
                lines.append(entry)
            embed.description = "\n".join(lines)
        elif os.getenv("SAUCENAO_API_KEY"):
            embed.description = get_sauce_line(mode, "no_matches", user_name)
        else:
            embed.description = get_sauce_line(mode, "no_key", user_name)

        return embed, ReverseSearchView(image_url)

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

        embed, view = await self.build_sauce_response(target_url, mode, user_name)
        await ctx.reply(embed=embed, view=view, mention_author=False)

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

        embed, view = await self.build_sauce_response(target_url, mode, user_name)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(SauceCog(bot))