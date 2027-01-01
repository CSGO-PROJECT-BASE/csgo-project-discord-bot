"""
A banned player asks staff for help with signing in (added 30 December 2026).
NOT a cog: cogs/identity_resets.py and /cs mod resettoken
(cogs/moderation.py) call the functions at the bottom.

WHY
  Staff have to know an account is banned before they press Reset token, and
  nobody may tell a banned player "Your launcher account is unlocked": signing
  in works again, the ban stays.

WHO SEES WHAT
  * The ban, its reason and its end are shown in ONE place: the answer only the
    staff member who pressed Reset token can see. Never in a channel. A ticket
    is read by the player and anybody added to it, its text is copied to the
    ticket log, and who can open the staff channel is a Discord setting this
    file can't promise anything about.
  * Reset token on a banned account (or one the host couldn't check) shows that
    line first and does nothing. A second press goes on.
  * The channel gets the same sentence for every account, banned or not. It says
    that signing in works, which is true whatever happened to a ban since.
  * The player of a banned account is told about the ban and how to appeal in a
    direct message, to the Discord account linked to that Steam account only.

WHAT THE HOST SENDS (each entry of GET /v1/bot/identity/feed, and the answer
to POST /v1/bot/identity/reset)
  banned     true or false. Missing = the host couldn't read it. Never "no".
  banReason  text, only when banned
  banUntil   seconds since 1970, 0 = no end, only when banned
  On the request it is the ban as it stood when the request was fetched, so the
  words say "when they asked". On the reset's answer it is the ban right now, and
  that one counts for the words afterwards. Without it the words are careful: a
  ban, if there is one, stays. An older host never sends "banned" anywhere: a
  request is handled as before.

HOW LONG THE REASON IS KEPT
  In data.json until the request is closed, then only yes, no or unknown stays.
"""
from __future__ import annotations

import time
import unicodedata

import discord

import botlog
from storage import data, save_data

APPEAL_PAGE = "https://example.com/appeal.html"
# data.json: True once the host has said "banned" (yes or no) on any request.
# From then on a request without it means "couldn't be checked", not "old host".
HOST_TELLS_KEY = "identity_host_tells_bans"
REASON_MOST = 300
LATEST_TIME = 253402300799      # the end of the year 9999: Discord shows no later time
AGAIN_AFTER_SECONDS = 2         # a double click is not a second press
AGAIN_WITHIN_SECONDS = 15 * 60
_shown: dict = {}               # (request message, staff member): when the line was shown

CHANNEL_WORDS = ("Signing in to your launcher account works again. Open the launcher on the PC you want to play on "
                 "and press **Try again**.")


def plain(text, most: int = REASON_MOST) -> str:
    """A reason somebody typed, on one line, with nothing in it that Discord
    would turn into a ping, a link with another name, a time or formatting."""
    text = "".join(" " if c.isspace() or unicodedata.category(c)[0] in "CZ" else c for c in str(text or ""))
    text = " ".join(text.split())
    if len(text) > most:
        text = text[:most].rstrip() + "..."
    text = text.replace("<", "‹").replace(">", "›")
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text, ignore_links=False))


def _until(ban: dict):
    """0 = no end, a time, or None when the host's number makes no sense."""
    until = ban.get("until")
    if isinstance(until, bool) or not isinstance(until, int) or not 0 <= until <= LATEST_TIME:
        return None
    return until


def staff_line(ban: dict) -> str:
    """The one line for staff."""
    if ban.get("state") == "unknown":
        return "I couldn't check whether this account is banned. Ask somebody with the admin launcher to look first."
    until = _until(ban)
    if until is None:
        end = "I couldn't read until when"
    elif until == 0:
        end = "No end date"
    elif until <= time.time():
        end = f"It ran out <t:{until}:f>, but there may be another one"
    else:
        end = f"Until <t:{until}:f>"
    start = (f"**This account was banned when they asked** (<t:{int(ban['at'])}:R>)." if ban.get("at")
             else "**This account is banned.**")
    return (f"{start} Reason: {plain(ban.get('reason')) or '(none given)'}. {end}.")


def told_by(answer: dict):
    """The ban in something the host sent, or None when it says nothing about one."""
    banned = answer.get("banned")
    if not isinstance(banned, bool):
        return None
    if not banned:
        return {"state": "no"}
    return {"state": "yes", "reason": str(answer.get("banReason") or "")[:2000], "until": answer.get("banUntil")}


# --------------------------- called by identity_resets.py and moderation.py

