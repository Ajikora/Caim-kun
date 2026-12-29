"""Discord UI views (SourceLinkView, ConfirmUploadView) and StatusTracker."""

import asyncio
import random
import time
from typing import TYPE_CHECKING

import discord

from media.dialogue import CAIM_DIALOGUE, get_caim_line
from media.state import (
    USER_PREFS_FILE,
    is_user_platform_enabled,
    save_user_prefs,
    set_user_platform_enabled,
)
from media.urls import SUPPORTED_PLATFORMS, get_source_button_label

if TYPE_CHECKING:
    from cogs.media import MediaCog

DELETE_BTN_PREFIX = "caim_del:"
MAX_DISCORD_BUTTON_URL_LEN = 512


def _to_b36(num: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0:
        return "0"
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 36)
        chars.append(alphabet[rem])
    return "".join(reversed(chars))


def _build_delete_custom_id(
    author_id: int,
    source_msg_id: int,
    extra_msg_ids: list[int] | None = None,
) -> str:
    """Encodes poster, source message, and uploaded batch IDs into a persistent <=100-char custom_id."""
    base = f"{DELETE_BTN_PREFIX}{_to_b36(author_id)}:{_to_b36(source_msg_id)}"
    if not extra_msg_ids:
        return base
    encoded_extras: list[str] = []
    current_len = len(base) + 1
    for mid in extra_msg_ids:
        token = _to_b36(mid)
        needed = len(token) + (1 if encoded_extras else 0)
        if current_len + needed > 100:
            break
        encoded_extras.append(token)
        current_len += needed
    return f"{base}:{','.join(encoded_extras)}" if encoded_extras else base


class SourceLinkView(discord.ui.View):
    """Displays 'Sauce' / 'Original Link', optional extra buttons, and a persistent delete button."""

    def __init__(
        self,
        url: str,
        extra_buttons: list[tuple[str, str]] | None = None,
        author_id: int | None = None,
        source_msg_id: int | None = None,
        cog: "MediaCog | None" = None,
        extra_msg_ids: list[int] | None = None,
    ):
        super().__init__(timeout=None)
        self.author_id = author_id
        self.source_msg_id = source_msg_id
        self.cog = cog

        if len(url) <= MAX_DISCORD_BUTTON_URL_LEN:
            self.add_item(
                discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=get_source_button_label(url),
                    url=url,
                )
            )
        if extra_buttons:
            for label, extra_url in extra_buttons:
                if len(extra_url) <= MAX_DISCORD_BUTTON_URL_LEN:
                    self.add_item(
                        discord.ui.Button(
                            style=discord.ButtonStyle.link,
                            label=label,
                            url=extra_url,
                        )
                    )

        if author_id is not None and source_msg_id is not None:
            self.add_item(
                discord.ui.Button(
                    style=discord.ButtonStyle.secondary,
                    emoji="🗑️",
                    custom_id=_build_delete_custom_id(
                        author_id, source_msg_id, extra_msg_ids
                    ),
                )
            )


class ConfirmUploadView(discord.ui.View):
    def __init__(self, author_id: int, count: int, mode: str, user_name: str):
        super().__init__(timeout=30.0)
        self.author_id = author_id
        self.confirmed: bool | None = None
        self.count = count
        self.mode = mode
        self.user_name = user_name

    async def _can_cancel(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        if interaction.guild and (
            interaction.permissions.manage_messages
            or interaction.permissions.manage_guild
        ):
            return True
        if hasattr(interaction.client, "is_owner"):
            return await interaction.client.is_owner(interaction.user)
        return False

    @discord.ui.button(label="Yes, upload all", style=discord.ButtonStyle.green)
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                get_caim_line(self.mode, "wrong_user", user=self.user_name),
                ephemeral=True,
            )
            return

        self.confirmed = True
        self.stop()
        msg = get_caim_line(
            self.mode, "confirm", count=self.count, user=self.user_name
        )
        await interaction.response.edit_message(content=f"⏳ {msg}", view=None)

    @discord.ui.button(label="No, cancel", style=discord.ButtonStyle.red)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not await self._can_cancel(interaction):
            await interaction.response.send_message(
                get_caim_line(self.mode, "wrong_user", user=self.user_name),
                ephemeral=True,
            )
            return

        self.confirmed = False
        self.stop()
        cancel_text = get_caim_line(self.mode, "cancel", user=self.user_name)
        if interaction.user.id != self.author_id:
            cancel_text += f" *(Cancelled by {interaction.user.display_name})*"
        await interaction.response.edit_message(content=cancel_text, view=None)


