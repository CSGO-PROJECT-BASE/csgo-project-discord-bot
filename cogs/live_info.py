"""
Live information from the launcher, shown in Discord (added 4 October 2026).

Everything here runs by itself once it is set up. It reads the host's bot feed
(cogs/host_feed.py) and one small public file from the update server.

WHAT IT DOES
  * COUNTERS. Three voice channels nobody can join, whose names are the
    numbers: players online, players searching, servers in use. Discord lets
    a channel be renamed only twice in ten minutes, so they are brought up to
    date every six minutes, and only when a number has changed.
  * DAILY INFO. At 9am UK time, yesterday in a few lines: the most players on
    at once, how many different players, matches played, new players, the
    five best end of match drops (by price, added 4 November 2026) and the
    five best unboxes of the day.
  * WHEN TO PLAY. A picture of the week showing when players are usually on
    (when_to_play_card.py), redrawn every Monday, with the busiest times
    written underneath as Discord times so everyone reads them in their own
    time zone.
  * UPDATE PING. Every two minutes the bot reads release_config.json from the
    update server. The manifest builder uploads that file LAST, so a new
    version number there means a release has finished publishing. The bot
    then posts in the updates channel and pings the Updates role. Nothing has
    to be done by hand, and the first time it runs it only remembers the
    version (it does not ping for the release that is already out).
  * MATCH PINGS. When enough players are searching for a match to be close,
    the PUG Notifications role is pinged in the match alerts channel, at most
    once every 45 minutes.
  * REGION ROLES. Players whose Discord is connected through the launcher get
    a role for their continent (Europe, North America, ...), worked out from
    the two-letter country their Windows is set to, which the launcher already
    sends. Never an address. Lots of PCs in Europe are still set to United
    States (the Windows default), so the player's usual ping to our game
    servers (in Germany) overrules it: under 80 ms is only possible from
    Europe, so they get Europe whatever Windows says (11 Dec 2026). A player
    can switch it off with "Hide my region" in the set-roles channel. The bot
    only ever removes region roles it gave.

Roles to ping come from cogs/set_roles.py.

WHAT IT NEEDS IN .env
  STATS_TOKEN        (see cogs/host_feed.py) for everything except the update ping
  UPDATE_CONFIG_URL  optional; defaults to
                     https://updatedownloads.example.com/release_config.json

Commands (staff), all under /cs live:
  setup      make the category, the three counters and the three channels
             (daily-info, when-to-play, match-alerts); safe to run again
  status     what is set up, the numbers right now, anything wrong
  refresh    bring the counters, the picture and the region roles up to date now
  daily      post yesterday's info now (or pick the channel)
  updates    pick the channel update pings go to, and show the version it knows
  pugs       how many players must be searching for a match ping, and the gap
"""
from __future__ import annotations

import asyncio
import datetime
import io
import os
import time
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
import when_to_play_card
from cogs import host_feed, set_roles
# Region roles and the settings are in their own files (19 Dec 2026). Other
# cogs keep using them as live_info.<name>.
from cogs.live_regions import remove_region_role, sync_regions  # noqa: F401
from cogs.live_settings import alerts_channel, conf, updates_channel
from storage import data, save_data
from shared import cs, staff_check

live_group = app_commands.Group(name="live", description="Live numbers from the launcher", parent=cs)

UPDATE_CONFIG_URL = os.getenv(
    "UPDATE_CONFIG_URL", "https://updatedownloads.example.com/release_config.json"
).strip()

CATEGORY_NAME = "\U0001F4CA CS:GO Project live"
COUNTER_KEYS = ("online", "searching", "servers")
TEXT_CHANNELS = (
    # key in the settings, channel name, topic
    ("daily_channel_id", "daily-info", "Yesterday in CS:GO Project, posted every morning."),
    ("graph_channel_id", "when-to-play", "When players are usually on."),
    ("alerts_channel_id", "match-alerts", "Pings when a match is close to filling or a league team is searching."),
)
COUNTER_CHECK_SECONDS = 30   # how often the counters look for a new number
RENAMES_PER_WINDOW = 2       # Discord allows two renames per channel...
RENAME_WINDOW_SECONDS = 600  # ...in any ten minutes
RENAME_WAIT_LIMIT = 10       # never sit waiting on Discord longer than this
DAILY_HOUR_UK = 9
REGION_MINUTES = 30
STALE_SECONDS = 300          # numbers older than this are not shown as "right now"


