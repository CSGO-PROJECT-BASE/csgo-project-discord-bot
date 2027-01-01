"""
Crash tickets from the launcher (added 22 December 2026).

THE ASK (the owner)
  When a player's game crashes in a new way, "it should save it and the
  launcher should tell them to open a ticket and where that file is located.
  It should have a button to auto create discord ticket for it".

WHAT THIS DOES
  * The launcher's button leaves a request on the host (invsvc action
    "crash_ticket"). The host only takes it from the player's own signed-in
    launcher, only when their Discord account is linked (Connect Discord), and
    only once an hour per player. See launcher crash_tickets.hpp.
  * Every 30 seconds this asks the host for new requests
    (GET /v1/bot/crash/feed) and opens a crash-0042 ticket for the player with
    the crash details as plain text, and a message asking them to drag the
    .dmp file in. The file never leaves their PC by itself.
  * It tells the host how it went (POST /v1/bot/crash/done): "posted" with the
    channel, "not_in_server" when the player is not in our Discord, or
    "failed". The launcher shows the player the answer.
  * A player can have one open crash ticket. A second request while it is open
    is posted inside that ticket instead.

ONCE ONLY
  Each request id is remembered in data.json (crash_tickets -> handled) before
  the host is told, so a host that missed the answer gets it again next time
  and no second ticket is opened.

ROUND 2 (22 December 2026, after code review)
  * The crash file can be the game's own .mdmp (about 170 MB). The host sends
    its size ("fileSize", bytes, 0 or missing when not known). Discord takes
    files up to 10 MB, so a bigger file is never asked for: the ticket says
    it is too big, where it is, to keep it, and that staff will ask if they
    need it. An .mdmp of unknown size counts as too big.
  * One time limit shared with the launcher (3 minutes, the host's
    kWaitSeconds). The feed says how many seconds each request has left
    ("expiresIn"); with less than MIN_SECONDS_LEFT the bot answers "failed"
    and opens nothing, so a player whose launcher has given up never gets a
    surprise second ticket. A host without "expiresIn" works as before.

WHAT IT NEEDS
  The new CsgoProjectHost.exe (crash_tickets.hpp) and the host address and
  password the bot already has (host_api.py). Off until then, with one log line.
  There is no command.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import botlog
import host_api
from storage import data, save_data

CHECK_EVERY_SECONDS = 15        # the launcher only waits 3 minutes, so look often
CHECK_WHEN_HOST_IS_OLD = 600    # the host answers "not found": it has no crash tickets yet, so look rarely
MIN_SECONDS_LEFT = 20           # do not start opening a ticket with less time than this left
DISCORD_FILE_LIMIT = 10_000_000 # Discord's upload limit without Nitro, in bytes (10 MB)
STORE_KEY = "crash_tickets"
KEEP_DAYS = 14


def store() -> dict:
    section = data.setdefault(STORE_KEY, {})
    section.setdefault("handled", {})
    return section


def clean(value, limit: int = 200) -> str:
    """Text from a player's launcher, made harmless for Discord: no backticks
    (it goes inside code blocks), no @, no new lines, cut to `limit`."""
    text = str(value or "")
    for bad in ("`", "@", "\r", "\n", "\t"):
        text = text.replace(bad, " " if bad in "\r\n\t" else "")
    text = " ".join(text.split())
    return text[:limit]


def _when(seconds) -> str:
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "unknown"
    return f"<t:{seconds}:f> (<t:{seconds}:R>)" if seconds > 0 else "unknown"


def _folder(path: str) -> str:
    return path.rsplit("\\", 1)[0] if "\\" in path else path


def _file_name(path: str) -> str:
    return path.rsplit("\\", 1)[-1]


def file_size(ticket: dict) -> int:
    """The crash file's size in bytes, 0 when the launcher did not say."""
    try:
        size = int(ticket.get("fileSize") or 0)
    except (TypeError, ValueError):
        return 0
    return size if 0 < size <= 10 ** 12 else 0


