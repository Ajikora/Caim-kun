import os
import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

class PersonalBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        for filename in os.listdir("./cogs"):
            if filename.endswith(".py") and not filename.startswith("_"):
                await self.load_extension(f"cogs.{filename[:-3]}")
                print(f"Loaded cog: {filename}")

    async def on_ready(self):
        print(f"Logged in as {self.user} (ID: {self.user.id})")

def main():
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("DISCORD_TOKEN not found in .env file.")
    bot = PersonalBot()
    bot.run(token)

if __name__ == "__main__":
    main()