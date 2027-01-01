"""
CROSSBAN, THE SHARED BAN LIST (17 Oct 2026).

CrossBan (crossban.heapy.xyz) is a ban list many Discord servers add to. The
talking-to-the-site part is crossban_api.py; this file is the Discord side.

WHAT THE BOT DOES WITH IT
  1. Every ban in our server goes onto CrossBan: /cs mod ban, right-click
     bans in Discord, and bans by other bots. The reason and the moderator are
     read from Discord's audit log, and any Steam accounts we know for that
     person (their launcher link or their join application) are added too, so
     other servers can match them by Steam as well.
     NOT shared: hacked accounts caught by the trap channel (they are victims,
     not cheaters), and a /cs mod ban where staff set crossban to False.
  2. Unbanning someone in our server takes our ban off CrossBan again.
  3. If CrossBan cannot be reached, the add or removal is kept and tried
     again every 10 minutes, so no ban is lost.
  4. Everyone who applies to join is looked up (cogs/verification.py). A
     CrossBan ban sends them to a manual review, or turns them down if staff
     choose that with /cs crossban settings.
  5. Everyone who joins the server is looked up straight away, and staff get
     a note in the alert channel if they are on the list.
  6. /cs crossban check looks up everyone already in the server.

COMMANDS (/cs crossban)
  check     look up every member of the server (staff)
  lookup    look up one person by member, Discord ID or Steam link (staff)
  add       put a ban on CrossBan by hand, e.g. one from before this existed (staff)
  status    is it working, what is waiting to be sent (staff)
  settings  share bans on or off, check on join on or off, the alert channel,
            and what an application with a CrossBan ban gets (admin)

SETUP: CROSSBAN_API_TOKEN=<the server's token> in .env on the bot host. The
bot needs View Audit Log to read ban reasons.
"""
from __future__ import annotations

import asyncio
import io
import time
from datetime import datetime, timezone
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
import crossban_api as api
import shared
from shared import cs, staff_check
from storage import data, save_data, send_log

crossban_group = app_commands.Group(
    name="crossban", description="The shared ban list", parent=cs
)

RETRY_MINUTES = 10
GIVE_UP_AFTER_TRIES = 144          # a day of tries, then staff are told
AUDIT_LOG_WAIT_SECONDS = 1.5        # give Discord time to write the ban entry
AUDIT_LOG_FRESH_SECONDS = 120
SWEEP_AT_ONCE = 2                   # members looked up at the same time
SWEEP_PROGRESS_SECONDS = 5
SHARED_KEPT = 2000                  # how many shared bans are remembered
# The trap channel's ban reason starts like this (cogs/honeypot.py).
TRAP_REASON_START = "Posted in the trap channel"

COLOUR = discord.Color.from_rgb(0, 120, 255)   # CS:GO Project blue


def conf() -> dict:
    return data.setdefault("crossban", {})


def shared_bans() -> dict:
    return conf().setdefault("shared", {})


def unsent() -> list:
    return conf().setdefault("unsent", [])


def verify_action() -> str:
    """What an applicant with a CrossBan ban gets: "review" or "deny"."""
    return "deny" if conf().get("verify_action") == "deny" else "review"


def known_steam_ids(user_id) -> list:
    """Every Steam account the bot knows for this Discord account."""
    uid = str(user_id)
    found = []
    player = data.get("players", {}).get(uid) or {}
    record = data.get("verification", {}).get("records", {}).get(uid) or {}
    for value in (player.get("steam_id"), record.get("steam_id")):
        if value and str(value).isdigit() and str(value) not in found:
            found.append(str(value))
    return found


def alert_channel(guild):
    """Where CrossBan notes go: the chosen channel, else the verification
    review channel, else the moderation log."""
    for channel_id in (
        conf().get("alert_channel_id"),
        data.get("verification", {}).get("config", {}).get("review_channel_id"),
        data.get("config", {}).get("moderation_log_channel_id"),
    ):
        if channel_id:
            channel = guild.get_channel(channel_id)
            if channel is not None:
                return channel
    return None


def clean_reason(reason: str | None) -> str:
    text = (reason or "").strip()
    return text or "No reason given"


