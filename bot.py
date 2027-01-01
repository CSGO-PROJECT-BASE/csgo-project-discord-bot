# Starts the bot, loads every part, sends the command list to Discord only
# when it changed, logs errors.

import hashlib
import json
import os
import sys

import asyncio

from dotenv import load_dotenv
load_dotenv()

# Log files (1 Oct 2026): started before anything else so that every line the
# bot prints and every error, from the first import on, lands in the logs
# folder as well as on the console. See botlog.py.
import botlog
botlog.setup()

import discord
from discord import app_commands
from discord.ext import commands

import webapp
from shared import cs
from storage import data  # noqa: F401  (imported so storage is initialized before cogs load)

TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.guilds = True
intents.reactions = True
# Needed for Member.status (online/idle/dnd/offline) to actually report
# anything real - without it every member always reports as offline. Also
# requires toggling "Presence Intent" on under Bot -> Privileged Gateway
# Intents in the Discord Developer Portal, or the bot fails to connect.
intents.presences = True

# 7 Oct 2026: WHO THE BOT MAY PING. The bot's role has the "Mention everyone,
# here and all roles" permission (the update, match and league pings need it),
# and until now nothing limited what a message could ping. So any text the bot
# repeated back could ping the whole server: an @everyone typed into a ban
# reason or a giveaway prize, or a role named in a reply such as
# "/cs automod exempt". From now on a bot message can only ping the members
# it names. A message that is MEANT to ping a role says so itself, by passing
# allowed_mentions (see set_roles.allowed(), the ticket staff ping in
# cogs/tickets.py and the review ping in cogs/verification.py). Nothing in the
# bot ever pings @everyone or @here.
bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True),
)

# Cog modules, each exposing an async setup_cog(bot) function.
# matchmaking removed: queueing/matches are now handled entirely by the app,
# not via Discord commands. roster_api and discord_bridge aren't commands.Cogs -
# they register HTTP routes on the shared server in webapp.py (started once at
# the end of setup_hook below), for the website's Team page and the launcher's
# Discord link flow respectively.
from cogs import (
    tickets, logs, moderation, automod, giveaways, welcome, utility, profiles,
    roster_api, discord_bridge, discord_link, donations_api, verification,
    status_watch, comeback, installer_help, supporter_roles, creators,
    set_roles, live_info, league, honeypot, crossban, feedback,
    host_bans, identity_resets, social_rewards, translate, ban_appeals,
    crash_tickets, player_messages, disk_warning,
)

# set_roles, live_info and league were added on 4 Oct 2026 (the set-roles
# channel, the live numbers from the launcher, and league teams in Discord).
# honeypot was added on 12 Oct 2026 (the trap channel for hacked accounts).
# crossban was added on 17 Oct 2026 (the ban list shared with other servers).
# feedback was added on 2 Nov 2026 (the leave-feedback channel, reviews on the
# website and the review score channel). It must load after live_info.
# host_bans was added on 10 Nov 2026 (permanent launcher bans are banned on
# Discord too; off until HOST_BANS_URL is set in .env).
# identity_resets was added on 14 Nov 2026 (launcher account unlock requests
# from the launcher's lock screen, and the staff Reset token button).
# social_rewards was added on 18 Nov 2026 (5 cases and a day of Supporter for
# a social media post with #csgoproject). It must load after
# supporter_roles, giveaways and identity_resets, whose helpers it uses.
# translate was added on 5 Dec 2026 (messages in another language get an
# English translation posted under them; off until DEEPL_API_KEY is set in
# .env). It must load after automod, whose command group it sits in.
# ban_appeals was added on 11 Dec 2026 (ban appeals sent from the website's
# appeal page become staff tickets; uses DB_API_URL and SUPPORTER_API_TOKEN).
# It must load after tickets, feedback and host_bans, whose helpers it uses.
# crash_tickets was added on 22 Dec 2026 (the launcher's crash ticket button:
# opens crash-0042 tickets from the host's list; off until the host has it).
# It must load after tickets, whose open_ticket it uses.
# player_messages was added on 22 Dec 2026 (tickets and staff replies for players
# with no Discord, through the website's messages page). It must load after
# tickets and ban_appeals, whose helpers it uses.
COG_MODULES = [
    tickets, logs, moderation, automod, giveaways, welcome, utility, profiles,
    roster_api, discord_bridge, discord_link, donations_api, verification,
    status_watch, comeback, installer_help, supporter_roles, creators,
    set_roles, live_info, league, honeypot, crossban, feedback,
    host_bans, identity_resets, social_rewards, translate, ban_appeals,
    crash_tickets, player_messages, disk_warning,
]


def _loop_problem(loop, context) -> None:
    """A background job died with an error nobody was waiting for. Without
    this it would only ever show as one easily missed console line."""
    error = context.get("exception")
    botlog.problem(f"Background job error: {context.get('message')}", error)