def size_text(size: int) -> str:
    if size >= 1_000_000:
        return f"{size / 1_000_000:.0f} MB"
    return f"{max(1, size // 1000)} KB"


def too_big_for_discord(ticket: dict) -> bool:
    """True when Discord would refuse the crash file. The game's own .mdmp
    is about 170 MB, so one of unknown size counts as too big."""
    size = file_size(ticket)
    if size:
        return size > DISCORD_FILE_LIMIT
    return clean(ticket.get("dumpPath"), 400).lower().endswith(".mdmp")


def crash_fields(ticket: dict) -> list:
    """The crash details, as (name, value) pairs for the first message."""
    place = clean(ticket.get("place")) or "unknown"
    reason = clean(ticket.get("reason"), 300)
    code = clean(ticket.get("code")) or "unknown"
    when = _when(ticket.get("crashedAt"))
    if ticket.get("inMatch"):
        when += ", during a match"
    dump = clean(ticket.get("dumpPath"), 400)
    steam_id = clean(ticket.get("steamId"), 20)
    fields = [
        ("Where it crashed", f"`{place}`" + (f"\n{reason}" if reason else "")),
        ("Error", f"`{code}`"),
        ("When", when),
        ("Versions", f"Launcher `{clean(ticket.get('launcherVersion'), 32) or 'unknown'}`, "
                     f"game `{clean(ticket.get('gameVersion'), 32) or 'unknown'}`"),
        ("Crash file on your PC",
         (f"```{dump}```" + (f"Size: {size_text(file_size(ticket))}" if file_size(ticket) else ""))
         if dump else "The launcher did not say where it is."),
    ]
    signature = clean(ticket.get("signature"), 80)
    if signature:
        fields.append(("Crash id (for staff)", f"`{signature}`"))
    if steam_id.isdigit():
        account = clean(ticket.get("accountName"), 64) or "(no name)"
        fields.append(("Launcher account", f"{account}\nhttps://steamcommunity.com/profiles/{steam_id}"))
    return fields


def send_now_text(ticket: dict) -> str:
    """The second message: what to drag into the ticket and where it is."""
    dump = clean(ticket.get("dumpPath"), 400)
    log = clean(ticket.get("logPath"), 400)
    if not dump:
        return ("**What to send us now**\n"
                "Please drag the newest `GAME CRASH` .dmp and .txt files from the `logs\\game crashes` folder "
                "inside your CS:GO Project folder into this channel. Nothing is sent until you do.")
    if too_big_for_discord(ticket):
        size = file_size(ticket)
        lines = [
            "**About the crash file**",
            f"This crash file is too big for Discord{f' ({size_text(size)})' if size else ''}, "
            "so please do not try to send it. It is here:",
            f"```{_folder(dump)}```",
            f"File: **{_file_name(dump)}**",
            "Please keep it, do not delete it. Staff will ask you for it if they need it. "
            "The crash details above are already in this ticket.",
        ]
        if log:
            lines += [
                "",
                f"One small file does help: please drag **{_file_name(log)}** into this channel. It is in this folder:",
                f"```{_folder(log)}```",
            ]
        return "\n".join(lines)
    lines = [
        "**What to send us now**",
        "Discord cannot take the file from the launcher, so we need you to send it:",
        "1. Open File Explorer, click the bar at the top, paste this folder and press Enter:",
        f"```{_folder(dump)}```",
        f"2. Drag **{_file_name(dump)}** into this channel.",
    ]
    if log:
        lines.append(f"3. Drag **{_file_name(log)}** in as well, it is in the same folder.")
    lines.append("The crash file only says where the game went wrong. It stays on your PC until you send it.")
    return "\n".join(lines)


