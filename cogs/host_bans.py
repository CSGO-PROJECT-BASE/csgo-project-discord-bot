"""
Launcher bans reach Discord (added 10 November 2026).

The owner's rule: "if we perma ban anyone in launcher surely they should be
auto banned from the discord". So every few minutes the bot asks the host for
the players who are PERMANENTLY banned in the launcher, and bans their linked
Discord account from the Discord server.

THE RULES
  * Only permanent bans count (no end date). Timed bans are left alone, and so
    are bans that only stop matchmaking.
  * Only a PROVEN Steam link counts: one made with the launcher's Connect
    Discord button (storage.is_proven_link, the same test as name sync and
    supporter roles). A Steam id typed into the join form (or the old /cs
    link command, removed 10 Nov 2026) is never enough, because anyone can
    type anyone's Steam id.
  * 11 Nov 2026: the host also sends the Discord id IT saved for the player
    ("discordId", from player_discord). That id only ever came from a proven
    link (the host saves what this bot's status route reported as proven), so
    it is used as a BACKUP: only when the bot has no proven link of its own
    for that Steam account, for example after the player pressed Disconnect
    or the bot's own record was lost. A typed-in link is still never used.
  * Staff and moderators are never banned. The bot writes it in its log and
    posts one line in the staff notifications channel instead.
  * Each ban is written in the bot's log and gets one short line in the staff
    notifications channel with the player's name and the ban reason.
  * Never twice. What the bot has done is kept in data.json under
    "host_bans", so a restart changes nothing. If staff take the Discord ban
    off by hand, the bot does not put it back for that same launcher ban.
  * When staff lift the launcher ban, the bot lifts the Discord ban again,
    but only a Discord ban the bot made itself. Someone already banned on
    Discord by staff stays banned. To be safe, a ban has to be missing from
    two answers in a row before the bot lifts anything.
  * Like every ban in the server, these bans also go to CrossBan with the
    launcher's reason (cogs/crossban.py). Lifting the Discord ban takes it
    off CrossBan again (on_member_unban there). CrossBan does not take a
    reason for removing a ban, so the reason goes in Discord's audit log and
    the staff notifications channel instead.

LIFTED BANS (11 Dec 2026)
  * Staff must now give a reason when they lift a ban in the launcher. The
    host sends the bans lifted in the last 14 days with that reason
    ("lifted" in its answer). The Discord unban uses it as its reason, and the
    staff line says it.
  * The player is sent a message: their ban has been lifted, and the link back
    into the Discord (discord.gg/your-invite). Once per lifted ban, only
    for bans lifted after this was first switched on, and only once any
    Discord ban the bot made has been lifted. Not sent while they are still
    banned on Discord by staff. The lift reason is NOT in the message: it is
    written for staff.
  * Discord only lets a bot message someone who shares a server with it (and
    has not turned off messages from server members). A banned player has
    usually left our server, so the message often cannot be delivered; when
    that happens, the staff line says so, so staff can tell them another way.

WHAT IT NEEDS
  The host route GET /v1/bot/bans (see README, section 4.21). It is switched
  off until this line is in .env:
    HOST_BANS_URL    http://<host>:3100/v1/bot/bans
  The password is the bot's invite password (INVITE_API_TOKEN), unless
  HOST_BANS_TOKEN is set.

The host answers:
  {"ok": true, "bans": [{"banId": "12", "steamId": "7656119...",
    "name": "player name", "reason": "Cheating", "scope": "all",
    "createdAt": 1794000000, "expiresAt": 0, "discordId": "1234..."}, ...]}
("discordId" is empty when the host does not know one; older hosts leave it out.)
with every ban that is not lifted and has no end date, and no row limit.
"""
from __future__ import annotations

import os
import time

import aiohttp
import discord
from discord.ext import commands, tasks

import botlog
import shared
from storage import (data, save_data, is_moderator, is_proven_link,
                     OWNER_ROLE_ID, MODERATOR_ROLE_ID)

