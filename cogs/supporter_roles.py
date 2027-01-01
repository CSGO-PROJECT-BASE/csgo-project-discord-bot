"""
Donator and Supporter roles, and the thank-you messages, straight from the
website's payments.

WHAT IT DOES
  * Every minute it asks the website's internal database API who should
    have which role right now, matches each player's Steam account to their
    Discord account (the link players make from the launcher or with
    /cs link - it lives in data.json under "players"), and gives or takes
    away the Donator and Supporter roles to match.
  * Every minute it asks for payments nobody has been thanked for yet, posts
    each thank-you in the donations channel, and marks it done. A payment made
    while the bot was offline is thanked when it comes back; nothing is lost.
    After posting, it runs the role sync straight away, so a new buyer who has
    already linked gets their role within about a minute.
  * When someone joins the server, or links their Discord from the launcher,
    they get their role immediately.

THE RULES (the website works them out - server/lib/supporterRoles.js)
  * A Supporter gets the Supporter role and not the Donator role.
  * Monthly roles last until Square marks the subscription cancelled.
  * A charged-back payment removes BOTH roles.
  * The bot only ever removes roles it gave itself (remembered in data.json
    under supporter_roles.granted), so a role staff hand out by hand is never
    touched.
  * If the database API can't be reached, nothing is removed - roles are only
    taken away on a real answer.

WHAT IT NEEDS IN .env  (without both, the cog explains why and does nothing)
  DB_API_URL           the website's internal database API, e.g.
                       https://db-api.example.com
  SUPPORTER_API_TOKEN  must equal BOT_API_TOKEN in that service's .env on the
                       VPS. It can only read roles and thank-yous - nothing else.

IN DISCORD (staff)
  /cs roles setup   pick the Donator role, the Supporter role and (optionally)
                    the thank-you channel. The bot's own role must sit ABOVE
                    both in Server Settings -> Roles, or Discord refuses.
  /cs roles sync    run the sync now and show what changed
  /cs roles status  when it last ran, how many role holders, who hasn't linked
  /cs roles check   one member: their link, their roles, and what the website says
  /cs roles me      (anyone) which role you have, or how to link
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from storage import data, save_data, is_proven_link as _is_proven_link
from shared import cs, staff_check
from cogs import gift_messages, giveaway_membership

API_URL = os.getenv("DB_API_URL", "").strip().rstrip("/")
API_TOKEN = os.getenv("SUPPORTER_API_TOKEN", "").strip()

# 16 Dec 2026: every minute (was 10). Patreon memberships make no thank-you,
# so the one-minute thank-you pass never sped them up and a new Patreon
# member waited up to 10 minutes for their role. The website knows within
# seconds of Patreon telling it, and a sync is one small database ask plus
# Discord calls only when a role actually changes, so every minute costs
# next to nothing.
SYNC_MINUTES = 1
THANKS_SECONDS = 60
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)

# The donations channel cogs/donations_api.py has always posted to - used
# until staff pick another with /cs roles setup.
DEFAULT_THANKS_CHANNEL_ID = int(os.getenv("THANKS_CHANNEL_ID") or 100000000000000004)  # put your own ID in .env

ROLE_KEYS = ("donator", "supporter")  # lowest to highest
# What players see. Renamed 5 Oct 2026: Donator became Supporter and Supporter
# became Supporter+. The keys are the website's own words and did NOT change,
# so "donator" is the lower one (Supporter) and "supporter" the higher (Supporter+).
ROLE_NAMES = {"donator": "Supporter", "supporter": "Supporter+"}

# If the API suddenly says nobody has a role while the bot has given out at
# least this many, something is wrong on the website's side (for example the
# database settings are missing). Removals are held back until staff confirm
# with /cs roles sync force:True.
MASS_REMOVAL_GUARD = 3

roles_group = app_commands.Group(name="roles", description="Supporter and Supporter+ roles", parent=cs)


def _settings() -> dict:
    section = data.setdefault("supporter_roles", {})
    section.setdefault("donator_role_id", None)
    section.setdefault("supporter_role_id", None)
    section.setdefault("thanks_channel_id", None)
    section.setdefault("welcome_dm", True)
    # Discord id (str) -> role key the bot gave them. Only these are ever removed.
    section.setdefault("granted", {})
    # Discord ids (str) already sent the welcome message.
    section.setdefault("welcomed", [])
    # References of the thank-yous already posted (the newest 200), so one
    # that could not be marked as done on the website is never posted twice.
    section.setdefault("thanked", [])
    # Memberships won in a cup, the Major or a giveaway that the winner has
    # been told about (cogs/gift_messages.py). Gift -> "won" or "saved".
    section.setdefault("gifts_told", {})
    return section


def is_proven_link(player: dict) -> bool:
    """True only for a Steam link the player proved they own. The rule lives
    in storage.is_proven_link (24 Oct 2026) so every feature uses the same
    one; this name stays because league, live_info and verification import
    it from here."""
    return _is_proven_link(player)


def steam_links() -> dict:
    """SteamID64 -> Discord id (str), for proven links only."""
    links = {}
    for uid, player in data.get("players", {}).items():
        if is_proven_link(player):
            links[str(player["steam_id"])] = str(uid)
    return links


def plan_changes(holders, links, granted, member_roles, allow_removals=True):
    """Work out the role changes. No Discord calls, so it is easy to test.

    holders       [{"steamId", "role"}] from the website: who should have what
    links         {steam_id: discord_id}
    granted       {discord_id: role_key} the bot gave earlier
    member_roles  {discord_id: set(role_keys)} for members currently in the
                  server (anyone missing is not in the server)
    Returns (adds, removes, new_granted, unlinked_count) where adds and
    removes are lists of (discord_id, role_key).
    """
    wanted = {}
    unlinked = 0
    for holder in holders or []:
        role = holder.get("role")
        if role not in ROLE_KEYS:
            continue
        uid = links.get(str(holder.get("steamId")))
        if uid is None:
            unlinked += 1
            continue
        # Two Steam accounts can't share a Discord id (discord_link.py), but
        # if it ever happened the higher role wins.
        if uid not in wanted or ROLE_KEYS.index(role) > ROLE_KEYS.index(wanted[uid]):
            wanted[uid] = role

    adds, removes = [], []
    new_granted = dict(granted)
    for uid, role in wanted.items():
        held = member_roles.get(uid)
        if held is None:
            continue  # not in the server yet - picked up when they join
        if role not in held:
            adds.append((uid, role))
        previous = granted.get(uid)
        for other in ROLE_KEYS:
            # Swap Donator for Supporter on an upgrade (or back on a downgrade),
            # but only the role the bot gave.
            if other != role and other in held and previous == other:
                removes.append((uid, other))
        new_granted[uid] = role

    if allow_removals:
        for uid, role in granted.items():
            if uid in wanted:
                continue
            held = member_roles.get(uid)
            if held is not None and role in held:
                removes.append((uid, role))
            new_granted.pop(uid, None)

    return adds, removes, new_granted, unlinked


class ApiError(Exception):
    pass


# The part that keeps the Supporter roles in Discord the same as on the host.
class SupporterRoles(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: Optional[aiohttp.ClientSession] = None
        self._lock = asyncio.Lock()
        self._wanted_by_uid: dict = {}  # last answer, for joins between syncs
        self.last_sync: dict = {}
        self._warned: set = set()
        self._gifts_again_at = 0.0  # when to ask for gifts again after a refusal

    # ---- plumbing ------------------------------------------------------

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
        return self._session

    def _warn_once(self, key: str, text: str):
        if key not in self._warned:
            self._warned.add(key)
            print(f"supporter_roles: {text}")

    async def call(self, method: str, *args):
        """One call to the website's database API (POST /bot/rpc)."""
        try:
            async with self._http().post(
                f"{API_URL}/bot/rpc",
                json={"method": method, "args": list(args)},
                headers={"Authorization": f"Bearer {API_TOKEN}"},
            ) as response:
                try:
                    body = await response.json(content_type=None)
                except Exception:
                    body = None
                if response.status != 200:
                    reason = (body or {}).get("error") if isinstance(body, dict) else None
                    if reason == "migration_needed":
                        raise ApiError("the website database needs sql/migrations/supporter_roles.sql run on it")
                    if response.status == 401:
                        raise ApiError("the database API refused the token - SUPPORTER_API_TOKEN must equal BOT_API_TOKEN on the VPS")
                    raise ApiError(f"the database API answered {response.status} ({reason or 'no detail'})")
                return (body or {}).get("result")
        except ApiError:
            raise
        except Exception as error:
            raise ApiError(f"could not reach the database API at {API_URL}: {error!r}")

    def _role_objects(self):
        """(guild, {role_key: discord.Role}) for the server the roles live in."""
        settings = _settings()
        for guild in self.bot.guilds:
            roles = {}
            for key in ROLE_KEYS:
                role_id = settings.get(f"{key}_role_id")
                role = guild.get_role(int(role_id)) if role_id else None
                if role is None:
                    # Not set up yet: fall back to a role with the right name.
                    role = discord.utils.find(lambda r, k=key: r.name.lower() == ROLE_NAMES[k].lower(), guild.roles)
                if role is not None:
                    roles[key] = role
            if len(roles) == len(ROLE_KEYS):
                return guild, roles
        return None, {}

    async def _welcome(self, member: discord.Member, role_key: str):
        settings = _settings()
        if not settings.get("welcome_dm") or str(member.id) in settings["welcomed"]:
            return
        settings["welcomed"].append(str(member.id))
        save_data(data)
        try:
            await member.send(
                f"Thank you for supporting CS:GO Project! You now have the **{ROLE_NAMES[role_key]}** role. "
                "Your extra drops come with it in game - every player has a daily drop limit, "
                "which resets at midnight UK time. Use `/cs roles me` any time to check your role."
            )
        except discord.HTTPException as error:
            botlog.swallowed("supporter_roles._welcome", error)  # DMs closed - nothing to do

    # ---- role sync -----------------------------------------------------

    async def sync_roles(self, force: bool = False) -> dict:
        """Bring the Donator/Supporter roles in line with the website."""
        async with self._lock:
            report = {"at": int(time.time()), "added": 0, "removed": 0, "unlinked": 0, "holders": 0, "error": None, "held_back": False}
            guild, roles = self._role_objects()
            if guild is None:
                report["error"] = "the Supporter and Supporter+ roles aren't set - run /cs roles setup"
                self.last_sync = report
                return report
            try:
                holders = await self.call("listRoleHolders")
            except ApiError as error:
                report["error"] = str(error)
                self.last_sync = report
                print(f"supporter_roles: sync skipped, nothing changed - {error}")
                return report
            holders = holders or []
            report["holders"] = len(holders)

            settings = _settings()
            granted = dict(settings["granted"])
            allow_removals = True
            if not holders and len(granted) >= MASS_REMOVAL_GUARD and not force:
                allow_removals = False
                report["held_back"] = True
                print(
                    "supporter_roles: the website says nobody has a role, but the bot has given out "
                    f"{len(granted)} - removals held back. Check the website, then run /cs roles sync force:True."
                )

            role_ids = {role.id: key for key, role in roles.items()}
            member_roles = {}
            links = steam_links()
            relevant = set(links.values()) | set(granted)
            for uid in relevant:
                member = guild.get_member(int(uid))
                if member is not None:
                    member_roles[uid] = {role_ids[r.id] for r in member.roles if r.id in role_ids}

            adds, removes, new_granted, unlinked = plan_changes(holders, links, granted, member_roles, allow_removals)
            report["unlinked"] = unlinked
            # Whoever has this role from a prize did not pay for it, so they get
            # the winner's message (tell_winners) and not the thank-you.
            won = {links[str(h["steamId"])] for h in holders if h.get("gift") and str(h.get("steamId")) in links}
            self._wanted_by_uid = {links[str(h["steamId"])]: h["role"] for h in holders if str(h.get("steamId")) in links}

            for uid, key in removes:
                member = guild.get_member(int(uid))
                if member is None:
                    continue
                try:
                    await member.remove_roles(roles[key], reason="CS:GO Project supporter role ended")
                    botlog.decision("supporter roles", f"took the {ROLE_NAMES[key]} role from {botlog.who(member)}")
                    report["removed"] += 1
                except discord.HTTPException as error:
                    self._warn_once(f"remove-{key}", f"could not remove {ROLE_NAMES[key]} ({error!r}) - is the bot's role above it?")
                    new_granted[uid] = granted.get(uid, key)
            for uid, key in adds:
                member = guild.get_member(int(uid))
                if member is None:
                    continue
                try:
                    await member.add_roles(roles[key], reason="CS:GO Project supporter role")
                    botlog.decision("supporter roles", f"gave the {ROLE_NAMES[key]} role to {botlog.who(member)}")
                    report["added"] += 1
                    if uid not in won and not giveaway_membership.won_by_gift(uid):
                        await self._welcome(member, key)
                except discord.HTTPException as error:
                    self._warn_once(f"add-{key}", f"could not give {ROLE_NAMES[key]} ({error!r}) - is the bot's role above it?")
                    # Not given, so not ours to remove later either.
                    if granted.get(uid) != key:
                        new_granted.pop(uid, None)

            if new_granted != settings["granted"]:
                settings["granted"] = new_granted
                save_data(data)
            self.last_sync = report
            if report["added"] or report["removed"]:
                print(f"supporter_roles: sync gave {report['added']} role(s), removed {report['removed']}.")
            return report

    async def tell_winners(self) -> int:
        """Tell people about a membership they won. Returns how many messages went out."""
        now = time.time()
        if now < self._gifts_again_at:
            return 0
        try:
            gifts = await self.call("listGifts")
        except ApiError as error:
            # An older website does not know gifts. That is normal, so ask
            # again in an hour and do not fill the log.
            self._gifts_again_at = now + 3600
            self._warn_once("gifts", f"no list of won memberships yet - {error}")
            return 0
        gifts = gifts or []
        told = _settings()["gifts_told"]
        guild, _roles = self._role_objects()
        if guild is None:
            return 0
        links = steam_links()
        sent = 0
        for key, steam, text, remember in gift_messages.plan_messages(gifts, told, int(now)):
            member = guild.get_member(int(links[steam])) if steam in links else None
            if key not in told and gift_messages.told_by_the_giveaway(key, data.get("giveaways")):
                text = None  # only remembered: the giveaway tells them itself
            if text is not None:
                if member is None:
                    continue  # not linked or not in the server yet: told when they are
                before = told.get(key)
                # Remembered before sending, so a crash can not send it twice.
                told[key] = remember
                save_data(data)
                try:
                    await member.send(text)
                    sent += 1
                    botlog.decision("supporter roles", f"told {botlog.who(member)} about a won membership ({key})")
                except discord.Forbidden as error:
                    botlog.swallowed("supporter_roles.tell_winners", error)  # DMs closed - nothing to do
                except discord.HTTPException as error:
                    if before is None:
                        told.pop(key, None)
                    else:
                        told[key] = before
                    save_data(data)
                    self._warn_once("gift-dm", f"could not tell a winner ({error!r}) - trying again")
            else:
                told[key] = remember
                save_data(data)
        # Forget gifts that have ended. An empty list may be a fault, so then
        # everything is kept.
        listed = {gift_messages.gift_key(g) for g in gifts if isinstance(g, dict)}
        old = [key for key in told if key not in listed]
        if listed and old:
            for key in old:
                del told[key]
            save_data(data)
        return sent

    async def refresh_member(self, discord_id: int):
        """Run a sync soon after someone links or joins, so they don't wait
        up to a minute for their role."""
        try:
            await self.sync_roles()
        except Exception as error:  # never let a background refresh crash anything
            print(f"supporter_roles: refresh after link failed: {error!r}")

    @tasks.loop(minutes=SYNC_MINUTES)
    async def sync_loop(self):
        try:
            await self.sync_roles()
        except Exception as error:
            print(f"supporter_roles: sync crashed, trying again next time: {error!r}")
        try:
            await self.tell_winners()
        except Exception as error:
            print(f"supporter_roles: telling winners crashed, trying again next time: {error!r}")

    @sync_loop.before_loop
    async def before_sync(self):
        await self.bot.wait_until_ready()

    # ---- thank-yous ----------------------------------------------------

    def _thanks_channel(self):
        channel_id = _settings().get("thanks_channel_id") or DEFAULT_THANKS_CHANNEL_ID
        return self.bot.get_channel(int(channel_id))

    async def post_thanks(self) -> int:
        """Post every waiting thank-you. Returns how many were handled."""
        channel = self._thanks_channel()
        if channel is None:
            self._warn_once("no-channel", "can't see the thank-you channel - set it with /cs roles setup")
            return 0
        try:
            waiting = await self.call("listPendingThanks", 20)
        except ApiError as error:
            self._warn_once(f"thanks-{error}", f"thank-yous waiting, not posted yet - {error}")
            return 0
        # 7 Oct 2026: a thank-you that was posted but could not then be
        # marked as done on the website (the website refusing that one
        # reference, or going down in that second) was posted again on every
        # pass, once a minute, for as long as the marking kept failing. The
        # bot now remembers what it has posted (in data.json, so a restart
        # does not forget) and only retries the marking. One that cannot be
        # marked no longer holds up the ones behind it either.
        thanked = _settings()["thanked"]
        handled = 0
        for item in waiting or []:
            if not isinstance(item, dict):
                continue
            reference = item.get("reference")
            if not reference:
                continue
            if item.get("post") and item.get("message") and reference not in thanked:
                try:
                    # Discord refuses an embed over 4096 characters.
                    await channel.send(embed=discord.Embed(
                        description=str(item["message"])[:4000], color=discord.Color.green()))
                except discord.HTTPException as error:
                    # Leave it waiting; it goes out on the next try.
                    self._warn_once("send", f"could not post a thank-you ({error!r}) - will keep trying")
                    break
                thanked.append(reference)
                del thanked[:-200]
                save_data(data)
            try:
                await self.call("markThanksPosted", reference)
            except ApiError as error:
                self._warn_once(
                    f"mark-{reference}",
                    f"posted {reference} but could not mark it done on the website ({error}). "
                    "It will not be posted again; the marking is tried again every minute.")
                continue
            handled += 1
        return handled

    @tasks.loop(seconds=THANKS_SECONDS)
    async def thanks_loop(self):
        try:
            if await self.post_thanks():
                # Someone just paid - give them their role now, not at the next sync.
                await self.sync_roles()
        except Exception as error:
            print(f"supporter_roles: thank-you pass crashed, trying again next minute: {error!r}")

    @thanks_loop.before_loop
    async def before_thanks(self):
        await self.bot.wait_until_ready()

    # ---- lifecycle -----------------------------------------------------

    async def cog_load(self):
        self.sync_loop.start()
        self.thanks_loop.start()

    async def cog_unload(self):
        self.sync_loop.cancel()
        self.thanks_loop.cancel()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        role_key = self._wanted_by_uid.get(str(member.id))
        if role_key is None:
            return
        guild, roles = self._role_objects()
        if guild is None or guild.id != member.guild.id:
            return
        try:
            await member.add_roles(roles[role_key], reason="CS:GO Project supporter role (rejoined)")
            _settings()["granted"][str(member.id)] = role_key
            save_data(data)
        except discord.HTTPException as error:
            print(f"supporter_roles: could not give a returning member their role: {error!r}")

    # ---- commands ------------------------------------------------------

    @roles_group.command(name="setup", description="Supporter roles and channel")
    @staff_check()
    # What staff see when typing the command. The names inside the code keep
    # the website's old words (donator = Supporter, supporter = Supporter+).
    @app_commands.rename(donator="supporter", supporter="supporter_plus")
    @app_commands.describe(donator="The Supporter role",
                           supporter="The Supporter+ role")
    async def setup(self, interaction: discord.Interaction, donator: discord.Role, supporter: discord.Role,
                    thanks_channel: Optional[discord.TextChannel] = None):
        settings = _settings()
        settings["donator_role_id"] = donator.id
        settings["supporter_role_id"] = supporter.id
        if thanks_channel is not None:
            settings["thanks_channel_id"] = thanks_channel.id
        save_data(data)
        lines = [f"Supporter role: {donator.mention}", f"Supporter+ role: {supporter.mention}"]
        channel = self._thanks_channel()
        lines.append(f"Thank-you channel: {channel.mention if channel else 'not visible to the bot'}")
        me = interaction.guild.me if interaction.guild else None
        if me is not None and (me.top_role <= donator or me.top_role <= supporter):
            lines.append("⚠️ The bot's own role is not above both of these, so Discord will refuse to hand them out. "
                         "Drag the bot's role higher in Server Settings -> Roles.")
        if not (API_URL and API_TOKEN):
            lines.append("⚠️ DB_API_URL and SUPPORTER_API_TOKEN are missing from the bot's .env, so nothing will sync yet.")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @roles_group.command(name="sync", description="Sync supporter roles now")
    @staff_check()
    async def sync_now(self, interaction: discord.Interaction, force: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        report = await self.sync_roles(force=force)
        await interaction.followup.send(_describe(report), ephemeral=True)

    @roles_group.command(name="status", description="Last role sync result")
    @staff_check()
    async def status(self, interaction: discord.Interaction):
        report = self.last_sync
        text = _describe(report) if report else "The role sync hasn't run yet since the bot started."
        text += f"\nRoles the bot is looking after: {len(_settings()['granted'])}"
        await interaction.response.send_message(text, ephemeral=True)

    # Command: why a member has or does not have a role.
    @roles_group.command(name="check", description="One member's supporter status")
    @staff_check()
    async def check(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        player = data.get("players", {}).get(str(member.id)) or {}
        steam_id = player.get("steam_id")
        lines = [f"{member.mention}"]
        if not steam_id:
            lines.append("Not linked to a Steam account, so the bot can't give them a role.")
        else:
            lines.append(f"Steam: `{steam_id}`" + ("" if is_proven_link(player) else
                         " - typed in (join form or the old /cs link), not proven, so no role follows it"))
            try:
                summary = await self.call("getRoleSummary", str(steam_id)) or {}
                if summary.get("chargeback"):
                    lines.append("Website: a payment was charged back, so no roles.")
                else:
                    lines.append(
                        "Website: "
                        + (ROLE_NAMES.get(summary.get("role"), "no role"))
                        + (" (for life)" if summary.get("lifetimeRole") and summary.get("lifetimeRole") == summary.get("role") else "")
                        + (" (monthly)" if summary.get("monthlyRole") and summary.get("monthlyRole") == summary.get("role") and summary.get("lifetimeRole") != summary.get("role") else "")
                    )
            except ApiError as error:
                lines.append(f"Website: couldn't ask - {error}")
        guild, roles = self._role_objects()
        held = [ROLE_NAMES[k] for k, r in roles.items() if r in member.roles] if roles else []
        lines.append("In Discord: " + (", ".join(held) if held else "no membership role"))
        given = _settings()["granted"].get(str(member.id))
        if given:
            lines.append(f"Given by the bot: {ROLE_NAMES.get(given, given)}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    # Command: a member checks their own membership.
    @roles_group.command(name="me", description="Check your supporter membership")
    async def me(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        player = data.get("players", {}).get(str(interaction.user.id)) or {}
        steam_id = player.get("steam_id")
        if not is_proven_link(player):
            await interaction.followup.send(
                "Your Discord isn't linked to CS:GO Project through the launcher yet. Open the launcher and press "
                "**Connect Discord** - your role follows straight away. (The Steam link from the join form isn't "
                "enough for roles, because it doesn't prove the Steam account is yours.)",
                ephemeral=True,
            )
            return
        try:
            summary = await self.call("getRoleSummary", str(steam_id)) or {}
        except ApiError:
            await interaction.followup.send("I couldn't check just now - try again in a minute.", ephemeral=True)
            return
        role = summary.get("role")
        if summary.get("chargeback"):
            text = "A payment on your account was charged back, so no membership is active. Open a ticket to sort it out."
        elif not role:
            text = "You don't have a Supporter or Supporter+ membership. You can get one on the Shop page of the website."
        else:
            how = "for the lifetime of the project" if summary.get("lifetimeRole") == role else "monthly"
            text = f"You have the **{ROLE_NAMES.get(role, role)}** membership ({how}). Thank you for supporting CS:GO Project!"
            # 7 Oct 2026: the full sync (one more question to the website and
            # a pass over every linked member) used to run every time anybody
            # used this command. It now only runs when the member does not
            # hold the role yet, which is the one case it helps.
            _guild, roles = self._role_objects()
            wanted_role = roles.get(role) if roles else None
            if wanted_role is None or wanted_role not in getattr(interaction.user, "roles", []):
                await self.sync_roles()
        await interaction.followup.send(text, ephemeral=True)


def _describe(report: dict) -> str:
    if report.get("error"):
        return f"Role sync didn't run: {report['error']}. Nothing was changed."
    text = (
        f"Role sync done. {report['holders']} player(s) should have a role; "
        f"{report['added']} role(s) given, {report['removed']} removed."
    )
    if report.get("unlinked"):
        text += f" {report['unlinked']} haven't linked their Discord yet, so they get their role once they do."
    if report.get("held_back"):
        text += (" Removals were held back because the website said nobody has a role - "
                 "check the website, then run `/cs roles sync force:True` if that is really right.")
    return text


_cog: Optional[SupporterRoles] = None
# Background refreshes in flight. asyncio only keeps a weak reference to a
# task, so without this one could be garbage collected before it finishes.
_refresh_tasks: set = set()


def request_refresh(discord_id: int):
    """Called by cogs/discord_link.py after someone links: gives them their
    role straight away instead of at the next 10-minute sync."""
    if _cog is None or not (API_URL and API_TOKEN):
        return
    try:
        task = asyncio.get_running_loop().create_task(_cog.refresh_member(discord_id))
        _refresh_tasks.add(task)
        task.add_done_callback(_refresh_tasks.discard)
    except RuntimeError:
        pass  # not inside the bot's event loop - the 10-minute sync covers it


# Adds the part. Without the settings the commands still answer, but nothing
# runs by itself.
async def setup_cog(bot: commands.Bot):
    global _cog
    _settings()
    if not (API_URL and API_TOKEN):
        missing = [name for name, value in (("DB_API_URL", API_URL), ("SUPPORTER_API_TOKEN", API_TOKEN)) if not value]
        print(
            "Supporter roles DISABLED - missing in .env: " + ", ".join(missing) +
            ". Supporter/Supporter+ roles and thank-you messages won't be handled until these are set."
        )
    cog = SupporterRoles(bot)
    if not (API_URL and API_TOKEN):
        # Keep the commands (so /cs roles setup works and explains itself) but
        # don't start the loops.
        cog.cog_load = _noop  # type: ignore[assignment]
    await bot.add_cog(cog)
    for command in roles_group.walk_commands():
        command.binding = cog
    _cog = cog
    print("Supporter roles registered: /cs roles setup | sync | status | check | me")


async def _noop():
    return None
