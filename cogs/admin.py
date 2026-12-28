import importlib
import random
import sys
import time
from pathlib import Path
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from media.dialogue import DIALOGUE_POOLS
from media.state import (
    COOKIES_FILE,
    LOG_FILE,
    get_guild_autoembed_policy,
    get_guild_caption_position,
    list_cookie_domains,
    load_guild_settings,
    load_ignored_channels,
    load_maintenance_state,
    save_ignored_channels,
    save_maintenance_state,
    set_guild_autoembed_policy,
    set_guild_caption_position,
)

DEFAULT_ACTIVITY = discord.Activity(
    type=discord.ActivityType.watching, name="for links | /help"
)

_MEDIA_SUBMODULES = (
    "media.state",
    "media.dialogue",
    "media.urls",
    "media.captions",
    "media.transcode",
    "media.extractors",
    "media.ui",
)


def reload_media_modules() -> None:
    """Reloads internal media/* modules in dependency order so hot-reloading picks up edits."""
    for mod_name in _MEDIA_SUBMODULES:
        mod = sys.modules.get(mod_name)
        if mod is not None:
            importlib.reload(mod)


def format_uptime(seconds: float) -> str:
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def build_help_embed(section: str, mode: str) -> discord.Embed:
    is_happy = mode == "happy"

    if section == "overview":
        if is_happy:
            desc = (
                "Hey! I'm **Caim**! (ﾟ▽ﾟ)/\n\n"
                "Drop a link from Twitter/X, Pixiv, Bilibili, Xiaohongshu, boorus, or doujinshi sites, "
                "and I'll grab the images, videos, captions, and translations straight into chat for you. "
                "Need the artist behind a mystery picture? Hit me with `/sauce`.\n\n"
                "Pick a page from the menu below and I'll walk you through everything."
            )
            footer = "Pick a section below to see the full breakdown!"
        else:
            desc = (
                "I'm **Caim**. (¬_¬)\n\n"
                "I pull media, captions, and translations from Twitter/X, Pixiv, Bilibili, Xiaohongshu, "
                "boorus, and similar sites so you don't have to leave Discord. I also run reverse image "
                "searches with `/sauce`.\n\n"
                "Use the menu below if you actually need me to spell out how everything works."
            )
            footer = "Pick a section below. Try to keep up."

        embed = discord.Embed(title="Caim's Help Menu", description=desc)
        embed.set_footer(text=footer)
        return embed

    if section == "media":
        if is_happy:
            embed = discord.Embed(
                title="Auto-Embedding & Link Tricks",
                description="Just paste a supported link and I'll handle the rest! Here are a few handy tricks:",
            )
            embed.add_field(
                name="Skip Embedding (`<...>` vs `!`)",
                value=(
                    "Wrap a link like `<https://example.com>` and I'll ignore it (and Discord hides its preview too).\n"
                    "Put `!` right before a link like `!https://example.com` and I'll skip it while leaving Discord's native or fixer embed intact!"
                ),
                inline=False,
            )
            embed.add_field(
                name="Per-User Platform Toggles (`/autoembed` or `!autoembed`)",
                value=(
                    "Everything's **ON** by default, and `/autoembed` lets you turn individual sites "
                    "(Twitter/X, Instagram, TikTok, etc.) on or off for just your own links!"
                ),
                inline=False,
            )
            embed.add_field(
                name="On-Demand Embedding (`@Caim-kun`, Reply, `/embed`, `Embed Media`)",
                value=(
                    "Even if a site is toggled off, you can still ask me to grab a link anytime by pinging `@Caim-kun` with it, "
                    "replying to me with a link, using `/embed` (`!embed`), or right-clicking **Apps → Embed Media**! (ﾉ´ヮ´)ﾉ"
                ),
                inline=False,
            )
            embed.add_field(
                name="Spoiler Uploads",
                value="Wrap a link like `||https://example.com||` and I'll spoiler both the media and caption for you.",
                inline=False,
            )
            embed.add_field(
                name="Deleting Uploads",
                value=(
                    "Delete your original message and I'll clean up my upload automatically, "
                    "or click `🗑️` on my post to wipe just the embed while keeping your text."
                ),
                inline=False,
            )
            embed.add_field(
                name="Big Galleries & Translations",
                value=(
                    "If a link has over 10 files, I'll ask before flooding chat. "
                    "Foreign captions get translated right underneath the original text! (・ω・)ノ"
                ),
                inline=False,
            )
        else:
            embed = discord.Embed(
                title="Auto-Embedding & Link Tricks",
                description="Paste a link and I'll take care of it. Keep these rules in mind so we stay efficient:",
            )
            embed.add_field(
                name="Skip Embedding (`<...>` vs `!`)",
                value=(
                    "Use `<https://example.com>` if you want me to skip it and suppress Discord's preview.\n"
                    "Use `!https://example.com` if you want me to skip it while keeping Discord's native or fixer embed intact."
                ),
                inline=False,
            )
            embed.add_field(
                name="Per-User Platform Toggles (`/autoembed` or `!autoembed`)",
                value=(
                    "Auto-embedding is **ON** by default. Run `/autoembed` to disable or re-enable specific platforms "
                    "(Twitter/X, Instagram, TikTok, etc.) for your own messages without bothering anyone else."
                ),
                inline=False,
            )
            embed.add_field(
                name="On-Demand Embedding (`@Caim-kun`, Reply, `/embed`, `Embed Media`)",
                value=(
                    "Even with a platform toggled off, you can force an embed by pinging `@Caim-kun`, "
                    "replying to me with a link, running `/embed` (`!embed`), or picking **Apps → Embed Media**. (¬_¬)"
                ),
                inline=False,
            )
            embed.add_field(
                name="Spoiler Uploads",
                value="Wrap a link like `||https://example.com||` and I'll spoiler the upload and caption. Don't blame me if you forget.",
                inline=False,
            )
            embed.add_field(
                name="Deleting Uploads",
                value="Delete your message to wipe my upload, or hit `🗑️` on my reply to remove just the embed. Simple.",
                inline=False,
            )
            embed.add_field(
                name="Big Galleries & Translations",
                value=(
                    "Anything over 10 files triggers a confirmation prompt so chat stays clean. "
                    "Non-English captions are translated automatically. ( ￣っ￣)"
                ),
                inline=False,
            )
        return embed

    if section == "sauce":
        if is_happy:
            embed = discord.Embed(
                title="Sauce & Song Lookup Commands",
                description="Trying to track down an artist or a catchy song? Leave it to me! Works in both servers and DMs.",
            )
            embed.add_field(
                name="`/sauce` or `!sauce`",
                value=(
                    "Upload a picture, paste a link, or reply to an image with `!sauce`. "
                    "I'll check SauceNAO and drop buttons for ASCII2D and Google Lens too!"
                ),
                inline=False,
            )
            embed.add_field(
                name="Right-Click: `Apps -> Find Sauce`",
                value="Right-click (or long-press on mobile) any message with an image and pick **Find Sauce** for a private lookup only you can see. (ﾉ´ヮ´)ﾉ",
                inline=False,
            )
            embed.add_field(
                name="`/song`, `!song`, or `Apps -> Find Song`",
                value="Pass a video/audio file or link (or right-click a video message) and I'll listen to it with Shazam to tell you what song is playing! ٩(ˊᗜˋ)و",
                inline=False,
            )
        else:
            embed = discord.Embed(
                title="Sauce & Song Lookup Commands",
                description="Lost the source to an image or song? Fine, I'll look it up. Works in servers and DMs.",
            )
            embed.add_field(
                name="`/sauce` or `!sauce`",
                value=(
                    "Attach an image, pass a URL, or reply to a message with `!sauce`. "
                    "I'll run SauceNAO and leave ASCII2D and Google Lens buttons for you."
                ),
                inline=False,
            )
            embed.add_field(
                name="Right-Click: `Apps -> Find Sauce`",
                value="Right-click (or long-press on mobile) any message with an image and hit **Find Sauce** for a private result. No need to clutter chat.",
                inline=False,
            )
            embed.add_field(
                name="`/song`, `!song`, or `Apps -> Find Song`",
                value="Give me a video/audio clip or link (or right-click a video) and I'll Shazam the track for you. (¬_¬)",
                inline=False,
            )
        return embed

    if section == "admin":
        if is_happy:
            embed = discord.Embed(
                title="Server Admin Commands",
                description="Running the server? Here are the tools you can use to keep me in line!",
            )
            embed.add_field(
                name="`/ignore` or `!ignore`",
                value="Needs **Manage Channels**. Turns my auto-embedding on or off in this channel so I stay out of the way (`/embed`, `Embed Media`, `/sauce`, and `/song` still work!).",
                inline=False,
            )
            embed.add_field(
                name="Caption Placement (`/captions` or `!captions`)",
                value="Needs **Manage Server**. Toggles whether I post captions **above** or **below** directly uploaded media in this server.",
                inline=False,
            )
            embed.add_field(
                name="Server Auto-Embed Override (`/serverembed` or `!serverembed`)",
                value="Needs **Manage Server**. Pick `respect` (default: follow each user's `/autoembed`), `force_on` (always auto-embed), or `force_off` (on-demand only for everyone).",
                inline=False,
            )
            embed.add_field(
                name="`/status` or `!status`",
                value="Checks my ping, uptime, maintenance state, and loaded modules.",
                inline=False,
            )
            embed.add_field(
                name="Mod Cleanup (`🗑️`)",
                value="Anyone with **Manage Messages** can click `🗑️` on any of my embeds to clear them out right away.",
                inline=False,
            )
        else:
            embed = discord.Embed(
                title="Server Admin Commands",
                description="Mod tools for keeping your server tidy. Try not to break anything.",
            )
            embed.add_field(
                name="`/ignore` or `!ignore`",
                value="Requires **Manage Channels**. Toggles auto-embedding on or off in the current channel.",
                inline=False,
            )
            embed.add_field(
                name="Caption Placement (`/captions` or `!captions`)",
                value="Requires **Manage Server**. Switches whether I post captions **above** or **below** directly uploaded media in this server.",
                inline=False,
            )
            embed.add_field(
                name="Server Auto-Embed Override (`/serverembed` or `!serverembed`)",
                value="Requires **Manage Server**. Set to `respect` (default: honor `/autoembed`), `force_on` (override user OFF toggles), or `force_off` (on-demand only server-wide).",
                inline=False,
            )
            embed.add_field(
                name="`/status` or `!status`",
                value="Shows my latency, uptime, maintenance status, and active cogs.",
                inline=False,
            )
            embed.add_field(
                name="Mod Cleanup (`🗑️`)",
                value="Anyone with **Manage Messages** can hit `🗑️` on my embeds to delete them immediately.",
                inline=False,
            )
        return embed

    if is_happy:
        embed = discord.Embed(
            title="Owner-Only Commands",
            description="Hey boss! These are locked strictly to my owner across all servers and DMs.",
        )
        embed.add_field(
            name="`/reload [cog]` or `!reload`",
            value="Hot-reloads one cog (`media`, `sauce`, `admin`) or all of them without taking me offline.",
            inline=False,
        )
        embed.add_field(
            name="`/sync` or `!sync`",
            value="Pushes updated slash commands and context menus to Discord.",
            inline=False,
        )
        embed.add_field(
            name="`/maintenance [action] [reason]`",
            value="Pick `on` or `off` (or run it blank while active to turn it off). Sets my status to DND and pauses auto-embedding with your notice.",
            inline=False,
        )
        embed.add_field(
            name="`/testmsg` or `!testmsg`",
            value="Opens a dropdown menu to preview all my dialogue lines and kaomoji without spamming links.",
            inline=False,
        )
        embed.add_field(
            name="`/logs [lines]` or `!logs`",
            value="Pulls the latest lines from `logs/caim.log` so you can debug me remotely.",
            inline=False,
        )
    else:
        embed = discord.Embed(
            title="Owner-Only Commands",
            description="Owner-only controls. Everyone else can move along.",
        )
        embed.add_field(
            name="`/reload [cog]` or `!reload`",
            value="Hot-reloads a single cog (`media`, `sauce`, `admin`) or everything at once.",
            inline=False,
        )
        embed.add_field(
            name="`/sync` or `!sync`",
            value="Syncs slash commands and context menus with Discord.",
            inline=False,
        )
        embed.add_field(
            name="`/maintenance [action] [reason]`",
            value="Choose `on` or `off`, or run it blank while active to turn it off. Flips my status to DND and pauses auto-embedding.",
            inline=False,
        )
        embed.add_field(
            name="`/testmsg` or `!testmsg`",
            value="Opens a dropdown menu to inspect my dialogue pools and kaomoji without flooding chat.",
            inline=False,
        )
        embed.add_field(
            name="`/logs [lines]` or `!logs`",
            value="Reads the tail of `logs/caim.log` for remote troubleshooting.",
            inline=False,
        )
    return embed


