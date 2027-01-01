"""
ONE-TIME MAINTENANCE SCRIPT — run this once, then go back to running bot.py normally.

This wipes every global command AND every guild-specific command Discord has
registered for this bot, so there's nothing orphaned/duplicated left behind.
It does NOT re-add your commands — after this finishes, stop it and start
your normal bot.py, which will register everything fresh from a clean slate.

Usage:
    python reset_commands.py
"""
import asyncio
import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")

    # Wipe global commands.
    bot.tree.clear_commands(guild=None)
    await bot.tree.sync()
    print("Wiped ALL global commands.")

    # Wipe guild-specific commands for every guild this bot is in.
    for guild in bot.guilds:
        bot.tree.clear_commands(guild=guild)
        await bot.tree.sync(guild=guild)
        print(f"Wiped ALL guild-specific commands for {guild.name} ({guild.id}).")

    print("\nDone. Discord's command registry is now completely empty for this app.")
    print("Stop this script and start your normal bot.py to re-register everything fresh.")
    await bot.close()


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN not set. Add it to your .env file.")
    bot.run(TOKEN)
