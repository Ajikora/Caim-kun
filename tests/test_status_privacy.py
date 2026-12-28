import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from cogs import admin

OWNER_ID, OTHER_ID = 1, 2
SERVER_CHANNEL, DM_CHANNEL = 100, 200
DOMAIN, COOKIE_NAME, COOKIE_VALUE = "cookie-site.example", "synthetic_name", "synthetic_value"
PUBLIC_FIELDS = ["State", "Latency", "Uptime", "Loaded Cogs"]


def user_data(user_id):
    return {"id": str(user_id), "username": "u", "discriminator": "0", "avatar": None}


class StatusPrivacyTests(unittest.IsolatedAsyncioTestCase):
    """Runs the real command; only Discord's HTTP calls are replaced."""

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cookies = Path(temp.name) / "cookies.txt"
        cookies.write_text(
            f".{DOMAIN}\tTRUE\t/\tTRUE\t0\t{COOKIE_NAME}\t{COOKIE_VALUE}\n", encoding="utf-8"
        )
        maintenance = {"enabled": False, "reason": ""}
        for patcher in (
            patch.object(admin, "COOKIES_FILE", cookies),
            patch.object(admin, "load_maintenance_state", return_value=maintenance),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.bot = commands.Bot("!", intents=discord.Intents.none(), owner_id=OWNER_ID)
        self.bot.dispatch = MagicMock()
        self.bot.ws = MagicMock(latency=0.05)
        self.state = self.bot._connection
        self.state.user = MagicMock(id=999)
        self.state.create_message = MagicMock()
        self.sent = []
        self.bot.http.send_message = AsyncMock(side_effect=self.record)
        await admin.setup(self.bot)

    async def record(self, channel_id, *, params):
        self.sent.append((channel_id, params.payload["embeds"][0]))

    async def run_prefix(self, author_id, channel_id, guild_cached=True):
        """Runs !status and returns the embed posted in that channel."""
        self.sent.clear()
        message = MagicMock(content="!status", _state=self.state)
        message.author = discord.User(state=self.state, data=user_data(author_id))
        in_server = channel_id == SERVER_CHANNEL
        message.channel = MagicMock(spec=None if in_server else discord.DMChannel, id=channel_id)
        message.guild = MagicMock() if in_server and guild_cached else None
        message.to_message_reference_dict.return_value = {"message_id": 1}
        await self.bot.process_commands(message)
        self.assertEqual([channel for channel, _ in self.sent], [channel_id])
        return self.sent[0][1]

    async def run_slash(self, author_id, age=timedelta()):
        """Runs /status in a server and returns the embed of the private response."""
        self.sent.clear()
        interaction = discord.Interaction(
            state=self.state,
            data={
                "id": str(discord.utils.time_snowflake(discord.utils.utcnow() - age)),
                "application_id": "999",
                "type": 2,
                "token": "synthetic",
                "version": 1,
                "attachment_size_limit": 10485760,
                "guild_id": "300",
                "channel": {"id": str(SERVER_CHANNEL), "type": 0, "name": "c", "position": 0},
                "member": {"user": user_data(author_id), "roles": [], "permissions": "0", "flags": 0},
                "data": {"id": "5", "name": "status", "type": 1},
            },
        )
        with (
            patch.object(discord.InteractionResponse, "send_message", AsyncMock()) as respond,
            patch.object(discord.Interaction, "original_response", AsyncMock()),
        ):
            await self.bot.tree._call(interaction)
        self.assertEqual(self.sent, [], "/status must not post in the channel")
        respond.assert_awaited_once()
        self.assertIs(respond.await_args.kwargs.get("ephemeral"), True)
        return respond.await_args.kwargs["embed"].to_dict()

    def check(self, embed, *, shows_domains):
        extra = ["Cookie Domains"] if shows_domains else []
        self.assertEqual([field["name"] for field in embed["fields"]], PUBLIC_FIELDS + extra)
        text = json.dumps(embed)
        self.assertEqual(DOMAIN in text, shows_domains)
        self.assertNotIn(COOKIE_NAME, text)
        self.assertNotIn(COOKIE_VALUE, text)

    async def test_public_reply_to_the_owner_hides_cookie_domains(self):
        # A message from a server that discord.py has not cached has no guild, like a DM.
        for cached in (True, False):
            with self.subTest(guild_cached=cached):
                embed = await self.run_prefix(OWNER_ID, SERVER_CHANNEL, guild_cached=cached)
                self.check(embed, shows_domains=False)

    async def test_owner_still_sees_cookie_domains_in_a_dm(self):
        self.check(await self.run_prefix(OWNER_ID, DM_CHANNEL), shows_domains=True)

    async def test_slash_reply_to_the_owner_is_always_private(self):
        # discord.py compares the interaction's age with the local clock, so a clock that
        # runs fast makes a new interaction look expired.
        for age in (timedelta(), timedelta(hours=1)):
            with self.subTest(age=age):
                self.check(await self.run_slash(OWNER_ID, age), shows_domains=True)

    async def test_others_get_the_status_without_cookie_domains(self):
        self.check(await self.run_prefix(OTHER_ID, SERVER_CHANNEL), shows_domains=False)
        self.check(await self.run_prefix(OTHER_ID, DM_CHANNEL), shows_domains=False)
        self.check(await self.run_slash(OTHER_ID), shows_domains=False)


if __name__ == "__main__":
    unittest.main()