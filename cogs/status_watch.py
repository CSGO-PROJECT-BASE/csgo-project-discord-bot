"""
Status watch: tells a private channel when something goes down, and says good
morning at 9.

Every minute the bot checks, from outside the VPS:

  * the host, by asking its /health page;
  * the website, by loading its front page;
  * each game server, first with the normal Source server query over UDP and,
    if that gets no answer, by opening a TCP connection to the same port (the
    remote console listens there). Either answer counts as "up". The UDP query
    alone is not trusted because on this build it has been seen to time out on
    a perfectly healthy server.

And by asking (24 December 2026), once they can say:

  * the host, GET /v1/bot/health ("health_look" in its features): does the
    database answer, and the age and size of the newest finished backup;
  * the website, GET /healthz/data: can it reach its database API.

Down 3 checks in a row (game servers 5, they restart every 6 hours) gives one
message, and one when it is back. Pings only from 8am to 10pm UK (the owner, 24 Dec
2026). In the night the message is posted silently; what is still down at 8am gets
one ping then. A check that can't be done is "not checked", never "all well".

At 9am UK the channel gets one short message: all well, or what needs a look. It
never waits for the host. After it comes the summary of yesterday: peak players,
installs finished, first matches, time spent searching and the typical wait.
That needs STATS_TOKEN (below); without it the summary is simply skipped.

It only looks. It restarts, changes and deletes nothing. No addresses, player
names or Steam ids in any message. Rules and words are in status_rules.py.

Commands. Only administrators may change something (24 Dec 2026):
  /cs status now       check everything right now and show the result (all staff)
  /cs status channel   pick the private channel messages go to
  /cs status servers   the 8 game servers in order, "1.2.3.4:27015, 1.2.3.4:27016"
  /cs status ping      who is pinged (nobody picked: the owner of the server)
  /cs status hours     the ping hours, UK time
  /cs status quiet     no messages for a while, for planned work
  /cs status daily     show yesterday's numbers (all staff), or pick their channel
  /cs status test      post a test message

Settings live in data.json under "status_watch". Optional .env values:
  STATUS_BACKEND_URL   defaults to ELO_API_BASE (the same VPS the profiles use)
  STATUS_WEBSITE_URL   defaults to https://www.example.com
  STATS_TOKEN          the token in csgo_project_stats.cfg next to the host
"""
from __future__ import annotations

import asyncio
import copy
import datetime
import os
import time
from typing import Optional, Union

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
import host_api
from cogs import disk_warning
from cogs import status_rules as rules
from storage import data, save_data
from shared import cs, staff_check

CHECK_EVERY_SECONDS = 60
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)
UDP_TIMEOUT_SECONDS = 3.0
TCP_TIMEOUT_SECONDS = 4.0

BACKEND_URL = os.getenv(
    "STATUS_BACKEND_URL",
    os.getenv("ELO_API_BASE", "http://127.0.0.1:3100"),
).rstrip("/")
WEBSITE_URL = os.getenv("STATUS_WEBSITE_URL", "https://www.example.com").rstrip("/")
STATS_TOKEN = os.getenv("STATS_TOKEN", "").strip()
DAILY_HOUR_UK = 9


def uk_now() -> datetime.datetime:
    """The current time in the UK, with or without time zone data installed."""
    return rules.uk_at(time.time())