# Runs once at the start: loads every part, then starts the web address the host
# calls.
@bot.event
async def setup_hook():
    asyncio.get_running_loop().set_exception_handler(_loop_problem)
    for module in COG_MODULES:
        try:
            await module.setup_cog(bot)
        except Exception as error:
            botlog.problem(f"Could not load {module.__name__}; the bot will not start", error)
            raise
    botlog.event(f"Loaded {len(COG_MODULES)} parts: " + ", ".join(m.__name__.split('.')[-1] for m in COG_MODULES))

    # Every cog has now registered whatever HTTP routes it needs on the shared
    # app (roster_api, discord_bridge). Start the one server that serves them
    # all on SERVER_PORT. Must come AFTER the loop: aiohttp freezes the app's
    # router on runner setup, so no route may be added once this has run.
    await webapp.start()

    # The shared /cs group only gets added to the tree once, here, after
    # every cog has had a chance to attach its subcommands/subgroups to it.
    bot.tree.add_command(cs)


_synced = False

# SYNC ONLY WHAT CHANGED (28 Sep 2026). Sending the whole command list to
# Discord on every start is slow, is rate limited, and makes Discord refresh
# every member's command list even when nothing changed. After a sync the bot
# now remembers, in this small file next to data.json, a fingerprint of the
# commands it sent and the id and version Discord gave each one. On the next
# start, if the commands in the code have the same fingerprint AND Discord
# still has exactly those command versions, the upload is skipped. Anything
# else (new code, a wiped command list, another copy of the bot having synced
# something different) syncs exactly as before. Deleting the file just means
# the next start syncs.
SYNC_STATE_FILE = "command_sync_state.json"


def _load_sync_state() -> dict:
    try:
        with open(SYNC_STATE_FILE, "r") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_sync_state(state: dict) -> None:
    temp_file = SYNC_STATE_FILE + ".tmp"
    try:
        with open(temp_file, "w") as f:
            json.dump(state, f, indent=2)
        os.replace(temp_file, SYNC_STATE_FILE)
    except OSError as e:
        print(f"Could not remember the command sync ({e!r}); the next start will sync again.")


def _command_fingerprint(guild):
    """A fingerprint of exactly what tree.sync(guild=guild) would upload, or
    None if it cannot be worked out (then the bot just syncs)."""
    try:
        payload = []
        for command in bot.tree.get_commands(guild=guild):
            try:
                payload.append(command.to_dict(bot.tree))
            except TypeError:  # discord.py before 2.4 takes no tree argument
                payload.append(command.to_dict())
        text = json.dumps(payload, sort_keys=True, default=str)
    except Exception:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _live_command_versions(guild) -> list:
    """The id and version of every command Discord holds for this guild.
    Discord gives a command a new version whenever it is changed."""
    rows = await bot.http.get_guild_commands(bot.application_id, guild.id)
    return sorted(f"{row.get('id')}:{row.get('version')}" for row in rows)


# Runs when Discord says the bot is online. It can run again after a lost
# connection, so the start work is done once.
@bot.event
async def on_ready():
    global _synced
    print(f"Logged in as {bot.user} in {len(bot.guilds)} server(s)")

    if _synced:
        # on_ready can fire again after a reconnect - only sync once per process
        # so we don't hammer Discord's rate limits on every gateway resume.
        return
    _synced = True

    # This bot only runs in specific guilds, so we ONLY sync commands to
    # those guilds - never globally. Registering the same commands both
    # globally AND per-guild causes Discord to show two separate entries
    # for each command in the client's command list (it does not dedupe
    # across scopes), and since global command updates can take up to an
    # hour to propagate while guild syncs are instant, the stale global
    # copy is what was causing CommandSignatureMismatch errors.
    #
    # IMPORTANT: copy_global_to() reads commands from the tree's local
    # in-memory global bucket. clear_commands(guild=None) empties that
    # same bucket - so the guild sync MUST happen first, while the tree
    # is still fully populated, and the global wipe happens last.
    sync_state = _load_sync_state()
    for guild in bot.guilds:
        try:
            bot.tree.copy_global_to(guild=guild)
            fingerprint = _command_fingerprint(guild)
            remembered = sync_state.get(str(guild.id)) or {}
            if fingerprint and remembered.get("fingerprint") == fingerprint and remembered.get("live"):
                try:
                    unchanged = await _live_command_versions(guild) == remembered["live"]
                except Exception:
                    unchanged = False
                if unchanged:
                    print(f"Guild commands for {guild.id} are unchanged - sync skipped.")
                    continue
            synced_guild = await bot.tree.sync(guild=guild)
            print(f"Guild sync OK for {guild.id}: {len(synced_guild)} commands.")
            if fingerprint:
                try:
                    sync_state[str(guild.id)] = {
                        "fingerprint": fingerprint,
                        "live": await _live_command_versions(guild),
                    }
                    _save_sync_state(sync_state)
                except Exception as e:
                    print(f"Could not read back the synced commands for {guild.id} ({e!r}); the next start will sync again.")
        except Exception as e:
            print(f"GUILD SYNC FAILED for {guild.id}: {e!r}")
            if "maximum size" in str(e):
                # 17 Oct 2026: Discord keeps the OLD command list when this
                # happens, so new commands just never show up.
                print("  The /cs command's names and descriptions add up to more than Discord's 8,000 "
                      "characters, so Discord kept the old command list. Shorten some descriptions "
                      "(tests/test_botlog.py measures it).")

    # Now wipe any global commands left over from before (one-time cleanup -
    # harmless to run every startup since it's just an empty payload after
    # the first time). This must come AFTER the guild sync above.
    try:
        bot.tree.clear_commands(guild=None)
        # Asking is one quick call; the empty upload is only sent when there
        # really is something left over to clear.
        try:
            leftover = bool(await bot.tree.fetch_commands())
        except Exception:
            leftover = True  # could not ask, so clear anyway, as before
        if leftover:
            await bot.tree.sync()
            print("Cleared any leftover global commands.")
        else:
            print("No leftover global commands to clear.")
    except Exception as e:
        print(f"GLOBAL CLEAR FAILED: {e!r}")

    print(f"Synced commands to {len(bot.guilds)} guild(s).")