def build_embed_prefs_embed(
    user: discord.abc.User | None,
    prefs: dict[int, set[str]],
    user_id: int,
    mode: str = "happy",
    server_policy: str = "respect",
) -> discord.Embed:
    """Builds the summary embed showing a user's per-platform auto-embed toggles."""
    display = user.display_name if user is not None else "You"
    is_happy = mode == "happy"
    lines = []
    for key, label in SUPPORTED_PLATFORMS:
        enabled = is_user_platform_enabled(prefs, user_id, key)
        badge = "✅ ON" if enabled else "⏸️ OFF"
        lines.append(f"{badge} — **{label}**")

    if is_happy:
        description = (
            "Pick which sites you want me to grab automatically! (ﾟ▽ﾟ)/\n"
            "Everything's **ON** by default and only affects links **you** post. "
            "Even when a site is **OFF**, you can still ping `@Caim-kun`, reply to me, "
            "use `/embed`, or right-click **Apps → Embed Media** anytime! "
            "(Put `!` right before a link like `!https://...` to skip just that one.)"
        )
        footer = "Use the dropdown or buttons below to tweak your setup! (・ω・)ノ"
    else:
        description = (
            "Fine, customize how I handle your links. (¬_¬)\n"
            "Everything starts **ON** and only touches links **you** post. "
            "Turning a site **OFF** doesn't stop you from pinging `@Caim-kun`, replying to me, "
            "running `/embed`, or using **Apps → Embed Media**. "
            "(Put `!` right before a link like `!https://...` to skip just that one.)"
        )
        footer = "Pick a platform below or flip them all at once. Try to keep it tidy."

    embed = discord.Embed(
        title=f"Auto-Embed Settings — {display}",
        description=description,
        color=discord.Color.blurple(),
    )
    if server_policy == "force_on":
        embed.add_field(
            name="⚠️ Server Override Active (`force_on`)",
            value=(
                "An admin set this server to **always auto-embed**, so your personal OFF toggles "
                "are overridden here (`!https://...` and `<https://...>` still skip individual links). "
                "Your choices still apply in DMs and other servers!"
            ),
            inline=False,
        )
    elif server_policy == "force_off":
        embed.add_field(
            name="⚠️ Server Override Active (`force_off`)",
            value=(
                "An admin turned **auto-embedding off for everyone** in this server "
                "(ping `@Caim-kun`, reply to me, or use `/embed` / **Apps → Embed Media** instead). "
                "Your choices still apply in DMs and other servers!"
            ),
            inline=False,
        )
    embed.add_field(name="Platforms", value="\n".join(lines), inline=False)
    embed.set_footer(text=footer)
    return embed


