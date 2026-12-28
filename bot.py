import logging
import os
import time

import aiohttp
import discord
from discord.ext import commands
from dotenv import load_dotenv

from media.network import LocalSSRFProxy, create_safe_http_session
from media.state import setup_logging

load_dotenv()
setup_logging()
logger = logging.getLogger("caim.bot")


class PersonalBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.start_time = time.monotonic()
        self.http_session: aiohttp.ClientSession | None = None
        self.egress_proxy: LocalSSRFProxy | None = None

    async def setup_hook(self):
        self.http_session = create_safe_http_session()
        self.egress_proxy = LocalSSRFProxy()
        await self.egress_proxy.start()
        for filename in sorted(os.listdir("./cogs")):
            if filename.endswith(".py") and not filename.startswith("_"):
                await self.load_extension(f"cogs.{filename[:-3]}")
                logger.info(f"Loaded cog: {filename}")

    async def on_ready(self):
        if self.user is not None:
            logger.info(f"Logged in as {self.user} (ID: {self.user.id})")

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ):
        if isinstance(error, commands.CommandNotFound) and (
            ctx.invoked_with or ""
        ).lower().startswith(("http://", "https://")):
            return
        await super().on_command_error(ctx, error)

    async def close(self):
        if self.egress_proxy is not None:
            await self.egress_proxy.close()
            self.egress_proxy = None
        if self.http_session is not None and not self.http_session.closed:
            await self.http_session.close()
            self.http_session = None
        await super().close()


def main():
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("DISCORD_TOKEN not found in .env file.")
    bot = PersonalBot()
    bot.run(token)


if __name__ == "__main__":
    main()