def bans_embed(title: str, user_text: str, bans: list, own_guild_id, colour=None) -> discord.Embed:
    e = discord.Embed(title=title, colour=colour or discord.Color.red(),
                      timestamp=datetime.now(timezone.utc))
    e.description = user_text
    lines = [api.describe(b, own_guild_id) for b in bans]
    text = ""
    for i, line in enumerate(lines):
        if len(text) + len(line) + 3 > 3800:
            text += f"\n...and {len(lines) - i} more"
            break
        text += f"\n- {line}"
    e.add_field(name=f"Banned in {len(bans)} place(s)", value=(text.strip() or "none")[:1024], inline=False)
    if len(text) > 1024:
        e.description = (user_text + "\n" + text)[:4000]
        e.remove_field(0)
    return e


# The part that shares bans with the CrossBan list and checks people who join.
class CrossBan(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._sweeping: set = set()

    async def cog_load(self):
        self.retry_unsent.start()

    async def cog_unload(self):
        self.retry_unsent.cancel()

    # ---- 1 and 2: share our bans, take them off on unban ------------------------

    async def _ban_details(self, guild, user) -> tuple:
        """(reason, moderator id) for a fresh ban, from the audit log."""
        await asyncio.sleep(AUDIT_LOG_WAIT_SECONDS)
        try:
            async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.ban):
                target = getattr(entry, "target", None)
                if getattr(target, "id", None) != user.id:
                    continue
                created = getattr(entry, "created_at", None)
                if created and (datetime.now(timezone.utc) - created).total_seconds() > AUDIT_LOG_FRESH_SECONDS:
                    break
                moderator = getattr(entry, "user", None)
                return entry.reason, getattr(moderator, "id", None)
        except discord.Forbidden as error:
            botlog.swallowed("crossban: reading the audit log (the bot needs View Audit Log)", error)
        except discord.HTTPException as error:
            botlog.swallowed("crossban: reading the audit log", error)
        return None, None

    # A member was banned here: passes it on, with the reason.
    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        note = shared.take_ban_note(user.id)
        if getattr(user, "bot", False):
            return
        if not api.is_set_up() or conf().get("share_bans", True) is False:
            return
        if note is not None and note.get("share") is False:
            botlog.decision("crossban", f"not sharing the ban of {botlog.who(user)}: staff chose not to")
            return

        if note is not None and note.get("reason"):
            # /cs mod ban told us the reason and who banned them.
            reason, moderator_id = note["reason"], note.get("moderator_id")
        else:
            # A right-click ban or another bot: Discord's audit log says.
            reason, moderator_id = await self._ban_details(guild, user)
        if str(reason or "").startswith(TRAP_REASON_START):
            botlog.decision("crossban", f"not sharing the ban of {botlog.who(user)}: hacked account (trap channel)")
            return

        item = {
            "action": "add",
            "guild_id": guild.id,
            "user_id": user.id,
            "name": str(user),
            "reason": clean_reason(reason),
            "moderator_id": moderator_id,
            "steam_ids": known_steam_ids(user.id),
            "tries": 0,
            "since": time.time(),
        }
        await self._send(guild, item)

    @commands.Cog.listener()
    async def on_member_unban(self, guild, user):
        uid = str(user.id)
        waiting = [i for i in unsent() if str(i.get("user_id")) == uid]
        if waiting:
            # Never sent, so nothing to take off: just forget it.
            for item in waiting:
                unsent().remove(item)
            save_data(data)
            if not any(i.get("action") == "add" for i in waiting) and uid not in shared_bans():
                return
        if uid not in shared_bans():
            return
        if not api.is_set_up():
            return
        await self._send(guild, {
            "action": "remove", "guild_id": guild.id, "user_id": user.id,
            "name": str(user), "tries": 0, "since": time.time(),
        })

    async def _send(self, guild, item: dict, *, retry: bool = False) -> str | None:
        """Send one add or removal. Returns what CrossBan said, or None if it
        has been kept to try again."""
        uid = str(item["user_id"])
        try:
            if item["action"] == "add":
                result = await api.add_ban(
                    item["user_id"], reason=item.get("reason"),
                    moderator_id=item.get("moderator_id"), steam_ids=item.get("steam_ids") or (),
                )
            else:
                result = await api.remove_ban(item["user_id"])
        except api.CrossbanError as error:
            # A bad token or a block will not fix itself, but the ban is still
            # kept, so it goes up once the token is put right.
            item["tries"] = item.get("tries", 0) + 1
            item["last_error"] = api.explain(error)
            if not retry:
                unsent().append(item)
                save_data(data)
                botlog.problem(f"CrossBan: could not {item['action']} {item.get('name')} ({uid}); "
                               f"trying again every {RETRY_MINUTES} minutes", error)
                await self._note(guild, (
                    f"⚠️ Could not {'add' if item['action'] == 'add' else 'remove'} the CrossBan ban for "
                    f"**{item.get('name')}** (`{uid}`): {api.explain(error)}. "
                    f"I'll keep trying every {RETRY_MINUTES} minutes."
                ), log=True)
            return None

        if item["action"] == "add":
            shared_bans()[uid] = {
                "at": time.time(), "name": item.get("name"), "reason": item.get("reason"),
                "steam_ids": item.get("steam_ids") or [], "result": result,
            }
            while len(shared_bans()) > SHARED_KEPT:
                oldest = min(shared_bans(), key=lambda k: shared_bans()[k].get("at", 0))
                shared_bans().pop(oldest, None)
        else:
            shared_bans().pop(uid, None)
        save_data(data)
        botlog.decision("crossban", f"{item['action']} {item.get('name')} ({uid}): {result}")

        e = discord.Embed(
            title="Added to CrossBan" if item["action"] == "add" else "Removed from CrossBan",
            colour=COLOUR, timestamp=datetime.now(timezone.utc),
        )
        e.add_field(name="User", value=f"{item.get('name')} ({uid})", inline=True)
        if item["action"] == "add":
            e.add_field(name="Reason", value=str(item.get("reason"))[:1024], inline=False)
            if item.get("steam_ids"):
                e.add_field(name="Steam", value=", ".join(f"`{s}`" for s in item["steam_ids"]), inline=False)
            if result == "already":
                e.set_footer(text="It was already on CrossBan from this server")
        await send_log(data["config"].get("moderation_log_channel_id"), guild, e)
        return result

    @tasks.loop(minutes=RETRY_MINUTES)
    async def retry_unsent(self):
        # 10 Nov 2026 sweep: an error that escapes a tasks.loop stops it for
        # good without a word. Logged, and the next pass runs as normal.
        try:
            await self.retry_due()
        except Exception as error:  # noqa: BLE001
            botlog.problem("CrossBan: trying the waiting bans again failed this time", error)

    @retry_unsent.before_loop
    async def _before_retry(self):
        await self.bot.wait_until_ready()

    async def retry_due(self) -> int:
        """Try everything that could not be sent. Returns how many went."""
        if not unsent() or not api.is_set_up():
            return 0
        sent = 0
        for item in list(unsent()):
            guild = self.bot.get_guild(item.get("guild_id") or 0)
            result = await self._send(guild, item, retry=True)
            if result is not None:
                if item in unsent():
                    unsent().remove(item)
                sent += 1
            elif item.get("tries", 0) == GIVE_UP_AFTER_TRIES and guild is not None:
                await self._note(guild, (
                    f"⚠️ The CrossBan {item['action']} for **{item.get('name')}** (`{item.get('user_id')}`) "
                    f"has failed for a day: {item.get('last_error')}. I'll keep trying. "
                    "`/cs crossban status` shows everything waiting."
                ), log=True)
        save_data(data)
        return sent

    async def _note(self, guild, text: str, *, log: bool = False) -> None:
        if guild is None:
            return
        channel = alert_channel(guild)
        if channel is None:
            return
        try:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("crossban: posting a note", error)

    # ---- 5: look up everyone who joins ------------------------------------------

    # Somebody joined: checks them against the list and tells staff.
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not api.is_set_up() or conf().get("check_on_join", True) is False:
            return
        try:
            bans = await api.lookup(member.id, known_steam_ids(member.id))
        except api.CrossbanError as error:
            botlog.swallowed(f"crossban: looking up {botlog.who(member)} when they joined", error)
            return
        bans = api.other_servers(bans, member.guild.id)
        if not bans:
            return
        botlog.decision("crossban", f"{botlog.who(member)} joined and is on CrossBan ({len(bans)} ban(s))")
        channel = alert_channel(member.guild)
        if channel is None:
            return
        e = bans_embed(
            "CrossBan: someone on the list joined",
            f"{member.mention} ({member}, `{member.id}`) just joined.\n"
            "They still have to pass verification. Ban them with `/cs mod ban` if you want them gone now.",
            bans, member.guild.id,
        )
        e.set_thumbnail(url=member.display_avatar.url)
        try:
            await channel.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("crossban: posting a join alert", error)

    # ---- 6: /cs crossban check ----------------------------------------------------

    async def sweep(self, guild, progress=None) -> tuple:
        """Look up every human member. Returns (flagged, failed, looked_at)
        where flagged is a list of (member, bans)."""
        members = [m for m in guild.members if not m.bot]
        flagged, failed = [], []
        done = 0
        slots = asyncio.Semaphore(SWEEP_AT_ONCE)
        last_progress = time.monotonic()
        stop = asyncio.Event()

        async with aiohttp.ClientSession(timeout=api.TIMEOUT) as session:
            # Checks one member during a sweep of the whole server.
            async def one(member):
                nonlocal done, last_progress
                async with slots:
                    if stop.is_set():
                        return
                    try:
                        bans = await api.lookup(member.id, known_steam_ids(member.id), session=session)
                        if bans:
                            flagged.append((member, bans))
                    except api.CrossbanError as error:
                        failed.append((member, error))
                        if error.status in (401, 403):
                            stop.set()   # every other lookup would fail the same way
                    done += 1
                    if progress is not None and time.monotonic() - last_progress >= SWEEP_PROGRESS_SECONDS:
                        last_progress = time.monotonic()
                        try:
                            await progress(done, len(members), len(flagged))
                        except Exception as error:  # noqa: BLE001 - progress is only a nicety
                            botlog.swallowed("crossban: sweep progress", error)

            await asyncio.gather(*(one(m) for m in members))
        flagged.sort(key=lambda pair: -len(pair[1]))
        return flagged, failed, len(members)

    # Command: checks everybody on the server now.
    @crossban_group.command(name="check", description="Check the whole server on CrossBan")
    @staff_check()
    async def check(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not api.is_set_up():
            await interaction.response.send_message(
                "CrossBan isn't set up: add `CROSSBAN_API_TOKEN=` with the server's token to .env "
                "on the bot host and restart the bot.", ephemeral=True)
            return
        if guild.id in self._sweeping:
            await interaction.response.send_message("A check is already running. Wait for it to finish.",
                                                    ephemeral=True)
            return
        self._sweeping.add(guild.id)
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            if not guild.chunked:
                try:
                    await guild.chunk()
                except discord.HTTPException as error:
                    botlog.swallowed("crossban: loading the member list", error)
            started = time.monotonic()

            async def progress(done, total, found):
                await interaction.edit_original_response(
                    content=f"Checking members on CrossBan: **{done} / {total}** done, **{found}** found so far...")

            flagged, failed, looked_at = await self.sweep(guild, progress)
            seconds = int(time.monotonic() - started)
            conf()["last_sweep"] = {
                "at": time.time(), "by": interaction.user.id, "members": looked_at,
                "flagged": [str(m.id) for m, _ in flagged], "failed": len(failed),
            }
            save_data(data)
            botlog.decision("crossban", f"check by {botlog.who(interaction.user)}: {looked_at} members, "
                                        f"{len(flagged)} on CrossBan, {len(failed)} could not be looked up")

            summary = (
                f"**CrossBan check finished** in {seconds // 60} min {seconds % 60} s.\n"
                f"Looked up **{looked_at}** members: **{len(flagged)}** are on CrossBan"
                + (f", **{len(failed)}** could not be looked up ({api.explain(failed[0][1])})" if failed else "")
                + "."
            )
            report_lines = []
            for member, bans in flagged:
                report_lines.append(f"{member} ({member.id}), {len(bans)} ban(s):")
                for ban in bans:
                    report_lines.append("    " + api.describe(ban, guild.id, limit=400).replace("**", ""))
            report = ("\n".join(report_lines) + "\n").encode("utf-8") if report_lines else None
            report_name = f"crossban-check-{datetime.now(timezone.utc):%Y-%m-%d}.txt"

            def report_files() -> list:
                return [discord.File(io.BytesIO(report), filename=report_name)] if report else []

            # Discord allows 10 embeds and 6,000 characters across them in one message.
            embeds, size = [], 0
            for member, bans in flagged[:10]:
                e = bans_embed(f"On CrossBan: {member}", f"{member.mention} (`{member.id}`)", bans, guild.id)
                if size + len(e) > 5500:
                    break
                embeds.append(e)
                size += len(e)
            if flagged:
                summary += "\nBan anyone you want gone with `/cs mod ban`."
                if len(embeds) < len(flagged):
                    summary += f" Everyone found ({len(flagged)}) is in the attached file."

            channel = alert_channel(guild)
            if channel is not None and flagged and channel.id != interaction.channel_id:
                try:
                    await channel.send(
                        f"{summary}\nRun by {interaction.user.mention}.", embeds=embeds,
                        files=report_files(), allowed_mentions=discord.AllowedMentions.none())
                    summary += f"\nThe report is also in {channel.mention}."
                except discord.HTTPException as error:
                    botlog.swallowed("crossban: posting the check report", error)
            await interaction.edit_original_response(
                content=summary, embeds=embeds, attachments=report_files())
        finally:
            self._sweeping.discard(guild.id)

    # ---- lookup, add, status, settings ---------------------------------------------

    @crossban_group.command(name="lookup", description="Look up one person on CrossBan")
    @staff_check()
    @app_commands.describe(
        member="A member of the server",
        user_id="Or a Discord user ID",
        steam="Or a Steam link",
    )
    # Command: looks up one Discord account.
    async def lookup(self, interaction: discord.Interaction, member: Optional[discord.Member] = None,
                     user_id: Optional[str] = None, steam: Optional[str] = None):
        if not api.is_set_up():
            await interaction.response.send_message("CrossBan isn't set up (no CROSSBAN_API_TOKEN in .env).",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        discord_id = member.id if member else None
        if discord_id is None and user_id:
            cleaned = user_id.strip().strip("<@!>")
            if not cleaned.isdigit():
                await interaction.followup.send("That user ID isn't valid. It is a long number.", ephemeral=True)
                return
            discord_id = int(cleaned)
        steam_ids = known_steam_ids(discord_id) if discord_id else []
        if steam:
            from cogs.profiles import resolve_steam_input
            steam_id, _ = await resolve_steam_input(steam)
            if not steam_id:
                await interaction.followup.send("I couldn't read that Steam link.", ephemeral=True)
                return
            steam_ids.append(steam_id)
        if discord_id is None and not steam_ids:
            await interaction.followup.send("Pick a member, or type a user ID or a Steam link.", ephemeral=True)
            return
        try:
            bans = await api.lookup(discord_id, steam_ids)
        except api.CrossbanError as error:
            await interaction.followup.send(api.explain(error) + ".", ephemeral=True)
            return
        who = (member.mention if member else f"<@{discord_id}>" if discord_id else "") + (
            f" Steam {', '.join(f'`{s}`' for s in steam_ids)}" if steam_ids else "")
        if not bans:
            await interaction.followup.send(f"Not on CrossBan: {who.strip()}.", ephemeral=True)
            return
        await interaction.followup.send(
            embed=bans_embed("On CrossBan", who.strip(), bans, interaction.guild.id), ephemeral=True)

    @crossban_group.command(name="add", description="Add an older ban to CrossBan")
    @staff_check()
    @app_commands.describe(user_id="Their Discord user ID", reason="Why (other servers see this)",
                           steam="Their Steam link, if known")
    # Command: puts somebody on the list by hand.
    async def add(self, interaction: discord.Interaction, user_id: str, reason: str, steam: Optional[str] = None):
        if not api.is_set_up():
            await interaction.response.send_message("CrossBan isn't set up (no CROSSBAN_API_TOKEN in .env).",
                                                    ephemeral=True)
            return
        cleaned = user_id.strip().strip("<@!>")
        if not cleaned.isdigit():
            await interaction.response.send_message("That user ID isn't valid. It is a long number.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        steam_ids = known_steam_ids(cleaned)
        if steam:
            from cogs.profiles import resolve_steam_input
            steam_id, _ = await resolve_steam_input(steam)
            if not steam_id:
                await interaction.followup.send("I couldn't read that Steam link.", ephemeral=True)
                return
            if steam_id not in steam_ids:
                steam_ids.append(steam_id)
        name = cleaned
        try:
            name = str(await self.bot.fetch_user(int(cleaned)))
        except discord.HTTPException as error:
            botlog.swallowed("crossban add: looking up the user", error)
        result = await self._send(interaction.guild, {
            "action": "add", "guild_id": interaction.guild.id, "user_id": int(cleaned), "name": name,
            "reason": reason, "moderator_id": interaction.user.id, "steam_ids": steam_ids,
            "tries": 0, "since": time.time(),
        })
        text = {
            "added": f"Added **{name}** to CrossBan.",
            "updated": f"**{name}** was already on CrossBan from this server; their Steam accounts were updated.",
            "already": f"**{name}** was already on CrossBan from this server.",
            None: f"CrossBan could not be reached. The ban for **{name}** is kept and tried again every "
                  f"{RETRY_MINUTES} minutes.",
        }.get(result, f"CrossBan said: {result}")
        await interaction.followup.send(text, ephemeral=True)

    # Command: is it set up, and does it work.
    @crossban_group.command(name="status", description="Is CrossBan working")
    @staff_check()
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        c = conf()
        if not api.is_set_up():
            working = "**Not set up**: add `CROSSBAN_API_TOKEN=` to .env on the bot host and restart the bot."
        else:
            try:
                await api.test_connection()
                working = "**Working** (the token was accepted)."
            except api.CrossbanError as error:
                working = f"**Not working**: {api.explain(error)}."
        channel = alert_channel(interaction.guild)
        last = c.get("last_sweep") or {}
        last_text = (
            f"<t:{int(last['at'])}:R>: {last.get('members', 0)} members, {len(last.get('flagged', []))} on CrossBan"
            if last.get("at") else "never")
        waiting = [i for i in unsent() if i.get("guild_id") == interaction.guild.id]
        lines = [
            f"CrossBan: {working}",
            f"- Share our bans: **{'on' if c.get('share_bans', True) else 'off'}**",
            f"- Look people up when they join: **{'on' if c.get('check_on_join', True) else 'off'}**",
            f"- Join applications with a CrossBan ban: **{'turned down' if verify_action() == 'deny' else 'manual review'}**",
            f"- Alert channel: {channel.mention if channel else 'none (set one with /cs crossban settings)'}",
            f"- Bans we've shared: **{len(shared_bans())}**",
            f"- Last full check: {last_text}",
            f"- Waiting to be sent: **{len(waiting)}**",
        ]
        for item in waiting[:10]:
            lines.append(f"  - {item['action']} {item.get('name')} (`{item.get('user_id')}`), "
                         f"{item.get('tries', 0)} tries, last error: {item.get('last_error', '?')}")
        await interaction.followup.send("\n".join(lines)[:2000], ephemeral=True)

    @crossban_group.command(name="settings", description="Change how the bot uses CrossBan")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        share_bans="Share our bans on CrossBan",
        check_on_join="Look up everyone who joins",
        alert_channel="Staff channel for CrossBan notes",
        applications="What applicants on CrossBan get",
    )
    @app_commands.choices(applications=[
        app_commands.Choice(name="Manual review (an admin decides)", value="review"),
        app_commands.Choice(name="Turned down automatically", value="deny"),
    ])
    async def settings(self, interaction: discord.Interaction, share_bans: Optional[bool] = None,
                       check_on_join: Optional[bool] = None,
                       alert_channel: Optional[discord.TextChannel] = None,
                       applications: Optional[app_commands.Choice[str]] = None):
        c = conf()
        if share_bans is not None:
            c["share_bans"] = share_bans
        if check_on_join is not None:
            c["check_on_join"] = check_on_join
        if alert_channel is not None:
            c["alert_channel_id"] = alert_channel.id
        if applications is not None:
            c["verify_action"] = applications.value
        save_data(data)
        await self.status.callback(self, interaction)


async def setup_cog(bot: commands.Bot):
    cog = CrossBan(bot)
    await bot.add_cog(cog)
    for command in crossban_group.walk_commands():
        command.binding = cog