class EmbedPrefsView(discord.ui.View):
    """Interactive per-user platform auto-embed toggle menu."""

    def __init__(
        self,
        author_id: int,
        cog: "MediaCog",
        mode: str | None = None,
        guild_id: int | None = None,
        timeout: float = 180.0,
    ):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.cog = cog
        self.mode = mode or random.choice(("happy", "blunt"))
        self.guild_id = guild_id

        self.platform_select = discord.ui.Select(
            placeholder="Pick a platform to toggle ON/OFF",
            min_values=1,
            max_values=1,
            options=self._build_options(),
            row=0,
        )
        self.platform_select.callback = self._on_select_platform
        self.add_item(self.platform_select)

    def _get_prefs_and_path(self):
        prefs = getattr(self.cog, "user_prefs", None)
        if prefs is None:
            prefs = {}
            self.cog.user_prefs = prefs
        prefs_path = getattr(self.cog, "user_prefs_file", USER_PREFS_FILE)
        return prefs, prefs_path

    def _build_options(self) -> list[discord.SelectOption]:
        prefs, _ = self._get_prefs_and_path()
        options: list[discord.SelectOption] = []
        for key, label in SUPPORTED_PLATFORMS:
            enabled = is_user_platform_enabled(prefs, self.author_id, key)
            options.append(
                discord.SelectOption(
                    label=label,
                    value=key,
                    emoji="✅" if enabled else "⏸️",
                    description="✅ ON — auto-embedding"
                    if enabled
                    else "⏸️ OFF — on-demand only",
                )
            )
        return options

    def _refresh_select_options(self) -> None:
        self.platform_select.options = self._build_options()

    def build_embed(self, user: discord.abc.User | None = None) -> discord.Embed:
        from media.state import get_guild_autoembed_policy

        prefs, _ = self._get_prefs_and_path()
        settings = getattr(self.cog, "guild_settings", {}) or {}
        server_policy = get_guild_autoembed_policy(settings, self.guild_id)
        return build_embed_prefs_embed(
            user, prefs, self.author_id, mode=self.mode, server_policy=server_policy
        )

    async def _ensure_author(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        msg = (
            "Hey, hands off! Those aren't your settings—run `/autoembed` yourself to change yours! (・ω・)ノ"
            if self.mode == "happy"
            else "Sigh... Those aren't your settings. Run `/autoembed` yourself if you want to mess with toggles. (¬_¬)"
        )
        await interaction.response.send_message(msg, ephemeral=True)
        return False

    async def _on_select_platform(self, interaction: discord.Interaction):
        if not await self._ensure_author(interaction):
            return
        platform = self.platform_select.values[0]
        prefs, prefs_path = self._get_prefs_and_path()
        current = is_user_platform_enabled(prefs, self.author_id, platform)
        set_user_platform_enabled(
            prefs, self.author_id, platform, not current, path=prefs_path
        )
        self._refresh_select_options()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.user), view=self
        )

    @discord.ui.button(
        label="Turn All ON (Default)",
        style=discord.ButtonStyle.green,
        row=1,
    )
    async def turn_all_on(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not await self._ensure_author(interaction):
            return
        prefs, prefs_path = self._get_prefs_and_path()
        prefs.pop(self.author_id, None)
        save_user_prefs(prefs, path=prefs_path)
        self._refresh_select_options()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.user), view=self
        )

    @discord.ui.button(
        label="Turn All OFF",
        style=discord.ButtonStyle.red,
        row=1,
    )
    async def turn_all_off(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if not await self._ensure_author(interaction):
            return
        prefs, prefs_path = self._get_prefs_and_path()
        prefs[self.author_id] = {key for key, _ in SUPPORTED_PLATFORMS}
        save_user_prefs(prefs, path=prefs_path)
        self._refresh_select_options()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.user), view=self
        )


class StatusTracker:
    def __init__(
        self,
        source_message: discord.Message,
        existing_msg: discord.Message | None = None,
        cog: "MediaCog | None" = None,
        synthetic_source: bool = False,
    ):
        self.source_message = source_message
        self.msg = existing_msg
        self.cog = cog
        self.synthetic_source = synthetic_source
        self.last_edit = 0.0
        self._lock = asyncio.Lock()
        self._watchdog_task: asyncio.Task | None = None
        self._watchdog_stopped = False

    def start_watchdog(self, mode: str, user_name: str) -> None:
        self._watchdog_stopped = False
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(
                self._watchdog_loop(mode, user_name)
            )

    def stop_watchdog(self) -> None:
        self._watchdog_stopped = True
        if self._watchdog_task is not None and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = None

    async def _watchdog_loop(self, mode: str, user_name: str) -> None:
        lines = CAIM_DIALOGUE.get(mode, {}).get("slow") or [
            "Still working on this, {user}...",
            "Taking a bit longer than usual, {user}...",
            "Still going, {user}...",
        ]

        def pick(idx: int) -> str:
            template = lines[min(idx, len(lines) - 1)]
            return f"⏳ {template.format(user=user_name)}"

        try:
            await asyncio.sleep(8)
            if self.msg is None:
                await self.update(pick(0), force=True, from_watchdog=True)

            await asyncio.sleep(22)  # 30s total
            await self.update(pick(1), force=True, from_watchdog=True)

            await asyncio.sleep(30)  # 60s total
            await self.update(pick(2), force=True, from_watchdog=True)
        except asyncio.CancelledError:
            pass

    async def update(
        self, text: str, force: bool = False, *, from_watchdog: bool = False
    ):
        async with self._lock:
            if from_watchdog and self._watchdog_stopped:
                return
            now = time.monotonic()
            if not force and (now - self.last_edit) < 2.5:
                return
            self.last_edit = now
            try:
                if self.msg is None:
                    if self.synthetic_source:
                        self.msg = await self.source_message.channel.send(text)
                    else:
                        self.msg = await self.source_message.reply(
                            text, mention_author=False
                        )
                        if self.cog is not None:
                            await self.cog.record_bot_message(
                                self.source_message.id, self.msg
                            )
                else:
                    await self.msg.edit(content=text, view=None)
            except discord.HTTPException:
                pass

    async def delete(self):
        self._watchdog_stopped = True
        async with self._lock:
            self.stop_watchdog()
            if self.msg is not None:
                try:
                    await self.msg.delete()
                except discord.HTTPException:
                    pass
                self.msg = None