# Answers the member with a plain message when a command went wrong, and writes
# the error to the log.
@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, (app_commands.MissingPermissions, app_commands.CheckFailure)):
        botlog.decision(
            "commands",
            f"refused /{interaction.command.qualified_name if interaction.command else 'unknown'} "
            f"for {botlog.who(interaction.user)}: {error}",
        )
        message = "You don't have permission to use this command."
        if isinstance(error, app_commands.CheckFailure) and str(error):
            message = str(error)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass  # the interaction expired; nothing more to tell them
        return

    if isinstance(error, app_commands.CommandSignatureMismatch):
        # Discord served a stale/cached command definition that doesn't match
        # the currently-running code. This resolves itself once sync catches
        # up (usually within a few minutes of a restart/deploy) - it isn't a
        # bug in the command itself.
        print(f"Command signature mismatch (stale Discord cache): {error!r}")
        message = (
            "This command was just updated and Discord hasn't fully refreshed it on its end yet. "
            "Please try again in a minute — if it keeps happening, restart the bot."
        )
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass
        return

    # Unexpected error - log it (with the full traceback, in logs/errors.log)
    # and let the user know something went wrong. The reference in the reply
    # is written beside the error in the log, so a screenshot finds it.
    reference = botlog.new_reference()
    command = interaction.command.qualified_name if interaction.command else "unknown"
    original = getattr(error, "original", None) or error
    botlog.problem(
        f"Command /{command} failed, reference {reference}, used by {botlog.who(interaction.user)} "
        f"in #{getattr(interaction.channel, 'name', '?')}",
        original,
    )
    message = f"Something went wrong running that command. If you report it, quote reference `{reference}`."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.listen("on_interaction")
async def _log_interaction(interaction: discord.Interaction):
    """Every slash command, button press, menu choice and form goes in
    logs/bot.log, with who used it and where."""
    line = botlog.describe_interaction(interaction)
    if line:
        botlog.event(line)


@bot.listen("on_app_command_completion")
async def _log_command_done(interaction: discord.Interaction, command):
    botlog.event(f"FINISHED /{command.qualified_name} for {botlog.who(interaction.user)}")


@bot.event
async def on_error(event_method: str, *args, **kwargs):
    """An error inside one of the bot's own listeners (a new message, a
    reaction, a member joining). discord.py would only print it."""
    error = sys.exc_info()[1]
    detail = ""
    if args:
        detail = f" (first detail: {str(args[0])[:300]})"
    botlog.problem(f"Error while handling {event_method}{detail}", error)


@bot.listen("on_guild_join")
async def _log_guild_join(guild: discord.Guild):
    botlog.event(f"Bot was added to the server {botlog.who(guild)}")


@bot.listen("on_member_join")
async def _log_member_join(member: discord.Member):
    botlog.event(f"MEMBER JOINED {botlog.who(member)}")


@bot.listen("on_member_remove")
async def _log_member_remove(member: discord.Member):
    botlog.event(f"MEMBER LEFT {botlog.who(member)}")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN not set. Add it to your .env file.")
    # The host panel's Stop sends SIGTERM. It is treated like Ctrl+C, so the
    # bot closes cleanly and a change still waiting to be saved (saves wait a
    # quarter of a second, see storage.py) reaches data.json first.
    try:
        import signal
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    except (AttributeError, ValueError, OSError):
        pass
    # log_handler=None: botlog.setup() above already sends discord.py's own
    # messages to the console and the log files; a second handler would
    # print every line twice.
    try:
        bot.run(TOKEN, log_handler=None)
    except Exception as error:
        botlog.problem("The bot stopped with an error", error)
        raise
    finally:
        botlog.event("Bot stopped.")
        botlog.flush()
