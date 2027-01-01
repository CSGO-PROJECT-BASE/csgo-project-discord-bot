"""
League teams in Discord (added 4 October 2026).

Everything here follows the teams players make in the launcher. Nobody has to
do anything by hand. The bot reads the host's bot feed (cogs/host_feed.py)
once a minute.

WHAT IT DOES
  * A ROLE FOR EACH TEAM, called "Team: <name>", given to every member of the
    team whose Discord is connected through the launcher, and taken away when
    they leave the team. The bot only removes roles it gave.
  * A TEAMS CATEGORY with one private channel per team underneath it, named
    after the team. Only that team's players (and staff) can see their
    channel. Discord allows 50 channels in a category, so a second category
    is made when the first is full.
  * ASKING FOR AVAILABILITY. When a player joins a team, the bot posts in the
    team's channel asking when they can usually play, with a button. The
    button opens a short form: days, from, to, and their time zone. Their
    answer is kept and shown in one "Team availability" message in the
    channel, with the times written as Discord times so every teammate reads
    them in their own time zone.
  * THE LEAGUE TIMES BOARD, a channel called league-times at the top of the
    Teams category that every verified player can read. It lists, for the
    next seven days, when two or more teams say they can play (so you know
    when a search is likely to find a match), then each team's next hours.
    This uses the TEAM hours the owner or a manager paints in the launcher
    (Team page, Availability tab).
  * A PING WHEN A TEAM STARTS SEARCHING. The League role (from the
    set-roles channel) is pinged in the match alerts channel, at most once
    every 30 minutes for the same team.

SAFETY RULES
  * Only launcher-proven links count (steam_link_verified), the same rule the
    supporter roles follow, so nobody gets into a team's private channel by
    typing somebody else's Steam id into /cs link.
  * A team that disappears from the host is not removed straight away. Its
    role and channel are deleted after it has been gone for a full day, and
    never while the host cannot read its team tables. If three or more teams
    vanish at once, nothing is deleted until staff run /cs league sync
    force:True.
  * Team names are chosen by players, so every name is cleaned before it is
    put in a message (no pings, no formatting) and the role is always
    "Team: name", so a team cannot make a role that looks like a staff role.

Commands (staff), under /cs league:
  status   teams, channels, who has not connected Discord, anything wrong
  sync     run everything now (force:True also confirms a mass removal)
"""
from __future__ import annotations

import datetime
import hashlib
import json
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from cogs import host_feed, live_info, set_roles
from storage import data, save_data
from shared import cs, staff_check
# The board, the form and the shared pieces are in their own files (19 Dec 2026).
from cogs.league_common import channel_slug, clean_name, conf, proven_links, role_name, typed_links
from cogs.league_hours_form import AskView, HoursForm  # noqa: F401
from cogs.league_times import board_text, player_hours_text, team_hour_set, upcoming_windows

league_group = app_commands.Group(name="league", description="League teams in Discord", parent=cs)

CATEGORY_NAME = "\U0001F3C6 Teams"
BOARD_CHANNEL_NAME = "league-times"
MAX_TEAMS = 150                  # Discord allows 250 roles in a server
CHANNELS_PER_CATEGORY = 50
REMOVE_AFTER_SECONDS = 24 * 3600
MASS_REMOVAL_GUARD = 3
SEARCH_PING_GAP_SECONDS = 30 * 60
BOARD_EVERY_TICKS = 10


def search_ping_text(team_name: str, ping: str) -> str:
    start = (ping + " ") if ping else ""
    return (f"{start}\U0001F3C6 **{clean_name(team_name)}** just started searching for a League match. "
            "Get your five on and search to play them.")


# ---------------------------------------------------------------------------
# The cog
# ---------------------------------------------------------------------------