HOST_BANS_URL = (os.getenv("HOST_BANS_URL") or "").strip()
HOST_BANS_TOKEN = (os.getenv("HOST_BANS_TOKEN") or os.getenv("INVITE_API_TOKEN") or "").strip()
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=20)
CHECK_EVERY_MINUTES = 5
# A ban must be missing from this many answers in a row before the bot lifts
# its Discord ban, so one odd answer from the host never unbans anybody.
MISSING_BEFORE_UNBAN = 2
# Ban scopes that mean "banned in the launcher". "matchmaking" only stops
# queueing, so it is not a reason to remove someone from the Discord.
BAN_SCOPES = ("all", "launcher")
REASON_PREFIX = "Permanently banned in the CS:GO Project launcher"
INVITE_LINK = "https://discord.gg/your-invite"
# Lifted bans the host sends are at most this old (the host sends 14 days).
LIFTED_KEEP_SECONDS = 14 * 86400


def configured() -> bool:
    return bool(HOST_BANS_URL)


def store() -> dict:
    section = data.setdefault("host_bans", {})
    # "guild id:discord id" -> what the bot did for that launcher ban
    section.setdefault("handled", {})
    # "steam id:discord id" -> when staff were told this staff member is banned
    section.setdefault("staff_alerted", {})
    # "ban id:discord id" -> when the player was sent the "you are unbanned"
    # message (or it could not be delivered), so it is never sent twice.
    section.setdefault("unban_told", {})
    # Bans lifted before this time are never messaged about (11 Dec 2026).
    section.setdefault("unban_told_since", time.time())
    return section