# ---------------------------------------------------------------------------
# UK time, with or without time zone data on the host
# ---------------------------------------------------------------------------

def uk_offset(utc: datetime.datetime) -> datetime.timedelta:
    """British Summer Time runs from 01:00 UTC on the last Sunday of March to
    01:00 UTC on the last Sunday of October."""
    def last_sunday(month):
        day = datetime.datetime(utc.year, month, 31, 1, tzinfo=datetime.timezone.utc)
        return day - datetime.timedelta(days=(day.weekday() + 1) % 7)
    summer = last_sunday(3) <= utc < last_sunday(10)
    return datetime.timedelta(hours=1 if summer else 0)


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def uk_now(utc: datetime.datetime | None = None) -> datetime.datetime:
    """UK wall-clock time, carried in a UTC-labelled datetime (only its
    fields are used)."""
    utc = utc or utc_now()
    return utc + uk_offset(utc)


def next_uk_time(weekday: int, hour: int, utc: datetime.datetime | None = None) -> int:
    """Unix time of the next time it is this weekday (0 = Monday) and hour in
    the UK. Used so Discord shows each reader their own local time."""
    utc = utc or utc_now()
    wall = uk_now(utc)
    target = wall.replace(hour=hour, minute=0, second=0, microsecond=0) + datetime.timedelta(
        days=(weekday - wall.weekday()) % 7)
    if target <= wall:
        target += datetime.timedelta(days=7)
    as_utc = target - uk_offset(target)
    return int(as_utc.timestamp())


def clean_name(text: str) -> str:
    """A player's or team's name, safe to put in a message: no pings, no
    formatting tricks."""
    text = discord.utils.escape_mentions(str(text or "")).replace("`", "'")
    return discord.utils.escape_markdown(text).strip() or "Someone"


# ---------------------------------------------------------------------------
# Texts (kept apart from Discord so they can be tested)
# ---------------------------------------------------------------------------

def counter_names(now_block: dict) -> dict:
    online = int(now_block.get("online") or 0)
    searching = int(now_block.get("searching") or 0)
    busy = int(now_block.get("serversBusy") or 0)
    total = int(now_block.get("serversTotal") or 0)
    servers = f"{busy} of {total}" if total > 0 else str(busy)
    return {
        "online": f"\U0001F7E2 Players online: {online}",
        "searching": f"\U0001F50E Searching: {searching}",
        "servers": f"\U0001F5A5️ Servers in use: {servers}",
    }


def feed_is_fresh(feed: dict, now: float | None = None) -> bool:
    minute_at = int((feed.get("now") or {}).get("minuteAt") or 0)
    return minute_at > 0 and (now or time.time()) - minute_at <= STALE_SECONDS


# Yesterday in words, with the best drops at the top.
def daily_text(yesterday: dict) -> str:
    lines = [
        "\U0001F4C5 **Yesterday in CS:GO Project**",
        f"Most players online at once: **{int(yesterday.get('peakOnline') or 0)}**",
    ]
    if "uniquePlayers" in yesterday:
        lines.append(f"Different players online: **{int(yesterday.get('uniquePlayers') or 0)}**")
    lines.append(f"Matches played: **{int(yesterday.get('matches') or 0)}**")
    lines.append(f"New players: **{int(yesterday.get('newPlayers') or 0)}**")
    # 4 Nov 2026: the best end of match drops, dearest first. The unboxes
    # below only ever counted cases opened at normal odds, so on a day when
    # nobody (or only staff) opened a case the post had no items in it at all.
    drops = [d for d in (yesterday.get("topDrops") or []) if isinstance(d, dict) and d.get("item")]
    if drops:
        lines.append("")
        lines.append("\U0001F48E **Best drops of the day**")
        for place, drop in enumerate(drops[:5], start=1):
            item = clean_name(drop.get("item"))
            if drop.get("statTrak") and "stattrak" not in item.lower():
                item = "StatTrak " + item
            price = clean_name(drop.get("price")) if drop.get("price") else ""
            worth = f" ({price})" if price else ""
            lines.append(f"{place}. **{clean_name(drop.get('player'))}** got **{item}**{worth}")
    unboxes = [u for u in (yesterday.get("topUnboxes") or []) if isinstance(u, dict) and u.get("item")]
    if unboxes:
        lines.append("")
        lines.append("\U0001F4E6 **Best unboxes of the day**")
        for place, unbox in enumerate(unboxes[:5], start=1):
            item = clean_name(unbox.get("item"))
            if unbox.get("statTrak") and "stattrak" not in item.lower():
                item = "StatTrak " + item
            try:
                wear = f" (float {float(unbox.get('float')):.4f})"
            except (TypeError, ValueError):
                wear = ""
            lines.append(f"{place}. **{clean_name(unbox.get('player'))}** unboxed **{item}**{wear}")
    return "\n".join(lines)