# The part that gives each league team its own role and channels.
class League(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._tick = 0
        self._busy = False

    async def cog_load(self):
        self.bot.add_view(AskView(self))
        self.loop.start()

    async def cog_unload(self):
        self.loop.cancel()

    def _guild(self):
        c = conf()
        for guild in self.bot.guilds:
            if any(guild.get_channel(cid) is not None for cid in c["category_ids"]):
                return guild
        role_id = data["verification"]["config"].get("verified_role_id")
        for guild in self.bot.guilds:
            if role_id and guild.get_role(role_id) is not None:
                return guild
        return self.bot.guilds[0] if len(self.bot.guilds) == 1 else None

    # ---- categories and channels --------------------------------------------

    # Finds a category with room for one more channel, or makes a new one.
    # Discord allows 50 in each.
    async def _category_with_room(self, guild):
        c = conf()
        live = []
        for cid in list(c["category_ids"]):
            category = guild.get_channel(cid)
            if category is None:
                c["category_ids"].remove(cid)
                continue
            live.append(category)
            if len(category.channels) < CHANNELS_PER_CATEGORY:
                return category
        name = CATEGORY_NAME if not live else f"{CATEGORY_NAME} {len(live) + 1}"
        category = await guild.create_category(
            name, overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False)},
            reason="League teams")
        c["category_ids"].append(category.id)
        save_data(data)
        botlog.decision("league", f"made the category {name}")
        return category

    async def _board_channel(self, guild):
        c = conf()
        channel = guild.get_channel(c.get("board_channel_id") or 0)
        if channel is None:
            category = await self._category_with_room(guild)
            channel = await guild.create_text_channel(
                BOARD_CHANNEL_NAME, category=category, position=0,
                topic="When league teams can play, and when a search is likely to find a match.",
                overwrites=set_roles.channel_overwrites(guild), reason="League times")
            c["board_channel_id"] = channel.id
            c["board_message_id"] = None
            save_data(data)
            botlog.decision("league", "made the league-times channel")
        return channel

    def _team_overwrites(self, guild, role) -> dict:
        over = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, embed_links=True, read_message_history=True,
                manage_channels=True, manage_messages=True),
            role: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, attach_files=True,
                embed_links=True, add_reactions=True),
        }
        staff = guild.get_role(data["config"].get("staff_role_id") or 0)
        if staff is not None:
            over[staff] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        return over

    async def _ensure_team(self, guild, team_id: str, name: str, record: dict | None):
        """The team's role and channel, made or renamed as needed. Returns
        (record, role, channel, created)."""
        c = conf()
        created = record is None
        if record is None:
            record = {"name": name, "role_id": None, "channel_id": None, "granted": [], "asked": [],
                      "hours_message_id": None, "hours_hash": ""}
            c["teams"][team_id] = record
        role = guild.get_role(record.get("role_id") or 0)
        if role is None:
            role = await guild.create_role(name=role_name(name), reason="League team")
            record["role_id"] = role.id
            record["granted"] = []
            botlog.decision("league", f"made the role {role_name(name)}")
        elif role.name != role_name(name):
            await role.edit(name=role_name(name), reason="Team renamed in the launcher")
        channel = guild.get_channel(record.get("channel_id") or 0)
        if channel is None:
            category = await self._category_with_room(guild)
            channel = await guild.create_text_channel(
                channel_slug(name, team_id), category=category,
                topic=f"Private channel for the team {name}. Only its players and staff can see it.",
                overwrites=self._team_overwrites(guild, role), reason="League team")
            record["channel_id"] = channel.id
            record["asked"] = []
            record["hours_message_id"] = None
            created = True
            botlog.decision("league", f"made the team channel #{channel.name}")
        elif record.get("name") != name:
            await channel.edit(name=channel_slug(name, team_id), reason="Team renamed in the launcher")
        record["name"] = name
        return record, role, channel, created

    # ---- one team -----------------------------------------------------------

    # Makes one team's role and channels right: adds who joined, takes out who
    # left.
    async def _sync_team(self, guild, team: dict, links: dict) -> None:
        c = conf()
        team_id = str(team.get("teamId"))
        name = str(team.get("name") or f"Team {team_id}")
        members = [m for m in (team.get("members") or []) if isinstance(m, dict) and m.get("steamId")]
        present = []      # (steam id, discord member)
        unlinked = []     # names of members with no proven link, or not in the server
        typed = typed_links()
        for member in members:
            uid = links.get(str(member["steamId"]))
            discord_member = guild.get_member(int(uid)) if uid else None
            if discord_member is None:
                name_shown = clean_name(member.get("name") or "A player")
                if uid is None and str(member["steamId"]) in typed:
                    name_shown += " (needs to reconnect)"
                unlinked.append(name_shown)
            else:
                present.append((str(member["steamId"]), discord_member))

        record = c["teams"].get(team_id)
        if record is None:
            if not present:
                return  # nobody to show a channel to yet
            if len(c["teams"]) >= MAX_TEAMS:
                botlog.event(f"League: {name} was not given a role and channel because there are already "
                             f"{MAX_TEAMS} teams (Discord's role limit).")
                return
        record, role, channel, created = await self._ensure_team(guild, team_id, name, record)
        record.pop("missing_since", None)

        # Roles: give to members here, take from anyone the bot gave it to who has left.
        wanted = {str(m.id) for _steam, m in present}
        for _steam, discord_member in present:
            if role not in discord_member.roles:
                await discord_member.add_roles(role, reason="Joined the team in the launcher")
            if str(discord_member.id) not in record["granted"]:
                record["granted"].append(str(discord_member.id))
        for uid in [u for u in record["granted"] if u not in wanted]:
            gone = guild.get_member(int(uid))
            if gone is not None and role in gone.roles:
                await gone.remove_roles(role, reason="Left the team in the launcher")
            record["granted"].remove(uid)
            botlog.decision("league", f"took {role.name} from {botlog.who(gone) if gone else uid}")

        # Ask anyone who has not been asked in this channel yet.
        to_ask = [(steam, m) for steam, m in present if steam not in record["asked"]]
        if to_ask:
            mentions = " ".join(m.mention for _steam, m in to_ask)
            if created:
                text = (f"\U0001F44B Welcome to the team channel for **{clean_name(name)}**. Only your team and "
                        f"staff can see it.\n{mentions} when can you usually play? Press the button and pick "
                        "your days and hours, so your team knows when everyone is free.")
            else:
                text = (f"\U0001F44B {mentions} joined **{clean_name(name)}**. When can you usually play? Press "
                        "the button and pick your days and hours, so your team knows when you are free.")
            await channel.send(text, view=AskView(self),
                               allowed_mentions=discord.AllowedMentions(users=[m for _s, m in to_ask]))
            record["asked"].extend(steam for steam, _m in to_ask)
            botlog.decision("league", f"asked {len(to_ask)} player(s) of {name} for their availability")

        await self._refresh_hours_message(guild, record, team, present, unlinked)

    # The text with the times a team can play.
    def _hours_text(self, team: dict, present: list, unlinked: list, now_utc: datetime.datetime) -> str:
        hours = conf()["player_hours"]
        lines = ["\U0001F5D3️ **Team availability**",
                 "Times are shown in your own time zone. Days are in each player's own time."]
        waiting = []
        for _steam, member in present:
            entry = hours.get(str(member.id))
            if entry:
                lines.append(f"{member.mention}: {player_hours_text(entry, now_utc)}")
            else:
                waiting.append(member.mention)
        if waiting:
            lines.append("Not answered yet: " + ", ".join(waiting))
        if unlinked:
            lines.append("Not in this channel yet (they need to press Connect Discord in the launcher): "
                         + ", ".join(unlinked))
            if any(name.endswith("(needs to reconnect)") for name in unlinked):
                lines.append("Needs to reconnect means their link was typed in, not made through the launcher. "
                             "In the launcher, Settings, Discord: press Disconnect, then Connect Discord.")
        own = upcoming_windows({"team": team_hour_set(team.get("availability"))}, now_utc, min_teams=1)
        lines.append("")
        if own:
            lines.append("**Team hours set in the launcher** (these are what the league-times board uses): "
                         + "; ".join(f"<t:{s}:f> to <t:{e}:t>" for s, e, _n in own[:4]))
        else:
            lines.append("**No team hours set in the launcher yet.** The owner or a manager can set them on "
                         "the Team page, Availability tab. The league-times board uses those.")
        return "\n".join(lines)[:1900]

    # Changes the pinned message with those times, only when it is different.
    async def _refresh_hours_message(self, guild, record: dict, team: dict, present: list, unlinked: list) -> None:
        channel = guild.get_channel(record.get("channel_id") or 0)
        if channel is None:
            return
        text = self._hours_text(team, present, unlinked, live_info.utc_now())
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
        if digest == record.get("hours_hash") and record.get("hours_message_id"):
            return
        nobody = discord.AllowedMentions.none()
        message_id = record.get("hours_message_id")
        if message_id:
            try:
                await channel.get_partial_message(message_id).edit(content=text, allowed_mentions=nobody)
                record["hours_hash"] = digest
                return
            except discord.NotFound:
                pass  # deleted by hand: post it again below
        message = await channel.send(text, allowed_mentions=nobody)
        record["hours_message_id"] = message.id
        record["hours_hash"] = digest
        try:
            await message.pin(reason="Team availability")
        except (discord.HTTPException, AttributeError) as error:
            botlog.swallowed("league: pinning the team availability message", error)

    async def refresh_hours_for_member(self, guild, member) -> None:
        """After a player saves the form: redo their team's message now."""
        feed = await host_feed.get_feed()
        if feed is None or guild is None:
            return
        # 7 Oct 2026: if the once-a-minute pass is in the middle of its work,
        # leave the team to it (it redoes this message within a minute). The
        # two running side by side could post the team's availability message
        # or the "when can you play?" question twice.
        if self._busy:
            return
        links = proven_links()
        steam = next((s for s, uid in links.items() if uid == str(member.id)), None)
        for team in feed.get("teams") or []:
            if any(str(m.get("steamId")) == steam for m in team.get("members") or [] if isinstance(m, dict)):
                self._busy = True
                try:
                    await self._sync_team(guild, team, links)
                finally:
                    self._busy = False
                save_data(data)
                return

    # ---- everything ---------------------------------------------------------

    async def _remove_team(self, guild, team_id: str, record: dict) -> None:
        role = guild.get_role(record.get("role_id") or 0)
        channel = guild.get_channel(record.get("channel_id") or 0)
        if channel is not None:
            await channel.delete(reason="Team disbanded in the launcher")
        if role is not None:
            await role.delete(reason="Team disbanded in the launcher")
        conf()["teams"].pop(team_id, None)
        botlog.decision("league", f"removed the role and channel of the disbanded team {record.get('name')}")

    async def sync(self, guild, feed: dict, force: bool = False) -> dict:
        """Bring roles and channels in line with the host. Returns counts."""
        c = conf()
        result = {"teams": 0, "removed": 0, "held": False, "errors": 0}
        if not feed.get("teamsKnown") or not isinstance(feed.get("teams"), list):
            return result
        teams = {str(t.get("teamId")): t for t in feed["teams"] if isinstance(t, dict) and t.get("teamId")}
        links = proven_links()
        now = time.time()
        # 7 Oct 2026: what the league settings look like before this pass, so
        # data.json is only written when the pass changed something. It used
        # to be written out in full every minute, changed or not.
        before = json.dumps(c, sort_keys=True, default=str)

        gone = [tid for tid in c["teams"] if tid not in teams]
        newly_gone = [tid for tid in gone if not c["teams"][tid].get("missing_since")]
        if len(newly_gone) >= MASS_REMOVAL_GUARD and not force:
            # Too many at once to be ordinary: wait for staff.
            if not c.get("held_removals"):
                botlog.problem(f"League: {len(newly_gone)} teams vanished from the host at once. Nothing is "
                               "being removed. If that is right, run /cs league sync force:True")
            c["held_removals"] = True
            result["held"] = True
        else:
            c["held_removals"] = False
            for tid in gone:
                record = c["teams"][tid]
                record.setdefault("missing_since", now)
                if force or now - record["missing_since"] >= REMOVE_AFTER_SECONDS:
                    try:
                        await self._remove_team(guild, tid, record)
                        result["removed"] += 1
                    except discord.HTTPException as error:
                        result["errors"] += 1
                        botlog.swallowed(f"league: removing the team {record.get('name')}", error)

        for tid, team in teams.items():
            try:
                await self._sync_team(guild, team, links)
                if tid in c["teams"]:
                    result["teams"] += 1
            except discord.HTTPException as error:
                result["errors"] += 1
                botlog.swallowed(f"league: bringing the team {team.get('name')} up to date", error)
        if json.dumps(c, sort_keys=True, default=str) != before:
            save_data(data)
        return result

    # Changes the league board.
    async def update_board(self, guild, feed: dict) -> bool:
        c = conf()
        if not feed.get("teamsKnown") or not c["teams"]:
            return False
        channel = await self._board_channel(guild)
        text = board_text([t for t in feed.get("teams") or [] if isinstance(t, dict)], live_info.utc_now())
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
        if digest == c.get("board_hash") and c.get("board_message_id"):
            return False
        nobody = discord.AllowedMentions.none()
        if c.get("board_message_id"):
            try:
                await channel.get_partial_message(c["board_message_id"]).edit(content=text, allowed_mentions=nobody)
                c["board_hash"] = digest
                save_data(data)
                return True
            except discord.NotFound:
                pass
        message = await channel.send(text, allowed_mentions=nobody)
        c["board_message_id"] = message.id
        c["board_hash"] = digest
        save_data(data)
        return True

    async def search_pings(self, guild, feed: dict) -> int:
        """Ping the League role for each team that has just started
        searching. Returns how many pings went out."""
        c = conf()
        if not live_info.feed_is_fresh(feed):
            return 0
        current = {}
        for team in (feed.get("now") or {}).get("teamsSearching") or []:
            if isinstance(team, dict) and team.get("teamId"):
                current[str(team["teamId"])] = str(team.get("name") or "A team")
        started = [tid for tid in current if tid not in c["searching"]]
        c["searching"] = list(current)
        sent = 0
        channel = live_info.alerts_channel(guild)
        now = time.time()
        for tid in started:
            if channel is None or now - float(c["last_ping"].get(tid) or 0) < SEARCH_PING_GAP_SECONDS:
                continue
            c["last_ping"][tid] = now
            await channel.send(search_ping_text(current[tid], set_roles.ping_for(guild, "league")),
                               allowed_mentions=set_roles.allowed(guild, "league"))
            botlog.decision("league", f"search ping sent for the team {current[tid]}")
            sent += 1
        # Forget old ping times so the list cannot grow for ever.
        c["last_ping"] = {t: at for t, at in c["last_ping"].items() if now - float(at) < 7 * 24 * 3600}
        if started:
            save_data(data)
        return sent

    # Runs every few minutes: asks the host for the teams and puts everything
    # right.
    @tasks.loop(seconds=60)
    async def loop(self):
        if self._busy or not host_feed.configured():
            return
        self._busy = True
        try:
            self._tick += 1
            guild = self._guild()
            feed = await host_feed.get_feed() if guild is not None else None
            if feed is None:
                return
            for name, job in (("search ping", self.search_pings), ("team sync", self.sync)):
                try:
                    await job(guild, feed)
                except Exception as error:  # noqa: BLE001
                    botlog.problem(f"League: the {name} failed", error)
            if self._tick % BOARD_EVERY_TICKS == 1:
                try:
                    await self.update_board(guild, feed)
                except Exception as error:  # noqa: BLE001
                    botlog.problem("League: the league-times board failed", error)
        finally:
            self._busy = False

    @loop.before_loop
    async def before_loop(self):
        await self.bot.wait_until_ready()

    # ---- commands -----------------------------------------------------------

    # Command: is it set up, and which teams does the host have.
    @league_group.command(name="status", description="League teams in Discord")
    @staff_check()
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        c = conf()
        feed = await host_feed.get_feed(fresh=True)
        if feed is None:
            await interaction.followup.send(f"\U0001F534 Could not read the host: {host_feed.last_problem}.", ephemeral=True)
            return
        if not feed.get("teamsKnown"):
            await interaction.followup.send("The host could not read its team tables just now. Nothing is changed "
                                            "while that is the case.", ephemeral=True)
            return
        links = proven_links()
        lines = [f"Teams on the host: {len(feed.get('teams') or [])}. Teams with a role and channel here: {len(c['teams'])}."]
        if c.get("held_removals"):
            lines.append("⚠️ Several teams vanished from the host at once, so nothing was removed. "
                         "If that is right, run `/cs league sync force:True`.")
        for team in (feed.get("teams") or [])[:25]:
            members = [m for m in team.get("members") or [] if isinstance(m, dict)]
            here = sum(1 for m in members if links.get(str(m.get("steamId"))) and
                       guild.get_member(int(links[str(m.get("steamId"))])) is not None)
            record = c["teams"].get(str(team.get("teamId")))
            channel = guild.get_channel((record or {}).get("channel_id") or 0)
            lines.append(f"**{clean_name(team.get('name'))}**: {here} of {len(members)} connected, "
                         + (channel.mention if channel else "no channel yet"))
        board = guild.get_channel(c.get("board_channel_id") or 0)
        lines.append("Board: " + (board.mention if board else "made when the first team gets a channel"))
        if live_info.alerts_channel(guild) is None:
            lines.append("⚠️ No match alerts channel, so search pings have nowhere to go. Run `/cs live setup`.")
        await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @league_group.command(name="sync", description="Update team roles and channels now")
    @staff_check()
    @app_commands.describe(force="Also remove disbanded teams now")
    async def sync_cmd(self, interaction: discord.Interaction, force: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        feed = await host_feed.get_feed(fresh=True)
        if feed is None:
            await interaction.followup.send(f"Could not read the host: {host_feed.last_problem}.", ephemeral=True)
            return
        result = await self.sync(interaction.guild, feed, force=force)
        board = await self.update_board(interaction.guild, feed)
        text = (f"Teams with a role and channel: {result['teams']}. Removed: {result['removed']}. "
                f"Board updated: {'yes' if board else 'no change'}.")
        if result["held"]:
            text += " Several teams vanished at once, so nothing was removed. Use force:True if that is right."
        if result["errors"]:
            text += (f" Discord refused {result['errors']} change(s); the bot needs Manage Roles and Manage "
                     "Channels, and its role must sit above the team roles. See /cs botlogs.")
        await interaction.followup.send(text, ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = League(bot)
    await bot.add_cog(cog)
    for command in league_group.walk_commands():
        command.binding = cog