def _clip(text, size: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= size else text[: size - 1] + "…"


def is_permanent(ban: dict) -> bool:
    try:
        ends = int(ban.get("expiresAt") or 0)
    except (TypeError, ValueError):
        return False
    return ends == 0


def permanent_bans(answer) -> dict | None:
    """Steam id -> ban, for the permanent launcher bans in the host's answer.
    None when the answer cannot be trusted (then nothing at all is done)."""
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        return None
    bans = answer.get("bans")
    if not isinstance(bans, list):
        return None
    out = {}
    for ban in bans:
        if not isinstance(ban, dict):
            continue
        steam_id = str(ban.get("steamId") or "").strip()
        if not steam_id.isdigit():
            continue
        if not is_permanent(ban):
            continue
        if str(ban.get("scope") or "all").lower() not in BAN_SCOPES:
            continue
        out[steam_id] = ban
    return out


def proven_discord_ids(steam_id: str) -> list[str]:
    """Discord ids whose PROVEN link is this Steam account. Typed links never count."""
    out = []
    for uid, player in data.get("players", {}).items():
        if (isinstance(player, dict) and str(player.get("steam_id") or "") == steam_id
                and is_proven_link(player) and str(uid).isdigit()):
            out.append(str(uid))
    return out


def host_discord_id(ban: dict) -> str:
    """The Discord id the host saved for this banned player, or "" when it
    sent none (or something that is not a Discord id)."""
    value = str((ban or {}).get("discordId") or "").strip()
    if not value.isdigit() or len(value) > 20 or value == "0":
        return ""
    return value


def ban_discord_ids(steam_id: str, ban: dict) -> list[str]:
    """The Discord accounts to ban for this launcher ban. The bot's own proven
    links first; the host's saved id only when the bot has none. Typed links
    never count."""
    ids = proven_discord_ids(steam_id)
    if ids:
        return ids
    backup = host_discord_id(ban)
    return [backup] if backup else []


def is_staff(guild, member) -> bool:
    """Staff are never banned by this: the server owner, administrators, the
    configured staff role (is_moderator), and the owner and moderator roles."""
    if member is None:
        return False
    if member.id == guild.owner_id or is_moderator(guild, member):
        return True
    return any(getattr(role, "id", None) in (OWNER_ROLE_ID, MODERATOR_ROLE_ID) for role in member.roles)


def lifted_bans(answer) -> dict:
    """Steam id -> the most recent lifted permanent ban, from the host's
    "lifted" list (11 Dec 2026). Empty from older hosts."""
    out = {}
    if not isinstance(answer, dict):
        return out
    for item in answer.get("lifted") or []:
        if not isinstance(item, dict):
            continue
        steam_id = str(item.get("steamId") or "").strip()
        if not steam_id.isdigit():
            continue
        try:
            at = int(item.get("liftedAt") or 0)
        except (TypeError, ValueError):
            continue
        old = out.get(steam_id)
        if old is None or at > int(old.get("liftedAt") or 0):
            out[steam_id] = item
    return out


def lift_reason(item) -> str:
    return _clip((item or {}).get("liftReason"), 300)


def unban_message(name: str) -> str:
    who = f"Hi {name}, y" if name else "Y"
    return (f"{who}our CS:GO Project ban has been lifted, so you can play again.\n\n"
            f"You're welcome back in the Discord: {INVITE_LINK}")


def ban_reason(ban: dict) -> str:
    reason = _clip(ban.get("reason"), 300) or "no reason given"
    return _clip(f"{REASON_PREFIX}: {reason}", 500)


# The part that bans in Discord whoever the host banned, and lifts it again.
class HostBans(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None
        self.last_problem = ""

    def http(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
        return self.session

    async def cog_load(self):
        if configured():
            self.poll.start()
        else:
            botlog.event("Launcher bans to Discord is off (HOST_BANS_URL is not set in .env).")

    async def cog_unload(self):
        self.poll.cancel()
        if self.session is not None and not self.session.closed:
            await self.session.close()

    def _problem(self, problem: str) -> None:
        if problem != self.last_problem:
            botlog.event(f"Launcher bans to Discord: {problem}.")
        self.last_problem = problem

    @tasks.loop(minutes=CHECK_EVERY_MINUTES)
    async def poll(self):
        # An error that escapes a tasks.loop stops it for good, silently.
        try:
            answer = await self.fetch()
            if answer is not None:
                await self.apply(answer)
        except Exception as error:  # noqa: BLE001
            botlog.problem("Launcher bans to Discord: one check failed; trying again next time", error)

    @poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    async def fetch(self):
        headers = {"Authorization": f"Bearer {HOST_BANS_TOKEN}"} if HOST_BANS_TOKEN else {}
        try:
            async with self.http().get(HOST_BANS_URL, headers=headers) as response:
                if response.status != 200:
                    self._problem(f"the host answered {response.status}"
                                  + (" (it does not have the bans route yet)" if response.status == 404 else ""))
                    return None
                answer = await response.json(content_type=None)
        except Exception as error:  # the host being away is normal; say it once
            self._problem(f"could not reach the host ({type(error).__name__})")
            return None
        self.last_problem = ""
        return answer

    async def apply(self, answer) -> dict:
        """Ban and unban to match the host's answer. Returns what was done (for tests)."""
        done = {"banned": [], "unbanned": [], "staff": [], "failed": []}
        bans = permanent_bans(answer)
        if bans is None:
            self._problem("the host's answer was not a ban list, so nothing was changed")
            return done
        lifted = lifted_bans(answer)
        done["told"] = []
        section = store()
        handled = section["handled"]
        changed = False

        for guild in list(self.bot.guilds):
            # New permanent bans.
            for steam_id, ban in bans.items():
                for discord_id in ban_discord_ids(steam_id, ban):
                    key = f"{guild.id}:{discord_id}"
                    record = handled.get(key)
                    if record is not None:
                        if record.get("missing"):
                            record["missing"] = 0
                            changed = True
                        continue
                    outcome = await self._ban_one(guild, discord_id, steam_id, ban)
                    if outcome is None:
                        done["failed"].append(discord_id)
                        continue
                    if outcome == "staff":
                        done["staff"].append(discord_id)
                        continue
                    handled[key] = outcome
                    changed = True
                    if outcome.get("ours"):
                        done["banned"].append(discord_id)

            # Launcher bans that were lifted.
            prefix = f"{guild.id}:"
            for key in [k for k in handled if k.startswith(prefix)]:
                record = handled[key]
                discord_id = key[len(prefix):]
                steam_id = str(record.get("steam_id") or "")
                still = steam_id in bans and discord_id in ban_discord_ids(steam_id, bans[steam_id])
                if still:
                    continue
                record["missing"] = int(record.get("missing") or 0) + 1
                changed = True
                if record["missing"] < MISSING_BEFORE_UNBAN:
                    continue
                if record.get("ours"):
                    if await self._unban_one(guild, discord_id, record, lifted.get(steam_id)):
                        done["unbanned"].append(discord_id)
                    else:
                        continue  # keep the record and try again next time
                del handled[key]

        # "You are unbanned" messages (11 Dec 2026).
        if await self._tell_unbanned(lifted, bans, handled, done):
            changed = True

        # Staff alerts are forgotten once that launcher ban is gone, so a new
        # ban later is reported again.
        for alert_key in list(section["staff_alerted"]):
            if alert_key.split(":", 1)[0] not in bans:
                del section["staff_alerted"][alert_key]
                changed = True

        if changed:
            save_data(data)
        return done

    async def _ban_one(self, guild, discord_id: str, steam_id: str, ban: dict):
        """Ban one Discord account. Returns the record to keep, "staff", or
        None when it failed (it is tried again next time)."""
        name = _clip(ban.get("name"), 60) or steam_id
        reason_text = _clip(ban.get("reason"), 200) or "no reason given"
        member = guild.get_member(int(discord_id))
        if is_staff(guild, member):
            alert_key = f"{steam_id}:{discord_id}"
            if alert_key not in store()["staff_alerted"]:
                store()["staff_alerted"][alert_key] = time.time()
                save_data(data)
                botlog.decision("host bans", f"did NOT ban staff member {botlog.who(member)} on Discord: "
                                f"{name} ({steam_id}) is permanently banned in the launcher ({reason_text})")
                await self._tell_staff(
                    guild,
                    f"⚠️ {member.mention} is staff, so the bot did not ban them on Discord, "
                    f"but their Steam account **{name}** (`{steam_id}`) is permanently banned in the launcher. "
                    f"Reason: {reason_text}")
            return "staff"

        user = member or discord.Object(id=int(discord_id))
        # Already banned on Discord by someone else? Then it is not ours to lift.
        try:
            await guild.fetch_ban(user)
            botlog.decision("host bans", f"{discord_id} ({name}, {steam_id}) is already banned on Discord; "
                            "left as it is and never lifted by the bot")
            return {"steam_id": steam_id, "ban_id": str(ban.get("banId") or ""), "ours": False,
                    "name": name, "at": time.time(), "missing": 0}
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            botlog.swallowed(f"host bans: checking whether {discord_id} is already banned", error)
            return None

        reason = ban_reason(ban)
        shared.note_ban(int(discord_id), share=True, reason=reason)
        try:
            await guild.ban(user, reason=reason, delete_message_seconds=0)
        except discord.HTTPException as error:
            botlog.problem(f"Launcher bans to Discord: could not ban {discord_id} ({name}, {steam_id}); "
                           "trying again next time", error)
            return None
        who = botlog.who(member) if member is not None else f"Discord {discord_id} (not in the server)"
        botlog.decision("host bans", f"banned {who} on Discord: {name} ({steam_id}) is permanently "
                        f"banned in the launcher ({reason_text})")
        mention = member.mention if member is not None else f"<@{discord_id}>"
        await self._tell_staff(
            guild,
            f"\U0001F528 Banned **{name}** ({mention}) from the Discord: permanently banned in the launcher. "
            f"Reason: {reason_text}")
        return {"steam_id": steam_id, "ban_id": str(ban.get("banId") or ""), "ours": True,
                "name": name, "reason": reason_text, "at": time.time(), "missing": 0}

    # Lifts one Discord ban when the host lifted its own.
    async def _unban_one(self, guild, discord_id: str, record: dict, lift: dict | None = None) -> bool:
        name = record.get("name") or record.get("steam_id") or discord_id
        user = discord.Object(id=int(discord_id))
        why = lift_reason(lift)
        reason = "The launcher ban was lifted, so the bot's Discord ban was lifted too"
        if why:
            reason = _clip(f"The launcher ban was lifted: {why}", 500)
        try:
            await guild.unban(user, reason=reason)
        except discord.NotFound:
            # Staff already took the Discord ban off by hand.
            botlog.decision("host bans", f"launcher ban for {name} ({discord_id}) was lifted; "
                            "their Discord ban was already gone")
            return True
        except discord.HTTPException as error:
            botlog.problem(f"Launcher bans to Discord: could not unban {discord_id} ({name}); "
                           "trying again next time", error)
            return False
        botlog.decision("host bans", f"unbanned Discord {discord_id} ({name}): the launcher ban was lifted"
                        + (f" ({why})" if why else ""))
        await self._tell_staff(
            guild, f"✅ Unbanned **{name}** (<@{discord_id}>) on Discord: their launcher ban was lifted."
            + (f" Reason: {why}" if why else "")
            + " Their CrossBan entry from us is taken off too (CrossBan does not keep a reason for that).")
        return True

    async def _tell_unbanned(self, lifted: dict, bans: dict, handled: dict, done: dict) -> bool:
        """Message players whose launcher ban was lifted. True when the store changed."""
        section = store()
        told = section["unban_told"]
        since = float(section.get("unban_told_since") or 0)
        now = time.time()
        changed = False
        for steam_id, item in lifted.items():
            if steam_id in bans:
                continue  # banned again since
            try:
                lifted_at = int(item.get("liftedAt") or 0)
            except (TypeError, ValueError):
                continue
            if lifted_at < since or now - lifted_at > LIFTED_KEEP_SECONDS:
                continue
            for discord_id in ban_discord_ids(steam_id, item):
                key = f"{item.get('banId') or lifted_at}:{discord_id}"
                if key in told:
                    continue
                # Wait until any Discord ban of ours has been lifted, and never
                # while staff still have them banned on Discord.
                waiting = [r for k, r in handled.items() if k.endswith(f":{discord_id}")]
                if any(r.get("ours") for r in waiting):
                    continue
                if any(not r.get("ours") for r in waiting):
                    told[key] = {"at": now, "sent": False, "why": "still banned on Discord by staff"}
                    changed = True
                    continue
                name = _clip(item.get("name"), 60)
                sent = await self._message_player(discord_id, unban_message(name))
                told[key] = {"at": now, "sent": sent}
                changed = True
                if sent:
                    done["told"].append(discord_id)
                for guild in list(self.bot.guilds):
                    await self._tell_staff(
                        guild,
                        f"✉️ Told **{name or steam_id}** (<@{discord_id}>) their launcher ban was lifted, with the "
                        f"Discord invite." if sent else
                        f"✉️ Could not message **{name or steam_id}** (<@{discord_id}>) that their launcher ban was "
                        f"lifted: Discord only lets the bot message people who share a server with it. Send them "
                        f"{INVITE_LINK} another way if you want them back.")
        # Forget old ones so the store stays small.
        for key in [k for k, v in told.items() if now - float((v or {}).get("at") or 0) > 2 * LIFTED_KEEP_SECONDS]:
            del told[key]
            changed = True
        return changed

    async def _message_player(self, discord_id: str, text: str) -> bool:
        fetch_user = getattr(self.bot, "fetch_user", None)
        if fetch_user is None:
            return False
        try:
            user = await fetch_user(int(discord_id))
            await user.send(text)
        except discord.HTTPException as error:
            botlog.decision("host bans", f"could not message Discord {discord_id} about their lifted ban "
                            f"({type(error).__name__})")
            return False
        except Exception as error:  # noqa: BLE001
            botlog.swallowed(f"host bans: messaging {discord_id} about their lifted ban", error)
            return False
        botlog.decision("host bans", f"told Discord {discord_id} their launcher ban was lifted")
        return True

    async def _tell_staff(self, guild, text: str) -> None:
        try:
            from cogs.feedback import find_staff_channel
            channel = find_staff_channel(guild)
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("host bans: finding the staff notifications channel", error)
            channel = None
        if channel is None:
            botlog.warning("Launcher bans to Discord: no staff notifications channel, so this was only logged: " + text)
            return
        try:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("host bans: posting in the staff notifications channel", error)


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(HostBans(bot))