def admin_check():
    """Only administrators may change the watcher (24 Dec 2026). Staff may still look."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "guild_permissions", None) and interaction.user.guild_permissions.administrator:
            return True
        raise app_commands.CheckFailure(
            "Only administrators can change this one. You can still see how everything is doing with `/cs status now`.")
    return app_commands.check(predicate)


status_group = app_commands.Group(
    name="status", description="Outage alerts", parent=cs
)


# The settings of this part, with new ones filled in.
def _settings() -> dict:
    section = data.setdefault("status_watch", {})
    section.setdefault("channel_id", None)
    section.setdefault("game_servers", [])
    section.pop("down_since", None)          # the watcher from before 24 Dec 2026
    section.pop("alerted", None)
    # What is down now (see status_rules.py), and what broke and mended
    # without a ping since the last 9am message.
    section.setdefault("outages", {})
    section.setdefault("mended", [])
    section.setdefault("ping_from", rules.PING_FROM_HOUR)
    section.setdefault("ping_to", rules.PING_TO_HOUR)
    section.setdefault("ping_who", None)     # {"kind": "user" or "role", "id": n}; None = the server's owner
    section.setdefault("quiet_until", 0)
    section.setdefault("morning_posted_for", None)
    # Where the 9am summary goes (None = the alert channel), and the UK date it
    # was last posted for, so a restart at 9:30 does not post it twice.
    section.setdefault("daily_channel_id", None)
    section.setdefault("daily_posted_for", None)
    return section


# ---------------------------------------------------------------------------
# Checks. Each returns (is_up, short plain-English detail). is_up is None when
# it could not be checked. A detail never holds an address.
# ---------------------------------------------------------------------------

# Asks one web address and says whether it answered well.
async def check_http(session: aiohttp.ClientSession, url: str, want_ok_json: bool) -> tuple[bool | None, str]:
    try:
        async with session.get(url, allow_redirects=True) as response:
            if response.status in (403, 429):
                return None, "it refused the bot's question"   # says nothing about players
            if response.status >= 400:
                return False, f"answered with error {response.status}"
            if want_ok_json:
                if response.status != 200:
                    return False, f"answered with status {response.status}"
                try:
                    body = await response.json(content_type=None)
                except Exception:
                    return False, "answered, but not with the health page"
                if not isinstance(body, dict) or body.get("ok") is not True:
                    return False, "health page did not say ok"
            return True, "answers"
    except asyncio.TimeoutError:
        return False, "no answer within 10 seconds"
    except aiohttp.ClientError as error:
        return False, f"could not connect ({error.__class__.__name__})"


class _A2SProtocol(asyncio.DatagramProtocol):
    def __init__(self):
        self.replies: asyncio.Queue = asyncio.Queue()

    def datagram_received(self, payload, addr):
        self.replies.put_nowait(payload)


A2S_INFO = b"\xff\xff\xff\xffTSource Engine Query\x00"


async def a2s_info(host: str, port: int) -> str | None:
    """The server's name from a Source A2S_INFO query, or None if it did not answer.

    Handles the challenge step newer servers require: the first reply may be an
    'A' packet carrying a number that must be sent back on the request."""
    loop = asyncio.get_running_loop()
    try:
        transport, protocol = await loop.create_datagram_endpoint(
            _A2SProtocol, remote_addr=(host, port)
        )
    except OSError:
        return None
    try:
        request = A2S_INFO
        for _ in range(2):
            transport.sendto(request)
            try:
                reply = await asyncio.wait_for(protocol.replies.get(), UDP_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                return None
            if len(reply) >= 9 and reply[4:5] == b"A":
                request = A2S_INFO + reply[5:9]
                continue
            if len(reply) >= 6 and reply[4:5] == b"I":
                # header(4) 'I'(1) protocol(1) then the name, null terminated
                name_end = reply.find(b"\x00", 6)
                return reply[6:name_end].decode("utf-8", "replace") if name_end > 6 else "server"
            return None
        return None
    finally:
        transport.close()


async def tcp_open(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TCP_TIMEOUT_SECONDS)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return True


def _split_address(address: str) -> tuple[str, int] | None:
    address = address.strip()
    if ":" not in address:
        return None
    host, _, port_text = address.rpartition(":")
    try:
        port = int(port_text)
    except ValueError:
        return None
    if not host or not (0 < port < 65536):
        return None
    return host, port


async def check_game_server(address: str) -> tuple[bool, str]:
    parts = _split_address(address)
    if parts is None:
        return False, "its address on the list is not right"
    host, port = parts
    name = await a2s_info(host, port)
    if name is not None:
        return True, "answers"
    if await tcp_open(host, port):
        return True, "remote console port is open"
    return False, "no answer on UDP or TCP"


async def check_website_data(session: aiohttp.ClientSession) -> tuple[bool | None, str]:
    """GET /healthz/data on the website: {"ok": true, "data": true or false}. An older website has no such page."""
    try:
        async with session.get(WEBSITE_URL + "/healthz/data") as response:
            if response.status != 200:
                return None, "this website can't say yet"
            body = await response.json(content_type=None)
    except Exception:  # noqa: BLE001 - whether the website is up is another check
        return None, "the website gave no clear answer"
    said = body.get("data") if isinstance(body, dict) else None
    if not isinstance(said, bool):
        return None, "the website gave no clear answer"
    return said, "answers" if said else "doesn't answer"


async def ask_host(feature: str, path: str) -> tuple[dict | None, str]:
    """An answer only a newer host has: (answer, "") or (None, why not)."""
    if not host_api.configured():
        return None, "the bot isn't set up to ask the host"
    can = await host_api.has(feature)
    if can is None:
        return None, "the host gave no clear answer"
    if not can:
        return None, "this host can't say yet"
    ok, answer, _problem = await host_api.call("GET", path, quiet=True)
    return (answer, "") if ok else (None, "the host gave no clear answer")


# Does every check once: website, host, game servers.
async def run_all_checks(session: aiohttp.ClientSession) -> dict[str, tuple[bool | None, str]]:
    jobs = {
        "host": check_http(session, BACKEND_URL + "/health", want_ok_json=True),
        "website": check_http(session, WEBSITE_URL, want_ok_json=False),
    }
    for number, address in enumerate(_settings()["game_servers"], 1):
        jobs[f"server {number}"] = check_game_server(address)
    answers = await asyncio.gather(*jobs.values(), return_exceptions=True)
    out = {}
    for name, result in zip(jobs, answers):
        # A fault in the check itself says nothing about the thing it checks.
        out[name] = (None, "the check itself went wrong") if isinstance(result, BaseException) else result

    # What only the host or the website can say. With the host down these are
    # not checked: one thing broken must not look like four.
    if out["host"][0] is not True:
        for name in ("database", "backup", "website_data"):
            out[name] = (None, "the host has to be up for this")
        return out
    answer, why = await ask_host("health_look", "health")
    if answer is None:
        out["database"] = out["backup"] = (None, why)
    else:
        out.update(rules.read_health(answer, time.time()))
    if out["website"][0] is not True:
        out["website_data"] = (None, "the website has to be up for this")
    elif out["database"][0] is False:
        out["website_data"] = (None, "the database has to be up for this")
    else:
        out["website_data"] = await check_website_data(session)
    return out


async def check_disk() -> tuple[bool | None, str]:
    """Free space on the VPS, for the 9am message. The warnings themselves are disk_warning.py's."""
    answer, why = await ask_host("disk_space", "disk")
    if answer is None:
        return None, why
    drive = disk_warning.drive_from(answer)
    if drive is None:
        return None, "the host gave no clear answer"
    free = drive["free"] / disk_warning.GB
    return free >= disk_warning.LOW_GB, f"{free:.0f} GB free on the VPS"