def keep(record: dict, ticket: dict) -> None:
    """The request has just been posted: remember what the host said about a ban."""
    ban = told_by(ticket)
    if ban:
        data[HOST_TELLS_KEY] = True
        if ban["state"] == "yes":
            ban["at"] = int(time.time())
        record["ban"] = ban
    elif data.get(HOST_TELLS_KEY):
        record["ban"] = {"state": "unknown"}
    # else: an older host


def drop_reasons(records: dict) -> bool:
    """A closed request keeps no ban reason. True when one was taken out."""
    changed = False
    for record in records.values():
        ban = record.get("ban")
        if record.get("done") and ban and set(ban) != {"state"}:
            record["ban"] = {"state": ban.get("state")}
            changed = True
    return changed


async def show_first(interaction: discord.Interaction, record: dict) -> bool:
    """Reset token was pressed. True: the ban line was shown, stop here."""
    ban = record.get("ban") or {}
    if ban.get("state") not in ("yes", "unknown"):
        return False
    now = time.time()
    for key in [k for k, at in _shown.items() if now - at > AGAIN_WITHIN_SECONDS]:
        del _shown[key]
    key = (interaction.message.id, interaction.user.id)
    if key in _shown and now - _shown[key] >= AGAIN_AFTER_SECONDS:
        return False
    _shown.setdefault(key, now)
    await interaction.response.send_message(
        f"{staff_line(ban)}\n"
        "A reset only makes signing in work again. It never lifts a ban.\n"
        "Only you can see this. Please don't write about a ban in the ticket: other people may be reading it.\n"
        "**Nothing has happened yet.** To go on, press **Reset token** again.",
        ephemeral=True, suppress_embeds=True, allowed_mentions=discord.AllowedMentions.none())
    return True


async def finish(interaction: discord.Interaction, record: dict, name: str, answer: dict) -> bool:
    """The reset went through: tell the player and staff. False: an older host's
    request, so identity_resets.py says what it always said."""
    now = told_by(answer)
    then = record.get("ban")
    if not now and not then:
        return False
    member_id = str(record.get("member_id") or "")
    try:
        await interaction.channel.send(
            (f"<@{member_id}> " if member_id else "") + CHANNEL_WORDS,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
    except discord.HTTPException as error:
        botlog.swallowed("identity: telling the player the reset is done", error)

    shown = plain(name, 80)
    words = f"Done. Signing in to **{shown}** works again. {after_words(now)}"
    if (now or then).get("state") == "yes":
        if await _tell_player(interaction.guild, member_id, shown, now is not None):
            words += " I told them about the ban in a direct message, with how to appeal."
        else:
            words += (" I couldn't send them a direct message about the ban. If they ask you in private: they can "
                      f"appeal at {APPEAL_PAGE}")
    await interaction.followup.send(words, ephemeral=True, suppress_embeds=True,
                                    allowed_mentions=discord.AllowedMentions.none())
    return True


def after_words(now) -> str:
    """For staff, after a reset. now = told_by(the host's answer)."""
    if not now:
        return "A reset never lifts a ban: if there is one, it stays, and they see it in the launcher."
    if now["state"] == "no":
        return "No ban keeps them out of the launcher."
    return f"{staff_line(now)} The ban stays: they see it in the launcher and can't play."


def command_words(name: str, steam: str, answer: dict) -> str:
    """What /cs mod resettoken answers, to the staff member only."""
    extra = "" if answer.get("hadToken", True) else " (it had no token, so nothing was locked)"
    return (f"Done. Signing in to **{plain(name, 80)}** (`{steam}`) works again{extra}. The next launcher that signs in "
            "to it is given a new token, so tell the player to press **Try again** now.\n"
            f"{after_words(told_by(answer))}")


async def _tell_player(guild, member_id: str, shown: str, sure: bool) -> bool:
    """sure = the host said so just now, not only when they asked."""
    member = guild.get_member(int(member_id)) if member_id.isdigit() else None
    if member is None:
        return False
    ban = "There is a ban on this account" if sure else "The account was banned when you asked for help"
    try:
        await member.send(
            f"Signing in to your launcher account **{shown}** works again. Open the launcher on the PC you want to play "
            "on and press **Try again**.\n"
            f"This didn't lift a ban. {ban}. If the launcher still shows it, you can't play until it ends or is "
            "lifted.\n"
            f"Do you think the ban is a mistake? You can appeal here: {APPEAL_PAGE}",
            suppress_embeds=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException as error:
        botlog.swallowed("identity: the direct message to a banned player", error)
        return False