# The part that opens a ticket by itself when a player's game crashed.
class CrashTickets(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.last_problem = ""

    async def cog_load(self):
        if host_api.configured():
            self.poll.start()
        else:
            botlog.event("Crash tickets from the launcher are off: " + host_api.NOT_SET_UP)

    async def cog_unload(self):
        self.poll.cancel()

    def _problem(self, problem: str) -> None:
        """Log only when the answer changes, never on every check (that was
        about 5,760 lines a day). Checks slow right down while the host does
        not have crash tickets yet, and go back to every 15 seconds once it does."""
        if problem != self.last_problem:
            botlog.event(f"Crash tickets from the launcher: {problem}" if problem
                         else "Crash tickets from the launcher: the host answers again.")
        self.last_problem = problem
        seconds = CHECK_WHEN_HOST_IS_OLD if problem == host_api.NOT_ON_HOST_YET else CHECK_EVERY_SECONDS
        if self.poll.seconds != seconds:
            self.poll.change_interval(seconds=seconds)

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def poll(self):
        # An error that escapes a tasks.loop stops it for good, silently.
        try:
            await self.check_once()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Crash tickets: one check failed; trying again next time", error)

    @poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    def _guild(self):
        guild_id = data.get("config", {}).get("guild_id")
        guild = self.bot.get_guild(int(guild_id)) if guild_id else None
        if guild is None and self.bot.guilds:
            guild = self.bot.guilds[0]
        return guild

    async def check_once(self) -> int:
        """Handle every new request. Returns how many tickets were posted."""
        self.forget_old()
        ok, answer, problem = await host_api.call("GET", "crash/feed", quiet=True)
        if not ok:
            self._problem(problem)
            return 0
        self._problem("")
        guild = self._guild()
        if guild is None:
            return 0
        posted = 0
        received = time.monotonic()
        for ticket in answer.get("tickets") or []:
            if not isinstance(ticket, dict) or not str(ticket.get("id") or "").isdigit():
                continue
            result = await self.handle(guild, ticket, time.monotonic() - received)
            if result == "posted":
                posted += 1
        return posted

    async def _member(self, guild, discord_id: str):
        if not discord_id.isdigit():
            return None
        member = guild.get_member(int(discord_id))
        if member is not None:
            return member
        fetch = getattr(guild, "fetch_member", None)
        if fetch is None:
            return None
        try:
            return await fetch(int(discord_id))
        except discord.NotFound:
            return None
        except discord.HTTPException as error:
            botlog.swallowed("crash tickets: looking up a member", error)
            return None

    @staticmethod
    def too_late(ticket: dict, seconds_since_feed: float = 0.0) -> bool:
        """True when the launcher is about to stop waiting (or has), by the
        host's clock. A host that does not send "expiresIn" is never too late."""
        try:
            left = float(ticket["expiresIn"])
        except (KeyError, TypeError, ValueError):
            return False
        return left - seconds_since_feed < MIN_SECONDS_LEFT

    # Does one crash: opens a ticket or adds it to the one that is open, then
    # tells the host.
    async def handle(self, guild, ticket: dict, seconds_since_feed: float = 0.0) -> str:
        request_id = str(ticket["id"])
        handled = store()["handled"]
        record = handled.get(request_id)
        if record is None and self.too_late(ticket, seconds_since_feed):
            botlog.decision("crash", f"crash request #{request_id}: the launcher has stopped waiting, not opened")
            record = {"result": "failed"}
            record["at"] = datetime.now(timezone.utc).isoformat()
            handled[request_id] = record
            save_data(data)
        if record is None:
            record = await self._open(guild, ticket)
            record["at"] = datetime.now(timezone.utc).isoformat()
            # Remembered before the host is told: a host that misses the
            # answer gets the same answer again, never a second ticket.
            handled[request_id] = record
            save_data(data)
        ok, answer, problem = await host_api.call("POST", "crash/done", {
            "id": request_id,
            "result": record["result"],
            "guildId": str(record.get("guild_id") or ""),
            "channelId": str(record.get("channel_id") or ""),
        })
        if not ok:
            botlog.warning(f"Crash request #{request_id} was handled ({record['result']}) but the host was not told: "
                           f"{problem}")
        elif answer.get("tooLate") and record["result"] == "posted" and not record.get("told_late"):
            await self._tell_too_late(guild, request_id, record)
        return record["result"]

    async def _tell_too_late(self, guild, request_id: str, record: dict) -> None:
        """Round 3 (22 Dec 2026): the host refuses "posted" after the 3 minutes,
        because the launcher has already told the player it failed. The ticket
        is open all the same, so the player is told here that this is the one
        to use, and is not left opening a second one by hand."""
        record["told_late"] = True
        save_data(data)
        botlog.decision("crash", f"crash request #{request_id}: opened after the launcher stopped waiting, player told")
        channel = guild.get_channel(int(record.get("channel_id") or 0)) if record.get("channel_id") else None
        if channel is None:
            return
        try:
            await channel.send(
                "This ticket took a little longer than the launcher waits, so the launcher may have said it could "
                "not open one. **This is your ticket:** there is no need to open another one. If you already did, "
                "tell us here and we will close the extra one.")
        except discord.HTTPException as error:
            botlog.swallowed("crash: telling the player about a late ticket", error)

    # Makes the private channel for one crash.
    async def _open(self, guild, ticket: dict) -> dict:
        request_id = str(ticket["id"])
        member = await self._member(guild, str(ticket.get("discordId") or ""))
        if member is None:
            botlog.decision("crash", f"crash request #{request_id}: the player is not in the server")
            return {"result": "not_in_server"}

        from cogs import tickets
        title = "Game crash: ticket #{number}"
        fields = crash_fields(ticket)
        channel = None
        try:
            channel, _number = await tickets.open_ticket(
                guild, member, kind="crash", name_prefix="crash", title=title,
                description=(f"{member.mention}, your game crashed and the launcher opened this ticket for you. "
                             "A staff member will look at it as soon as they can."),
                fields=fields, log_title="Crash Ticket Opened (from the launcher)",
                extra={"crash_request": request_id, "steam_id": clean(ticket.get("steamId"), 20)},
            )
        except tickets.TicketError as error:
            # They already have a crash ticket open: the new crash goes in there.
            channel = getattr(error, "channel", None)
            if channel is not None:
                try:
                    await channel.send(
                        f"{member.mention}, the launcher sent another crash.",
                        embed=self._embed("Another game crash", fields),
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
                    )
                except discord.HTTPException as send_error:
                    botlog.problem(f"Crash request #{request_id}: could not post in the open crash ticket",
                                   send_error)
                    channel = None
        except Exception as error:  # noqa: BLE001
            botlog.problem(f"Could not open a crash ticket for request #{request_id}", error)
            channel = None

        if channel is None:
            return {"result": "failed"}
        try:
            await channel.send(send_now_text(ticket), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed(f"crash request #{request_id}: the what-to-send message", error)
        botlog.decision("crash", f"crash request #{request_id} for {botlog.who(member)} is in #{channel.name}")
        return {"result": "posted", "guild_id": str(guild.id), "channel_id": str(channel.id)}

    @staticmethod
    def _embed(title: str, fields: list) -> discord.Embed:
        embed = discord.Embed(title=title, color=discord.Color.orange(), timestamp=datetime.now(timezone.utc))
        for name, value in fields:
            embed.add_field(name=name, value=str(value)[:1024] or "-", inline=False)
        return embed

    @staticmethod
    def forget_old() -> None:
        now = datetime.now(timezone.utc)
        handled = store()["handled"]
        changed = False
        for key, record in list(handled.items()):
            try:
                age = (now - datetime.fromisoformat(record.get("at", ""))).days
            except (TypeError, ValueError):
                age = KEEP_DAYS + 1
            if age > KEEP_DAYS:
                handled.pop(key, None)
                changed = True
        if changed:
            save_data(data)


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(CrashTickets(bot))
