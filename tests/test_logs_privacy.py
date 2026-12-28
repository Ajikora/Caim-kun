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
LOG_LINE = "synthetic log line"


def user_data(user_id):
    return {"id": str(user_id), "username": "u", "discriminator": "0", "avatar": None}


def http_error(cls, status):
    return cls(MagicMock(status=status, reason="synthetic"), "synthetic")


class LogsPrivacyTests(unittest.IsolatedAsyncioTestCase):
    """Runs the real command; only Discord's HTTP calls are replaced."""

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log_file = Path(temp.name) / "caim.log"
        self.log_file.write_text(f"{LOG_LINE}\n", encoding="utf-8")
        patcher = patch.object(admin, "LOG_FILE", self.log_file)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.bot = commands.Bot("!", intents=discord.Intents.none(), owner_id=OWNER_ID)
        self.bot.dispatch = MagicMock()
        self.state = self.bot._connection
        self.state.user = MagicMock(id=999)
        self.state.create_message = MagicMock()
        self.bot.http.start_private_message = AsyncMock(
            return_value={"id": str(DM_CHANNEL), "type": 1, "recipients": []}
        )
        self.dm_error = None
        self.sent = []
        self.bot.http.send_message = AsyncMock(side_effect=self.record)
        await admin.setup(self.bot)

    async def record(self, channel_id, *, params):
        if channel_id == DM_CHANNEL and self.dm_error:
            raise self.dm_error
        self.sent.append((channel_id, params.payload["content"]))

    def message(self, content, author_id=OWNER_ID, channel_id=SERVER_CHANNEL):
        message = MagicMock(content=content, _state=self.state)
        message.author = discord.User(state=self.state, data=user_data(author_id))
        message.channel.id = channel_id
        message.guild = MagicMock() if channel_id == SERVER_CHANNEL else None
        message.to_message_reference_dict.return_value = {"message_id": 1}
        return message

    async def run_slash(self, author_id=OWNER_ID, age=timedelta()):
        """Runs /logs in a server and returns the mocked interaction response."""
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
                "data": {"id": "5", "name": "logs", "type": 1},
            },
        )
        with (
            patch.object(discord.InteractionResponse, "send_message", AsyncMock()) as respond,
            patch.object(discord.Interaction, "original_response", AsyncMock()),
        ):
            await self.bot.tree._call(interaction)
        return respond

    def texts(self, channel_id):
        return [text for channel, text in self.sent if channel == channel_id]

    async def test_prefix_command_in_a_server_sends_the_log_by_dm_only(self):
        await self.bot.process_commands(self.message("!logs"))
        self.assertEqual(len(self.texts(DM_CHANNEL)), 1)
        self.assertIn(LOG_LINE, self.texts(DM_CHANNEL)[0])
        self.assertEqual(len(self.texts(SERVER_CHANNEL)), 1)
        self.assertNotIn(LOG_LINE, self.texts(SERVER_CHANNEL)[0])

    async def test_failed_dm_is_reported_without_the_log(self):
        for error in (
            http_error(discord.Forbidden, 403),
            http_error(discord.DiscordServerError, 503),
        ):
            with self.subTest(type(error).__name__):
                self.sent.clear()
                self.dm_error = error
                await self.bot.process_commands(self.message("!logs"))
                self.assertEqual(len(self.sent), 1)
                self.assertIn("couldn't DM you", self.texts(SERVER_CHANNEL)[0])
                self.assertNotIn(LOG_LINE, self.texts(SERVER_CHANNEL)[0])

    async def test_prefix_command_in_a_dm_sends_only_the_log(self):
        await self.bot.process_commands(self.message("!logs", channel_id=DM_CHANNEL))
        self.assertEqual(len(self.sent), 1)
        self.assertIn(LOG_LINE, self.texts(DM_CHANNEL)[0])

    async def test_slash_command_never_falls_back_to_the_channel(self):
        # discord.py compares the interaction's age with the local clock, so a clock that
        # runs fast makes a new interaction look expired.
        for age in (timedelta(), timedelta(hours=1)):
            with self.subTest(age=age):
                respond = await self.run_slash(age=age)
                self.assertEqual(self.sent, [])
                respond.assert_awaited_once()
                self.assertIn(LOG_LINE, str(respond.await_args))
                self.assertIs(respond.await_args.kwargs.get("ephemeral"), True)

    async def test_only_the_owner_can_run_it(self):
        await self.bot.process_commands(self.message("!logs", author_id=OTHER_ID))
        respond = await self.run_slash(author_id=OTHER_ID)
        self.assertEqual(self.sent, [])
        self.bot.http.start_private_message.assert_not_awaited()
        respond.assert_awaited_once()
        self.assertIn("Only my owner", str(respond.await_args))
        self.assertNotIn(LOG_LINE, str(respond.await_args))


if __name__ == "__main__":
    unittest.main()