def graph_text(grid, utc: datetime.datetime | None = None) -> str:
    lines = ["\U0001F552 **When to play**",
             "This is when players are usually online. The busiest times, shown in your own time zone:"]
    for weekday, hour, average in when_to_play_card.best_windows(grid):
        start = next_uk_time(weekday, hour, utc)
        lines.append(f"**{when_to_play_card.DAY_NAMES[weekday]}s** around <t:{start}:t> to <t:{start + 3 * 3600}:t> "
                     f"(about {max(1, round(average))} players on)")
    lines.append("The picture is redrawn every Monday from the last four weeks.")
    return "\n".join(lines)


def update_text(version: str, ping: str) -> str:
    start = (ping + " ") if ping else ""
    return (f"{start}\U0001F680 **CS:GO Project {clean_name(version)} is out.**\n"
            "Open CS:GO Project to get the update. If the game is open, close it first.")


def pug_text(searching: int, ping: str) -> str:
    start = (ping + " ") if ping else ""
    return (f"{start}\U0001F3AE **{searching} players are searching right now.** "
            "Hop on and search and the match will fill.")


def read_version(body) -> str | None:
    if not isinstance(body, dict):
        return None
    version = str(body.get("version") or "").strip()
    return version[:40] or None


# ---------------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------------

def counter_overwrites(guild) -> dict:
    """Everyone can see the numbers; nobody can join."""
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False, send_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True),
    }


async def make_everything(guild) -> list:
    """Make whatever is missing. Returns plain lines saying what was made."""
    c = conf()
    made = []
    category = guild.get_channel(c.get("category_id") or 0)
    if category is None:
        category = await guild.create_category(CATEGORY_NAME, reason="Live numbers")
        c["category_id"] = category.id
        made.append(f"the category {CATEGORY_NAME}")
    names = counter_names({})
    for key in COUNTER_KEYS:
        if guild.get_channel(c["counter_ids"].get(key) or 0) is None:
            channel = await guild.create_voice_channel(
                names[key], category=category, overwrites=counter_overwrites(guild), reason="Live numbers")
            c["counter_ids"][key] = channel.id
            made.append(f"the counter for {key}")
    for setting, name, topic in TEXT_CHANNELS:
        if guild.get_channel(c.get(setting) or 0) is None:
            channel = await guild.create_text_channel(
                name, category=category, topic=topic,
                overwrites=set_roles.channel_overwrites(guild), reason="Live numbers")
            c[setting] = channel.id
            made.append(f"#{name}")
    save_data(data)
    if made:
        botlog.decision("live", f"made in {guild.name}: " + ", ".join(made))
    return made


# ---------------------------------------------------------------------------
# The cog
# ---------------------------------------------------------------------------

