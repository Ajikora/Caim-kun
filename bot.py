import logging
import os
import signal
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


def handle_stop_signals():
    """Makes kill and closing the terminal stop the bot as Ctrl+C does.

    Downloads run in their own session on Linux and macOS, so only the bot gets
    these signals and has to stop them.
    """
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        if stopping:
            return  # several can arrive together; a second Ctrl+C would cut the shutdown short
        stopping = True
        ctrl_c = signal.getsignal(signal.SIGINT)
        if not callable(ctrl_c):
            raise KeyboardInterrupt
        ctrl_c(signal.SIGINT, frame)

    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)  # Windows has no SIGHUP
        # Anything but the default was set on purpose, as nohup does.
        if signum is not None and signal.getsignal(signum) == signal.SIG_DFL:
            signal.signal(signum, stop)


def main():
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("DISCORD_TOKEN not found in .env file.")
    bot = PersonalBot()
    handle_stop_signals()
    bot.run(token)


if __name__ == "__main__":
    main()