class HelpSelect(discord.ui.Select):
    def __init__(self, author_id: int, mode: str, current_section: str = "overview"):
        self.author_id = author_id
        self.mode = mode
        options = [
            discord.SelectOption(
                label="Overview",
                value="overview",
                description="Back to Caim's intro",
                default=(current_section == "overview"),
            ),
            discord.SelectOption(
                label="Auto-Embedding & Links",
                value="media",
                description="Skip links, toggles, on-demand, spoilers, translations",
                default=(current_section == "media"),
            ),
            discord.SelectOption(
                label="Sauce Lookup",
                value="sauce",
                description="/sauce, !sauce, and right-click Find Sauce",
                default=(current_section == "sauce"),
            ),
            discord.SelectOption(
                label="Server Admin Commands",
                value="admin",
                description="/ignore, /captions, /status, and mod cleanup tools",
                default=(current_section == "admin"),
            ),
            discord.SelectOption(
                label="Owner Commands",
                value="owner",
                description="Reload, sync, maintenance, testmsg, and logs",
                default=(current_section == "owner"),
            ),
        ]
        super().__init__(
            placeholder="Explain more... Pick a section",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/help` yourself to browse the menu!", ephemeral=True
            )
            return
        selected = self.values[0]
        for opt in self.options:
            opt.default = opt.value == selected
        embed = build_help_embed(selected, self.mode)
        await interaction.response.edit_message(embed=embed, view=self.view)


class HelpView(discord.ui.View):
    def __init__(self, author_id: int, mode: str):
        super().__init__(timeout=180.0)
        self.message: discord.Message | None = None
        self.add_item(HelpSelect(author_id, mode))

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


def build_testmsg_embed(
    pools: dict[str, dict],
    source: str,
    mode: str,
    event: str,
    user_name: str,
) -> discord.Embed:
    sample_vars = {
        "user": user_name,
        "count": 15,
        "limit": 20,
        "deadline": f"<t:{int(time.time()) + 30}:R>",
    }
    raw_lines = pools.get(source, {}).get(mode, {}).get(event, [])
    embed = discord.Embed(title=f"Dialogue Preview: {source} / {mode} / {event}")

    if not raw_lines:
        embed.description = "No lines found for this event."
    else:
        for idx, raw_line in enumerate(raw_lines, start=1):
            try:
                rendered = raw_line.format(**sample_vars)
            except KeyError as missing:
                rendered = f"{raw_line}  [Missing placeholder: {missing}]"
            if event == "fail":
                rendered = f"{rendered}\n(`ValueError: sample error`)"
            embed.add_field(name=f"Line {idx}", value=rendered[:1024], inline=False)

    embed.set_footer(
        text="Use the dropdowns below to switch cog, mode, or event without flooding chat."
    )
    return embed


class TestMsgView(discord.ui.View):
    def __init__(self, author_id: int, user_name: str, pools: dict[str, dict]):
        super().__init__(timeout=180.0)
        self.message: discord.Message | None = None
        self.author_id = author_id
        self.user_name = user_name
        self.pools = pools

        # Flatten available (source, mode) pairs for the first dropdown
        self.pool_pairs: list[tuple[str, str]] = []
        for s_name, modes_dict in pools.items():
            for m_name in modes_dict:
                self.pool_pairs.append((s_name, m_name))

        self.selected_source, self.selected_mode = self.pool_pairs[0]
        first_events = list(pools[self.selected_source][self.selected_mode].keys())
        self.selected_event = first_events[0]

        self.pool_select = discord.ui.Select(
            placeholder="Pick a cog & personality mode",
            min_values=1,
            max_values=1,
            options=self._build_pool_options(),
            row=0,
        )
        self.pool_select.callback = self._on_pool_change

        self.event_select = discord.ui.Select(
            placeholder="Pick an event to preview",
            min_values=1,
            max_values=1,
            options=self._build_event_options(),
            row=1,
        )
        self.event_select.callback = self._on_event_change

        self.add_item(self.pool_select)
        self.add_item(self.event_select)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    def _build_pool_options(self) -> list[discord.SelectOption]:
        options = []
        for s_name, m_name in self.pool_pairs:
            ev_count = len(self.pools[s_name][m_name])
            options.append(
                discord.SelectOption(
                    label=f"{s_name} / {m_name}",
                    value=f"{s_name}:{m_name}",
                    description=f"{ev_count} event(s)",
                    default=(
                        s_name == self.selected_source and m_name == self.selected_mode
                    ),
                )
            )
        return options

    def _build_event_options(self) -> list[discord.SelectOption]:
        events = self.pools[self.selected_source][self.selected_mode]
        options = []
        for e_name, lines in list(events.items())[:25]:
            preview = lines[0].replace("\n", " ")[:60] if lines else ""
            options.append(
                discord.SelectOption(
                    label=e_name,
                    value=e_name,
                    description=f"{len(lines)} line(s) | {preview}"[:100],
                    default=(e_name == self.selected_event),
                )
            )
        return options

    def current_embed(self) -> discord.Embed:
        return build_testmsg_embed(
            self.pools,
            self.selected_source,
            self.selected_mode,
            self.selected_event,
            self.user_name,
        )

    async def _on_pool_change(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the owner who opened this menu can use it.", ephemeral=True
            )
            return

        s_name, m_name = self.pool_select.values[0].split(":", 1)
        self.selected_source = s_name
        self.selected_mode = m_name
        available_events = list(self.pools[s_name][m_name].keys())
        if self.selected_event not in available_events:
            self.selected_event = available_events[0]

        self.pool_select.options = self._build_pool_options()
        self.event_select.options = self._build_event_options()
        await interaction.response.edit_message(
            embed=self.current_embed(), view=self
        )

    async def _on_event_change(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the owner who opened this menu can use it.", ephemeral=True
            )
            return

        self.selected_event = self.event_select.values[0]
        self.event_select.options = self._build_event_options()
        await interaction.response.edit_message(
            embed=self.current_embed(), view=self
        )


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.start_time = time.monotonic()

    async def apply_presence(self):
        state = load_maintenance_state()
        if state["enabled"]:
            reason = state["reason"] or "Currently down for maintenance!"
            await self.bot.change_presence(
                status=discord.Status.dnd,
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name=f"Maintenance: {reason[:95]}",
                ),
            )
        else:
            await self.bot.change_presence(
                status=discord.Status.online,
                activity=DEFAULT_ACTIVITY,
            )

    @commands.Cog.listener()
    async def on_ready(self):
        await self.apply_presence()

    @commands.hybrid_command(
        name="help",
        description="Meet Caim and explore his commands by category",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def help_command(self, ctx: commands.Context):
        """Two-phase help menu: in-character intro + dropdown to explore sections."""
        mode = random.choice(("happy", "blunt"))
        embed = build_help_embed("overview", mode)
        view = HelpView(ctx.author.id, mode)
        view.message = await ctx.reply(embed=embed, view=view, mention_author=False)

    @commands.hybrid_command(
        name="ignore",
        description="Toggle auto-embedding on or off in this channel (Manage Channels)",
    )
    @app_commands.default_permissions(manage_channels=True)
    @commands.guild_only()
    async def toggle_ignore(self, ctx: commands.Context):
        """Toggles whether Caim auto-embeds links in the current channel."""
        is_owner = await self.bot.is_owner(ctx.author)
        if not is_owner and not ctx.author.guild_permissions.manage_channels:
            await ctx.reply(
                "You need the **Manage Channels** permission to use this.",
                mention_author=False,
                ephemeral=True,
            )
            return

        ignored = load_ignored_channels()
        cid = ctx.channel.id
        if cid in ignored:
            ignored.remove(cid)
            save_ignored_channels(ignored)
            msg = f"Auto-embedding is now **enabled** in <#{cid}> again."
        else:
            ignored.add(cid)
            save_ignored_channels(ignored)
            msg = f"Auto-embedding is now **disabled** in <#{cid}>. (`/sauce` still works!)"

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and hasattr(media_cog, "ignored_channels"):
            media_cog.ignored_channels = ignored

        await ctx.reply(msg, mention_author=False, ephemeral=True)

    @commands.hybrid_command(
        name="captions",
        description="Set whether Caim posts captions above or below uploaded media (Manage Server)",
    )
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    @app_commands.describe(
        position="Place captions above or below uploaded media (leave blank to toggle)"
    )
    async def toggle_captions(
        self,
        ctx: commands.Context,
        position: Optional[Literal["above", "below"]] = None,
    ):
        """Toggles or sets whether Caim posts captions above or below uploaded media in this server."""
        is_owner = await self.bot.is_owner(ctx.author)
        if not is_owner and not ctx.author.guild_permissions.manage_guild:
            await ctx.reply(
                "You need the **Manage Server** permission to use this.",
                mention_author=False,
                ephemeral=True,
            )
            return

        settings = load_guild_settings()
        current = get_guild_caption_position(settings, ctx.guild.id)
        new_pos = (
            position
            if position is not None
            else ("above" if current == "below" else "below")
        )
        set_guild_caption_position(settings, ctx.guild.id, new_pos)

        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and hasattr(media_cog, "guild_settings"):
            media_cog.guild_settings = settings

        mode = random.choice(("happy", "blunt"))
        if new_pos == "above":
            msg = (
                "Got it! Captions in this server will now be posted **above** uploaded media! (・ω・)ノ"
                if mode == "happy"
                else "Fine, captions go **above** uploaded media in this server now. Happy? (¬_¬)"
            )
        else:
            msg = (
                "Got it! Captions in this server will now be posted **below** uploaded media! (・ω・)ノ"
                if mode == "happy"
                else "All right, captions stay **below** uploaded media in this server now. (￣^￣)"
            )

        await ctx.reply(msg, mention_author=False, ephemeral=True)

    @commands.hybrid_command(
        name="serverembed",
        description="Override personal /autoembed settings for this server (Manage Server)",
    )
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    @app_commands.describe(
        policy="respect (default), force_on (ignore user OFF), or force_off (on-demand only)"
    )
    async def server_autoembed_policy(
        self,
        ctx: commands.Context,
        policy: Optional[Literal["respect", "force_on", "force_off"]] = None,
    ):
        """Sets or views the server-wide override policy for personal /autoembed preferences."""
        is_owner = await self.bot.is_owner(ctx.author)
        if not is_owner and not ctx.author.guild_permissions.manage_guild:
            await ctx.reply(
                "You need the **Manage Server** permission to use this.",
                mention_author=False,
                ephemeral=True,
            )
            return

        mode = random.choice(("happy", "blunt"))
        settings = load_guild_settings()
        if policy is None:
            current = get_guild_autoembed_policy(settings, ctx.guild.id)
            if mode == "happy":
                msg = (
                    f"This server's auto-embed policy is currently **`{current}`**! (・ω・)ノ\n"
                    "Pick `respect` (default: follow each user's `/autoembed`), "
                    "`force_on` (auto-embed even if a user turned it off), or "
                    "`force_off` (on-demand only for everyone)."
                )
            else:
                msg = (
                    f"Current server policy: **`{current}`**. (¬_¬)\n"
                    "Options: `respect` (honor `/autoembed`), `force_on` (override user OFF toggles), "
                    "or `force_off` (disable auto-embedding for everyone—on-demand still works)."
                )
            await ctx.reply(msg, mention_author=False, ephemeral=True)
            return

        set_guild_autoembed_policy(settings, ctx.guild.id, policy)
        media_cog = self.bot.get_cog("MediaCog")
        if media_cog is not None and hasattr(media_cog, "guild_settings"):
            media_cog.guild_settings = settings

        if policy == "respect":
            msg = (
                "Got it! This server is back to **`respect`**—I'll follow everyone's personal `/autoembed` settings! (・ω・)ノ"
                if mode == "happy"
                else "Back to **`respect`**. Everyone gets their own `/autoembed` rules again. (￣^￣)"
            )
        elif policy == "force_on":
            msg = (
                "Got it! Set to **`force_on`**—I'll auto-embed links here even if someone turned `/autoembed` off! (`!https://...` and `<https://...>` still skip individual links.) (・ω・)ノ"
                if mode == "happy"
                else "Fine, **`force_on`**. I'll override personal `/autoembed` OFF toggles in this server. (`!https://...` and `<https://...>` still skip links.) (¬_¬)"
            )
        else:
            msg = (
                "Got it! Set to **`force_off`**—auto-embedding is paused for everyone here, though `@Caim-kun`, replies, `/embed`, and **Apps → Embed Media** still work! (・ω・)ノ"
                if mode == "happy"
                else "Set to **`force_off`**. No more auto-embedding in this server—people can ping `@Caim-kun`, reply to me, or use `/embed` / **Apps → Embed Media**. ( ￣っ￣)"
            )

        await ctx.reply(msg, mention_author=False, ephemeral=True)

    @commands.hybrid_command(
        name="maintenance",
        description="Turn maintenance mode on or off (leave blank while active to turn off)",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        action="Choose on or off (leave blank to toggle off when already active)",
        reason="Optional notice to display while maintenance mode is on",
    )
    @commands.is_owner()
    async def toggle_maintenance(
        self,
        ctx: commands.Context,
        action: Optional[Literal["on", "off"]] = None,
        *,
        reason: Optional[str] = None,
    ):
        """Turns Maintenance Mode on or off and updates Caim's Discord status."""
        current = load_maintenance_state()

        if action == "off" or (action is None and reason is None and current["enabled"]):
            save_maintenance_state(False, "")
            await self.apply_presence()
            await ctx.reply(
                "Maintenance Mode **disabled**. Caim is back online.",
                mention_author=False,
                ephemeral=True,
            )
            return

        new_reason = (reason or "Caim is currently down for maintenance!").strip()
        save_maintenance_state(True, new_reason)
        await self.apply_presence()
        await ctx.reply(
            f"Maintenance Mode **enabled**.\nNotice: `{new_reason}`",
            mention_author=False,
            ephemeral=True,
        )

    @commands.hybrid_command(
        name="reload",
        description="Reload one cog or all cogs (owner only)",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(cog_name="Pick a cog to reload, or leave blank to reload all")
    @commands.is_owner()
    async def reload_cogs(
        self,
        ctx: commands.Context,
        cog_name: Optional[Literal["media", "sauce", "song", "admin"]] = None,
    ):
        """Reloads one cog (/reload media) or all cogs (/reload)."""
        cogs_dir = Path("cogs")

        if cog_name:
            target = cog_name if cog_name.startswith("cogs.") else f"cogs.{cog_name}"
            try:
                if target == "cogs.media":
                    reload_media_modules()
                if target in self.bot.extensions:
                    await self.bot.reload_extension(target)
                    await ctx.reply(
                        f"Reloaded `{target}`.",
                        mention_author=False,
                        ephemeral=True,
                    )
                else:
                    await self.bot.load_extension(target)
                    await ctx.reply(
                        f"Loaded `{target}`.",
                        mention_author=False,
                        ephemeral=True,
                    )
            except Exception as e:
                await ctx.reply(
                    f"Failed to reload `{target}`:\n```py\n{type(e).__name__}: {e}\n```",
                    mention_author=False,
                    ephemeral=True,
                )
            return

        try:
            reload_media_modules()
        except Exception as e:
            await ctx.reply(
                f"Failed to reload `media/*` modules:\n```py\n{type(e).__name__}: {e}\n```",
                mention_author=False,
                ephemeral=True,
            )
            return

        reloaded = []
        failed = []
        for path in sorted(cogs_dir.glob("*.py")):
            if path.name.startswith("_"):
                continue
            ext = f"cogs.{path.stem}"
            try:
                if ext in self.bot.extensions:
                    await self.bot.reload_extension(ext)
                else:
                    await self.bot.load_extension(ext)
                reloaded.append(ext)
            except Exception as e:
                failed.append(f"{ext}: {type(e).__name__}: {e}")

        lines = []
        if reloaded:
            lines.append("Reloaded: " + ", ".join(f"`{r}`" for r in reloaded))
        if failed:
            lines.append("Failed:\n```py\n" + "\n".join(failed) + "\n```")

        await ctx.reply(
            "\n".join(lines) or "No cogs found.",
            mention_author=False,
            ephemeral=True,
        )

    @commands.hybrid_command(
        name="sync",
        description="Sync Caim's slash and context menu commands (owner only)",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @commands.is_owner()
    async def sync_tree(self, ctx: commands.Context):
        """Syncs Discord app commands (slash commands and context menus)."""
        await ctx.defer(ephemeral=True)
        synced = await self.bot.tree.sync()
        await ctx.reply(
            f"Synced {len(synced)} app command(s).",
            mention_author=False,
            ephemeral=True,
        )

    @commands.hybrid_command(
        name="status",
        description="Check Caim's latency, uptime, maintenance state, and loaded cogs",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def show_status(self, ctx: commands.Context):
        """Displays latency, uptime, maintenance mode, and config status."""
        ping_ms = round(self.bot.latency * 1000)
        start = getattr(self.bot, "start_time", self.start_time)
        uptime = format_uptime(time.monotonic() - start)
        cogs = ", ".join(f"`{ext}`" for ext in sorted(self.bot.extensions)) or "None"
        maint = load_maintenance_state()
        state_str = (
            f"Maintenance ({maint['reason']})" if maint["enabled"] else "Operational"
        )

        embed = discord.Embed(title="Caim Status")
        embed.add_field(name="State", value=state_str, inline=False)
        embed.add_field(name="Latency", value=f"{ping_ms} ms", inline=True)
        embed.add_field(name="Uptime", value=uptime, inline=True)
        embed.add_field(name="Loaded Cogs", value=cogs, inline=False)

        if await self.bot.is_owner(ctx.author):
            cookie_domains = list_cookie_domains(COOKIES_FILE)
            cookie_state = (
                ", ".join(f"`{d}`" for d in sorted(cookie_domains))
                if cookie_domains
                else "None loaded"
            )
            embed.add_field(name="Cookie Domains", value=cookie_state, inline=False)

        await ctx.reply(embed=embed, mention_author=False, ephemeral=True)

    @commands.hybrid_command(
        name="logs",
        description="View the latest lines from Caim's log file (owner only)",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(lines="Number of recent log lines to view (default 20)")
    @commands.is_owner()
    async def view_logs(self, ctx: commands.Context, lines: int = 20):
        """Displays the tail of logs/caim.log for remote troubleshooting."""
        lines = max(1, min(lines, 60))
        if not LOG_FILE.exists():
            await ctx.reply(
                "No log file exists yet (`logs/caim.log`).",
                mention_author=False,
                ephemeral=True,
            )
            return

        all_lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = "\n".join(all_lines[-lines:])
        if len(tail) > 1900:
            tail = tail[-1900:]
        content = f"```log\n{tail or '(empty)'}\n```"

        if ctx.interaction:
            # ctx.reply would post to the channel if the interaction counts as expired.
            await ctx.interaction.response.send_message(content, ephemeral=True)
            return

        # Replies to !logs are public in a server, so the log only ever goes out by DM.
        try:
            await ctx.author.send(content)
        except discord.HTTPException:
            await ctx.reply(
                "I couldn't DM you the log. Use `/logs` to see it privately.",
                mention_author=False,
            )
            return
        if ctx.guild:
            await ctx.reply("I sent you the log in a DM.", mention_author=False)

    @commands.hybrid_command(
        name="testmsg",
        description="Open an interactive menu to preview Caim's dialogue lines and kaomoji (owner only)",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @commands.is_owner()
    async def test_messages(self, ctx: commands.Context):
        """Opens a dropdown browser for Caim's dialogue pools without flooding chat."""
        if not DIALOGUE_POOLS:
            await ctx.reply(
                "No dialogue pools are currently loaded.",
                mention_author=False,
                ephemeral=True,
            )
            return

        view = TestMsgView(ctx.author.id, ctx.author.display_name, DIALOGUE_POOLS)
        view.message = await ctx.reply(
            embed=view.current_embed(),
            view=view,
            mention_author=False,
            ephemeral=True,
        )

    @help_command.error
    @reload_cogs.error
    @sync_tree.error
    @show_status.error
    @test_messages.error
    @view_logs.error
    @toggle_maintenance.error
    @toggle_ignore.error
    @toggle_captions.error
    @server_autoembed_policy.error
    async def admin_error(self, ctx: commands.Context, error: commands.CommandError):
        if isinstance(error, commands.NotOwner):
            if ctx.interaction:
                await ctx.reply(
                    "Only my owner can run this command.",
                    mention_author=False,
                    ephemeral=True,
                )
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.reply(
                "This command can only be used inside a server.",
                mention_author=False,
                ephemeral=True,
            )
            return
        await ctx.reply(
            f"Error: `{error}`",
            mention_author=False,
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    bot.remove_command("help")
    await bot.add_cog(AdminCog(bot))