# The part for live numbers: counters in channel names, the "enough players
# searching" ping, and a picture of when people play.
class LiveInfo(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._tick = 0
        # channel id -> times (time.monotonic) of our recent renames, so we
        # rename the moment a number changes but never past Discord's limit
        # (discord.py would otherwise sit and wait for minutes).
        self._renamed_at: dict[int, list[float]] = {}

    def _rename_allowed(self, channel_id: int, now: float) -> bool:
        recent = [t for t in self._renamed_at.get(channel_id, []) if now - t < RENAME_WINDOW_SECONDS]
        self._renamed_at[channel_id] = recent
        return len(recent) < RENAMES_PER_WINDOW

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    def _guild(self):
        """The server the live channels are in (or the only server)."""
        c = conf()
        for guild in self.bot.guilds:
            if guild.get_channel(c.get("category_id") or 0) is not None:
                return guild
        role_id = data["verification"]["config"].get("verified_role_id")
        for guild in self.bot.guilds:
            if role_id and guild.get_role(role_id) is not None:
                return guild
        return self.bot.guilds[0] if len(self.bot.guilds) == 1 else None

    async def cog_load(self):
        self.counters.start()
        self.minute.start()
        self.regions.start()

    async def cog_unload(self):
        self.counters.cancel()
        self.minute.cancel()
        self.regions.cancel()
        if self._session is not None and not self._session.closed:
            await self._session.close()
        await host_feed.close()

    @commands.Cog.listener()
    async def on_ready(self):
        c = conf()
        if c.get("auto_made"):
            return
        guild = self._guild()
        if guild is None or not data["verification"]["config"].get("verified_role_id"):
            botlog.event("Live: the channels were not made yet because verification is not set up. "
                         "Run /cs live setup once it is.")
            return
        c["auto_made"] = True
        save_data(data)
        try:
            await make_everything(guild)
        except discord.HTTPException as error:
            botlog.problem("Live: could not make the live channels (the bot needs Manage Channels). "
                           "Run /cs live setup after fixing it", error)

    # ---- counters -----------------------------------------------------------

    # Renames the counter channels. Discord allows only a few renames in ten
    # minutes, so it only does it when a number changed.
    async def update_counters(self, guild, feed: dict) -> int:
        if not feed_is_fresh(feed):
            return 0
        names = counter_names(feed.get("now") or {})
        renamed = 0
        for key in COUNTER_KEYS:
            channel = guild.get_channel(conf()["counter_ids"].get(key) or 0)
            if channel is None or channel.name == names[key]:
                continue
            now = time.monotonic()
            if not self._rename_allowed(channel.id, now):
                continue  # used both renames in the last ten minutes; try again next check
            self._renamed_at[channel.id].append(now)
            try:
                await asyncio.wait_for(channel.edit(name=names[key], reason="Live numbers"),
                                       timeout=RENAME_WAIT_LIMIT)
                renamed += 1
            except asyncio.TimeoutError:
                # Discord made us wait (usually just after a bot restart, when we
                # don't know about renames made before it). Treat this channel as
                # used up for the next ten minutes and move on.
                self._renamed_at[channel.id].append(now)
            except discord.HTTPException as error:
                botlog.swallowed(f"live: renaming the {key} counter", error)
        return renamed

    @tasks.loop(seconds=COUNTER_CHECK_SECONDS)
    async def counters(self):
        try:
            guild = self._guild()
            if guild is None or not conf()["counter_ids"]:
                return
            feed = await host_feed.get_feed()
            if feed is not None:
                await self.update_counters(guild, feed)
        except Exception as error:  # noqa: BLE001
            botlog.problem("Live: the counters failed", error)

    @counters.before_loop
    async def before_counters(self):
        await self.bot.wait_until_ready()

    # ---- the once-a-minute jobs ---------------------------------------------

    @tasks.loop(seconds=60)
    async def minute(self):
        self._tick += 1
        guild = self._guild()
        if guild is None:
            return
        for name, job in (("update check", self.check_update), ("match ping", self.check_pugs),
                          ("daily info", self.check_daily), ("when to play", self.check_graph)):
            if name == "update check" and self._tick % 2:
                continue
            try:
                await job(guild)
            except Exception as error:  # noqa: BLE001
                botlog.problem(f"Live: the {name} failed", error)

    @minute.before_loop
    async def before_minute(self):
        await self.bot.wait_until_ready()

    async def fetch_version(self) -> str | None:
        if not UPDATE_CONFIG_URL:
            return None
        try:
            # The time on the end stops any cache in between answering with an old copy.
            async with self._http().get(UPDATE_CONFIG_URL, params={"t": str(int(time.time()))}) as response:
                if response.status != 200:
                    return None
                return read_version(await response.json(content_type=None))
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("live: reading the update server", error)
            return None

    async def check_update(self, guild, announce: bool = True) -> str | None:
        """Returns the new version when one was announced."""
        version = await self.fetch_version()
        if version is None:
            return None
        c = conf()
        known = c.get("last_version")
        if known == version:
            return None
        if known is None:
            c["last_version"] = version
            save_data(data)
            botlog.decision("live", f"update watch started; the version out now is {version} (no ping for it)")
            return None
        botlog.decision("live", f"new version published: {known} -> {version}")
        channel = updates_channel(guild)
        if channel is None or not announce:
            c["last_version"] = version
            save_data(data)
            botlog.event("Live: a new version is out but there is no updates channel to post in. "
                         "Pick one with /cs live updates.")
            return version
        # Posted first and remembered after, so a post Discord refuses is
        # tried again two minutes later instead of being lost.
        await channel.send(update_text(version, set_roles.ping_for(guild, "updates")),
                           allowed_mentions=set_roles.allowed(guild, "updates"))
        c["last_version"] = version
        save_data(data)
        return version

    # Pings when enough players are searching at the same time.
    async def check_pugs(self, guild) -> bool:
        c = conf()
        channel = alerts_channel(guild)
        if channel is None or set_roles.role_for(guild, "pugs") is None:
            return False
        if time.time() - float(c.get("pug_last_ping") or 0) < int(c.get("pug_gap_minutes") or 45) * 60:
            return False
        feed = await host_feed.get_feed()
        if feed is None or not feed_is_fresh(feed):
            return False
        searching = int((feed.get("now") or {}).get("searching") or 0)
        if searching < int(c.get("pug_min_searching") or 6):
            return False
        c["pug_last_ping"] = time.time()
        save_data(data)
        await channel.send(pug_text(searching, set_roles.ping_for(guild, "pugs")),
                           allowed_mentions=set_roles.allowed(guild, "pugs"))
        botlog.decision("live", f"match ping sent: {searching} players searching")
        return True

    async def check_daily(self, guild, force: bool = False) -> bool:
        c = conf()
        wall = uk_now()
        today = wall.date().isoformat()
        if not force and (wall.hour < DAILY_HOUR_UK or c.get("daily_posted_for") == today):
            return False
        channel = guild.get_channel(c.get("daily_channel_id") or 0)
        if channel is None:
            return False
        feed = await host_feed.get_feed(fresh=force)
        yesterday = (feed or {}).get("yesterday")
        if not isinstance(yesterday, dict):
            return False
        await channel.send(daily_text(yesterday), allowed_mentions=discord.AllowedMentions.none())
        c["daily_posted_for"] = today
        save_data(data)
        return True

    # Posts the weekly picture of when people play.
    async def check_graph(self, guild, force: bool = False) -> bool:
        c = conf()
        channel = guild.get_channel(c.get("graph_channel_id") or 0)
        if channel is None:
            return False
        year, week, _day = uk_now().isocalendar()
        this_week = f"{year}-W{week:02d}"
        if not force and c.get("graph_posted_week") == this_week:
            return False
        feed = await host_feed.get_feed(fresh=force)
        grid = (feed or {}).get("hoursMondayFirstUk")
        if not when_to_play_card.has_numbers(grid):
            return False
        picture = await asyncio.get_running_loop().run_in_executor(None, when_to_play_card.render, grid)
        old = c.get("graph_message_id")
        if old:
            try:
                await channel.get_partial_message(old).delete()
            except discord.HTTPException as error:
                botlog.swallowed("live: removing last week's picture", error)
        message = await channel.send(
            graph_text(grid), file=discord.File(io.BytesIO(picture), filename="when-to-play.png"),
            allowed_mentions=discord.AllowedMentions.none())
        c["graph_message_id"] = message.id
        c["graph_posted_week"] = this_week
        save_data(data)
        botlog.decision("live", "posted the when-to-play picture")
        return True

    # ---- region roles --------------------------------------------------------

    @tasks.loop(minutes=REGION_MINUTES)
    async def regions(self):
        try:
            guild = self._guild()
            if guild is None or not host_feed.configured():
                return
            feed = await host_feed.get_feed()
            if feed is not None:
                await sync_regions(guild, feed)
        except Exception as error:  # noqa: BLE001
            botlog.problem("Live: the region roles failed", error)

    @regions.before_loop
    async def before_regions(self):
        await self.bot.wait_until_ready()

    # ---- commands -----------------------------------------------------------

    @live_group.command(name="setup", description="Make the live counters and channels")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            made = await make_everything(interaction.guild)
            conf()["auto_made"] = True
            save_data(data)
        except discord.HTTPException as error:
            botlog.problem("Live: setup failed", error)
            await interaction.followup.send("Discord refused. The bot needs Manage Channels.", ephemeral=True)
            return
        text = ("Made: " + ", ".join(made) + ".") if made else "Everything was already there."
        if not host_feed.configured():
            text += ("\nSTATS_TOKEN is not in the bot's .env yet, so the numbers will stay at zero. "
                     "The token is in csgo_project_stats.cfg next to the host.")
        await interaction.followup.send(text + "\nDrag the category to where you want it.", ephemeral=True)

    # Command: is the host answering, and when was the last ping.
    @live_group.command(name="status", description="What is set up and working")
    @staff_check()
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        c = conf()
        feed = await host_feed.get_feed(fresh=True)
        lines = []
        if feed is None:
            lines.append(f"\U0001F534 The host feed is not working: {host_feed.last_problem}.")
        else:
            now_block = feed.get("now") or {}
            fresh = "" if feed_is_fresh(feed) else " (these numbers are old: the host has not counted a minute lately)"
            lines.append(f"\U0001F7E2 Host feed working{fresh}. Online {now_block.get('online', 0)}, "
                         f"searching {now_block.get('searching', 0)}, servers in use "
                         f"{now_block.get('serversBusy', 0)} of {now_block.get('serversTotal', 0)}.")
        counters = [guild.get_channel(c["counter_ids"].get(key) or 0) for key in COUNTER_KEYS]
        lines.append("Counters: " + ("all three are there" if all(counters) else "missing, run `/cs live setup`"))
        for setting, name, _topic in TEXT_CHANNELS:
            channel = guild.get_channel(c.get(setting) or 0)
            lines.append(f"#{name}: " + (channel.mention if channel else "missing, run `/cs live setup`"))
        channel = updates_channel(guild)
        lines.append("Update pings go to: " + (channel.mention if channel else "nowhere yet, pick with `/cs live updates`")
                     + f". Version the bot knows: {c.get('last_version') or 'none yet'}.")
        lines.append(f"Match ping: when {c['pug_min_searching']} or more are searching, at most every "
                     f"{c['pug_gap_minutes']} minutes.")
        lines.append(f"Region roles given by the bot: {len(c['region_granted'])}.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @live_group.command(name="refresh", description="Update the counters and picture now")
    @staff_check()
    async def refresh(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        feed = await host_feed.get_feed(fresh=True)
        if feed is None:
            await interaction.followup.send(f"Could not read the host: {host_feed.last_problem}.", ephemeral=True)
            return
        renamed = await self.update_counters(guild, feed)
        picture = await self.check_graph(guild, force=True)
        regions = await sync_regions(guild, feed)
        await interaction.followup.send(
            f"Counters renamed: {renamed}. Picture posted: {'yes' if picture else 'no'}. "
            f"Region roles changed: {regions}.", ephemeral=True)

    @live_group.command(name="daily", description="Daily info post and channel")
    @staff_check()
    async def daily(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if channel is not None:
            conf()["daily_channel_id"] = channel.id
            save_data(data)
        posted = await self.check_daily(interaction.guild, force=True)
        await interaction.followup.send(
            "Posted." if posted else
            f"Could not post. {host_feed.last_problem or 'Run `/cs live setup` first so there is a channel.'}",
            ephemeral=True)

    @live_group.command(name="updates", description="Channel for update pings")
    @staff_check()
    async def updates(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        c = conf()
        if channel is not None:
            c["updates_channel_id"] = channel.id
            save_data(data)
        live = await self.fetch_version()
        where = updates_channel(interaction.guild)
        await interaction.followup.send(
            f"Update pings go to {where.mention if where else 'nowhere yet (pick a channel)'}.\n"
            f"Version on the update server right now: {live or 'could not read it'}.\n"
            f"Version the bot last saw: {c.get('last_version') or 'none yet'}.\n"
            "When the manifest builder finishes a release with a new version number, the bot posts within "
            "two minutes.", ephemeral=True)

    @live_group.command(name="pugs", description="Match ping: players needed and gap")
    @staff_check()
    async def pugs(self, interaction: discord.Interaction,
                   searching: app_commands.Range[int, 2, 10] = None,
                   gap_minutes: app_commands.Range[int, 10, 720] = None):
        c = conf()
        if searching is not None:
            c["pug_min_searching"] = searching
        if gap_minutes is not None:
            c["pug_gap_minutes"] = gap_minutes
        save_data(data)
        await interaction.response.send_message(
            f"A match ping is sent when {c['pug_min_searching']} or more players are searching, "
            f"at most once every {c['pug_gap_minutes']} minutes.", ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = LiveInfo(bot)
    await bot.add_cog(cog)
    # /cs live feedback lives in cogs/feedback.py and is bound to that cog
    # there (2 Nov 2026), so only this file's own commands are bound here.
    for command in live_group.walk_commands():
        if command.callback.__qualname__.startswith("LiveInfo."):
            command.binding = cog
