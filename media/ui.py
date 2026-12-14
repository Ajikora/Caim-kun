"""Discord UI views (SourceLinkView, ConfirmUploadView) and StatusTracker."""

import asyncio
import time
from typing import TYPE_CHECKING

import discord

from media.dialogue import CAIM_DIALOGUE, get_caim_line
from media.urls import get_source_button_label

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


class StatusTracker:
    def __init__(
        self,
        source_message: discord.Message,
        existing_msg: discord.Message | None = None,
        cog: "MediaCog | None" = None,
    ):
        self.source_message = source_message
        self.msg = existing_msg
        self.cog = cog
        self.last_edit = 0.0
        self._lock = asyncio.Lock()
        self._watchdog_task: asyncio.Task | None = None

    def start_watchdog(self, mode: str, user_name: str) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(
                self._watchdog_loop(mode, user_name)
            )

    def stop_watchdog(self) -> None:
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
                await self.update(pick(0), force=True)

            await asyncio.sleep(22)  # 30s total
            await self.update(pick(1), force=True)

            await asyncio.sleep(30)  # 60s total
            await self.update(pick(2), force=True)
        except asyncio.CancelledError:
            pass

    async def update(self, text: str, force: bool = False):
        async with self._lock:
            now = time.monotonic()
            if not force and (now - self.last_edit) < 2.5:
                return
            self.last_edit = now
            try:
                if self.msg is None:
                    self.msg = await self.source_message.reply(text, mention_author=False)
                    if self.cog is not None:
                        await self.cog.record_bot_message(
                            self.source_message.id, self.msg
                        )
                else:
                    await self.msg.edit(content=text, view=None)
            except discord.HTTPException:
                pass

    async def delete(self):
        self.stop_watchdog()
        async with self._lock:
            if self.msg is not None:
                try:
                    await self.msg.delete()
                except discord.HTTPException:
                    pass
                self.msg = None