# The part that watches whether everything is up and tells the staff.
class StatusWatch(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._counters: dict = {}

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
        return self._session

    async def cog_load(self):
        self.watch.start()
        self.daily.start()

    async def cog_unload(self):
        self.watch.cancel()
        self.daily.cancel()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    def _who(self, channel) -> tuple[str, discord.AllowedMentions]:
        """The mention to put in front, and leave for exactly that one mention."""
        who = _settings().get("ping_who")
        if who and who.get("kind") == "role":
            return f"<@&{who['id']}>", discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(int(who["id"]))])
        user_id = who["id"] if who else getattr(channel.guild, "owner_id", None)
        if not user_id:
            return "", discord.AllowedMentions.none()
        return f"<@{user_id}>", discord.AllowedMentions(
            everyone=False, users=[discord.Object(int(user_id))], roles=False)

    async def _post(self, text: str, ping: bool = False, silent: bool = False) -> bool:
        channel_id = _settings().get("channel_id")
        channel = self.bot.get_channel(int(channel_id)) if channel_id else None
        if channel is None:
            return False
        allowed = discord.AllowedMentions.none()
        if ping:
            mention, allowed = self._who(channel)
            text = f"{mention} {text}".strip()
        try:
            await channel.send(text, allowed_mentions=allowed, silent=silent)
            return True
        except discord.HTTPException:
            return False

    @staticmethod
    def _ping_time() -> bool:
        settings = _settings()
        return rules.ping_hours(uk_now().hour, settings["ping_from"], settings["ping_to"])

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def watch(self):
        # A crash inside one pass must not stop the watch for good, so the
        # whole pass is guarded and the loop simply tries again next minute.
        try:
            await self._watch_once()
        except Exception as error:  # noqa: BLE001
            print(f"Status watch pass failed: {error!r}")

    async def _watch_once(self):
        settings = _settings()
        if not settings.get("channel_id"):
            return  # nowhere to say anything yet
        results = await run_all_checks(self._http())
        before = copy.deepcopy((settings["outages"], settings["mended"]))
        try:
            await self._tell(settings, results, time.time())
        finally:
            if before != (settings["outages"], settings["mended"]):
                save_data(data)

    # Sends the message that something went down or came back.
    async def _tell(self, settings: dict, results: dict, now: float):
        outages, mended = settings["outages"], settings["mended"]
        rules.count(outages, self._counters, mended, results, now)
        if now < settings["quiet_until"]:
            return  # still counted: what is down when the quiet time ends is told then
        day = self._ping_time()
        # While a message is on its way an administrator can change the server list,
        # so afterwards only entries that are still the same ones are marked.
        new = {k: outages[k] for k in rules.new_ones(outages, results)}
        back = {k: outages[k] for k in rules.back_ones(outages)}
        # Marked only once it has really been posted (7 Oct 2026): when Discord
        # refuses the message it is tried again a minute later.
        if (new or back) and await self._post(
                rules.alert_text(list(new), list(back), outages, results, now), ping=bool(new) and day, silent=not day):
            for item in new.values():
                item["told"], item["pinged"] = True, day
            for key, item in back.items():
                if not item["pinged"]:
                    rules.remember_mended(mended, key, item)
                if outages.get(key) is item:
                    del outages[key]
        owed = {k: outages[k] for k in rules.ping_owed(outages, results)} if day else {}
        if owed and await self._post(rules.still_text(list(owed), outages, results, now), ping=True):
            for item in owed.values():
                item["pinged"] = True

    @watch.before_loop
    async def before_watch(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # The 9am messages: is all well, then yesterday's numbers

    async def _morning(self):
        settings = _settings()
        now = uk_now()
        today = now.date().isoformat()
        if now.hour < DAILY_HOUR_UK or settings["morning_posted_for"] == today or not settings.get("channel_id"):
            return
        results = await run_all_checks(self._http())
        disk = await check_disk() if results["host"][0] else (None, "the host has to be up for this")
        late = now.hour > DAILY_HOUR_UK and settings["morning_posted_for"] is not None
        said = len(settings["mended"])
        text = rules.morning_text(results, disk, settings["outages"], settings["mended"], time.time(), late)
        if await self._post(text, silent=not self._ping_time()):
            settings["morning_posted_for"] = today
            del settings["mended"][:said]        # in place: the minute check may be adding one
            save_data(data)

    async def fetch_summary(self) -> dict | None:
        if not STATS_TOKEN:
            return None
        try:
            async with self._http().get(BACKEND_URL + "/v1/stats/summary", params={"token": STATS_TOKEN}) as response:
                if response.status != 200:
                    return None
                body = await response.json(content_type=None)
                return body if isinstance(body, dict) and body.get("ok") else None
        except Exception:
            return None

    @staticmethod
    def summary_text(s: dict) -> str:
        wait = int(s.get("medianWaitSeconds") or 0)
        wait_text = f"{wait} seconds" if wait < 90 else f"{round(wait / 60)} minutes"
        lines = [
            "📊 **Yesterday in CS:GO Project**",
            f"Peak players online: **{s.get('peakOnline', 0)}**",
        ]
        if "uniquePlayers" in s:
            lines.append(f"Different players online: **{s.get('uniquePlayers', 0)}**")
        lines += [
            f"New installs finished: **{s.get('installsFinished', 0)}**, first matches played: **{s.get('firstMatches', 0)}**",
            f"Time spent searching rather than playing: **{round(float(s.get('searchingPercent') or 0))}%**",
            f"Typical wait for a match: **{wait_text}**",
        ]
        full = int(s.get("fullServerMinutes") or 0)
        if full:
            lines.append(f"Every server was in use for **{full} minutes**.")
        return "\n".join(lines)

    @tasks.loop(minutes=5)
    async def daily(self):
        # The first message never waits for the host or for the numbers.
        try:
            await self._morning()
        except Exception as error:  # noqa: BLE001
            botlog.problem("The 9am status message failed; trying again in 5 minutes", error)
        try:
            settings = _settings()
            now = uk_now()
            today = now.date().isoformat()
            if now.hour < DAILY_HOUR_UK or settings.get("daily_posted_for") == today:
                return
            summary = await self.fetch_summary()
            if summary is None:
                return  # no token, or the backend is down: the status alerts cover that
            channel_id = settings.get("daily_channel_id") or settings.get("channel_id")
            channel = self.bot.get_channel(int(channel_id)) if channel_id else None
            if channel is None:
                return
            await channel.send(self.summary_text(summary))
            settings["daily_posted_for"] = today
            save_data(data)
        except Exception as error:  # noqa: BLE001
            print(f"Daily summary failed: {error!r}")

    @daily.before_loop
    async def before_daily(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Commands

    @status_group.command(name="channel", description="Alert channel")
    @admin_check()
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        _settings()["channel_id"] = channel.id
        save_data(data)
        await interaction.response.send_message(
            f"Status alerts will go to {channel.mention}. Use `/cs status test` to check it works.", ephemeral=True
        )

    # Command: sets the list of game servers to watch.
    @status_group.command(name="servers", description="ip:port list")
    @admin_check()
    async def servers(self, interaction: discord.Interaction, addresses: str):
        items = [a.strip() for a in addresses.replace(";", ",").split(",") if a.strip()]
        bad = [a for a in items if _split_address(a) is None]
        if bad:
            await interaction.response.send_message(
                f"{len(bad)} of these are not in ip:port form. Nothing was changed.", ephemeral=True
            )
            return
        _settings()["game_servers"] = items
        # Another list means other numbers: forget what was counted for the old ones.
        for store in (_settings()["outages"], self._counters):
            for key in [k for k in store if rules.is_server(k)]:
                del store[key]
        save_data(data)
        await interaction.response.send_message(
            f"Watching {len(items)} game server{'s' if len(items) != 1 else ''}, numbered in the order you gave them."
            + ("" if len(items) == rules.EXPECTED_SERVERS else
               f" There are {rules.EXPECTED_SERVERS}: the others will be called \"not checked\"."),
            ephemeral=True,
        )

    @status_group.command(name="now", description="Check now")
    @staff_check()
    async def now(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        results = await run_all_checks(self._http())
        if interaction.user.guild_permissions.administrator:
            results["disk"] = await check_disk()
        else:
            results.pop("backup", None)          # disk and backups are for the private channel
        labels = {**rules.NAMES, "disk": "disk space"}
        state = {True: "fine", False: "**needs a look**", None: "not checked"}
        lines = [f"{rules.capital(labels.get(name, 'game ' + name))}: {state[up]}, {detail}"
                 for name, (up, detail) in results.items()]
        if not _settings()["game_servers"]:
            lines.append("No game servers set yet. Add them with `/cs status servers`.")
        if not _settings().get("channel_id"):
            lines.append("No alert channel set yet. Pick one with `/cs status channel`.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @status_group.command(name="daily", description="Yesterday")
    @staff_check()
    async def daily_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if channel is not None and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "Only administrators can change the channel. Leave it empty to see the numbers.", ephemeral=True)
            return
        if channel is not None:
            _settings()["daily_channel_id"] = channel.id
            save_data(data)
        await interaction.response.defer(ephemeral=True, thinking=True)
        summary = await self.fetch_summary()
        where = channel.mention if channel is not None else "the status channel"
        if summary is None:
            await interaction.followup.send(
                "Could not read the numbers. Put STATS_TOKEN in the bot's .env (the token is in "
                "csgo_project_stats.cfg next to the host) and restart the bot.", ephemeral=True)
            return
        await interaction.followup.send(f"The summary will post at 9am UK time in {where}. Here is today's:\n\n"
                                        + self.summary_text(summary), ephemeral=True)

    @status_group.command(name="test", description="Test alert")
    @admin_check()
    async def test(self, interaction: discord.Interaction):
        ok = await self._post("Test message. If you can read this, the status watch can post here.")
        await interaction.response.send_message(
            "Test alert sent." if ok else "Could not post. Set the channel with `/cs status channel` first, "
            "and check the bot can send messages there.",
            ephemeral=True,
        )

    @status_group.command(name="ping", description="Who to ping")
    @app_commands.describe(who="Empty: the owner")
    @admin_check()
    async def ping(self, interaction: discord.Interaction, who: Optional[Union[discord.Member, discord.Role]] = None):
        if isinstance(who, discord.Role) and who.is_default():
            await interaction.response.send_message("Not everyone, please. Pick a role or a person.", ephemeral=True)
            return
        _settings()["ping_who"] = None if who is None else {
            "kind": "role" if isinstance(who, discord.Role) else "user", "id": who.id}
        save_data(data)
        name = who.mention if who is not None else "the owner of this server"
        warning = ""
        if isinstance(who, discord.Role) and not who.mentionable:
            channel = self.bot.get_channel(int(_settings()["channel_id"])) if _settings().get("channel_id") else None
            if channel is None or not channel.permissions_for(channel.guild.me).mention_everyone:
                warning = (" That role can't be mentioned by everyone, so the ping may not arrive. "
                           "Allow mentions in the role's settings.")
        await interaction.response.send_message(
            f"When something breaks I'll ping {name}.{warning}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @status_group.command(name="hours", description="Ping hours, UK")
    @app_commands.describe(start="First hour", end="Hour it stops")
    @admin_check()
    async def hours(self, interaction: discord.Interaction,
                    start: app_commands.Range[int, 0, 23], end: app_commands.Range[int, 0, 23]):
        if start == end:
            await interaction.response.send_message("Start and end can't be the same hour.", ephemeral=True)
            return
        _settings().update(ping_from=start, ping_to=end)
        save_data(data)
        await interaction.response.send_message(
            f"Pings from {start}:00 to {end}:00 UK time. Outside those hours I post without a ping.", ephemeral=True)

    @status_group.command(name="quiet", description="Pause alerts")
    @app_commands.describe(minutes="0 ends it")
    @admin_check()
    async def quiet(self, interaction: discord.Interaction, minutes: app_commands.Range[int, 0, 240]):
        until = time.time() + minutes * 60 if minutes else 0
        _settings()["quiet_until"] = int(until)
        save_data(data)
        await interaction.response.send_message(
            f"Quiet until {rules.uk_at(until):%H:%M} UK time. I keep checking, and what is still down then is told."
            if minutes else "No longer quiet.", ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = StatusWatch(bot)
    await bot.add_cog(cog)
    for command in status_group.walk_commands():
        command.binding = cog
