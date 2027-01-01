"""
Supporter or Supporter+ as a giveaway prize, given by itself (25 Dec 2026).

WHAT IT DOES
  /cs giveaway start has "membership" and "days". When that giveaway ends, the
  bot asks the website's database service to give each winner those days. The
  Discord role (supporter_roles.py), the launcher and the website follow from
  that by themselves. Nobody at our end has to do anything.

THE RULES
  * Only members with a proven Steam link can enter, and only they are drawn.
    The Steam account is fixed at the draw.
  * The winners are saved on disk BEFORE the first ask, so a restart in the
    middle neither loses them nor draws others.
  * One gift per giveaway and Steam account: the ask always carries the same
    name (giveaway-<message id>) and the service never gives that twice. So
    after no answer, or an unclear one, it is safe to ask again.
  * What somebody pays for is never touched. If they already pay for the same
    or a better level, the win is kept here and asked for again every hour:
    the full days start once their own membership has ended.
  * A reroll takes nothing back. Staff read who keeps what.

Not a part of its own (no command, not in COG_MODULES): cogs/giveaways.py and
cogs/supporter_roles.py use it. The service's side is grantGift and giftsReady
in server/db-api/index.js. Careful with its names: "supporter" is Supporter+
and "donator" is Supporter.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

import discord

import botlog
from cogs import feedback_website
from storage import data, is_proven_link, save_data, save_now

ROLES = {"Supporter+": "supporter", "Supporter": "donator"}
NAMES = {key: name for name, key in ROLES.items()}
DEFAULT_DAYS = 30
MAX_DAYS = 31             # the service refuses more
MAX_WINNERS = 10

QUICK_TRIES = 10          # every 30 seconds (the giveaway check); then staff are told
SLOW_SECONDS = 10 * 60    # and it goes on this often
HELD_SECONDS = 60 * 60
GIVE_UP_SECONDS = 14 * 86400
HELD_GIVE_UP_SECONDS = 400 * 86400

# Answers that asking again can't change, in words for staff.
FINAL = {
    "chargeback": "a payment of theirs was charged back, so a membership would do nothing",
    "different_gift": "this giveaway already gave them the other membership",
    "giveaway_limit": "this giveaway has reached the most memberships one giveaway can give",
    "bad_ref": "the database service did not accept the giveaway's number",
    "bad_steam_id": "the database service did not accept their Steam ID",
    "bad_role": "the database service did not accept the membership",
    "bad_days": "the database service did not accept the number of days",
}
NOT_READY = "the database service on the VPS can't give memberships yet: its new part has to go in first"

# Giveaways being ended right now -> since when. The 30 second check leaves
# those alone until the winners are announced. Ten minutes at most, so an error
# in the middle can't hold one up for ever.
_ending: dict = {}


def busy(message_id: str) -> bool:
    return time.monotonic() - _ending.get(message_id, -10_000.0) < 600


# ---------------------------------------------------------------------------
# What a giveaway holds
# ---------------------------------------------------------------------------

def prize(giveaway: dict) -> dict | None:
    """{"role", "days"} when this giveaway gives a membership, else None."""
    wanted = (giveaway or {}).get("membership")
    if not isinstance(wanted, dict) or wanted.get("role") not in NAMES:
        return None
    return wanted


def prize_text(giveaway: dict) -> str:
    wanted = prize(giveaway)
    if wanted is None:
        return ""
    days = int(wanted["days"])
    return f"{NAMES[wanted['role']]} for {days} day{'' if days == 1 else 's'}"


def winners(giveaway: dict) -> dict:
    """Discord id (text) -> how that winner's membership stands."""
    return giveaway.setdefault("members", {})


def unsettled(giveaway: dict) -> list:
    """Winners it is still being tried for."""
    return [uid for uid, r in (giveaway.get("members") or {}).items() if r.get("state") == "waiting"]


def still_needed(giveaway: dict) -> bool:
    """True while an old giveaway must not be forgotten yet: a win still to be
    given, or one that is running (won_by_gift has to know about it)."""
    return any(r.get("state") in ("waiting", "held") or _running(r) for r in (giveaway.get("members") or {}).values())


def _running(record: dict) -> bool:
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    return record.get("state") == "given" and str(record.get("until") or "") >= yesterday


def won_by_gift(user_id) -> bool:
    """True when this member has their membership from a giveaway: they didn't
    pay for it, so they don't get the "thank you for supporting" message."""
    for giveaway in data.get("giveaways", {}).values():
        record = (giveaway.get("members") or {}).get(str(user_id))
        if record and (record.get("state") == "waiting" or _running(record)):
            return True
    return False


def _steam(user_id) -> str:
    player = data.get("players", {}).get(str(user_id))
    return str(player["steam_id"]) if is_proven_link(player) else ""


def fair_pool(giveaway: dict, pool: list) -> list:
    """Who can be drawn: linked members only, one place per Steam account, and
    nobody who already won this giveaway."""
    done = giveaway.get("members") or {}
    seen = {r.get("steam") for r in done.values()}
    out = []
    for user_id in pool:
        steam = _steam(user_id)
        if not steam or steam in seen or str(user_id) in done:
            continue
        seen.add(steam)
        out.append(user_id)
    return out


def note_winners(giveaway: dict, chosen: list, before: list | None = None) -> None:
    """Write the winners down. `before` only for a reroll: who had won until
    then, so staff still read who has what if the bot stops in the middle.
    The caller saves, or give() does before the first ask."""
    if before is not None:
        giveaway["reroll_note"] = {"before": list(before), "new": [str(c) for c in chosen]}
    for user_id in chosen:
        winners(giveaway)[str(user_id)] = {
            "state": "waiting", "steam": _steam(user_id), "tries": 0, "next": 0, "since": int(time.time()),
            "announced": False}


# ---------------------------------------------------------------------------
# Asking the service
# ---------------------------------------------------------------------------

async def _ask(method: str, *args):
    """(result, "", {}) or (None, reason, the whole answer). Never raises."""
    if not feedback_website.api_ready():
        return None, "DB_API_URL and SUPPORTER_API_TOKEN are not in the bot's .env", {}
    try:
        async with feedback_website._http().post(
            f"{feedback_website.API_URL}/bot/rpc",
            json={"method": method, "args": list(args)},
            headers={"Authorization": f"Bearer {feedback_website.API_TOKEN}"},
        ) as response:
            try:
                body = await response.json(content_type=None)
            except Exception:  # noqa: BLE001
                body = None
            body = body if isinstance(body, dict) else {}
            if response.status == 200 and "result" in body:
                return body["result"], "", body
            reason = body.get("error")
            return None, reason if isinstance(reason, str) and reason else f"it answered {response.status}", body
    except Exception as error:  # noqa: BLE001
        botlog.swallowed("giveaway_membership: asking the database service", error)
        return None, "it could not be reached", {}


async def why_not_ready() -> str:
    """"" when memberships can be given, else words for staff."""
    result, reason, _body = await _ask("giftsReady")
    if isinstance(result, dict) and result.get("ready") is True:
        return ""
    return NOT_READY if reason == "not_allowed" else f"the database service can't do it now ({reason or 'unclear answer'})"


def _is_day(value) -> bool:
    try:
        date.fromisoformat(str(value))
        return True
    except ValueError:
        return False


async def give(message_id: str, giveaway: dict, user_id: str) -> dict:
    """One try for one winner. Returns their record, saved."""
    record = winners(giveaway)[str(user_id)]
    if record["state"] not in ("waiting", "held"):
        return record
    if record["state"] == "waiting" and not record["tries"]:
        try:
            await save_now(data)      # on disk before the first ask
        except Exception as error:  # noqa: BLE001
            botlog.problem("Giveaways: the winners could not be saved, so nothing was given yet", error)
            return record
    wanted = prize(giveaway)
    record["tries"] += 1
    result, reason, body = await _ask("grantGift", {
        "ref": f"giveaway-{message_id}", "steamId": record["steam"], "role": wanted["role"],
        "days": int(wanted["days"]), "holdIfPaid": True})
    now = int(time.time())
    if isinstance(result, dict) and str(result.get("steamId")) == record["steam"] and _is_day(result.get("until")):
        if result.get("state") == "ended":
            record.update(state="refused", problem="they were given it before, and it is over or was taken back")
        else:
            record.update(state="given", until=result["until"], start=str(result.get("start") or ""), at=now)
            record.pop("problem", None)
            botlog.decision("giveaways", f"giveaway {message_id}: {prize_text(giveaway)} for {user_id} "
                                         f"(Steam {record['steam']}), last day {result['until']}")
    elif reason == "already_paid":
        if body.get("life") is True:
            record.update(state="refused", problem="they have the same or a better membership for life, so these "
                                                   "days would give them nothing. Please choose another prize")
        else:
            record.update(state="held", next=now + HELD_SECONDS)
    elif reason in FINAL:
        record.update(state="refused", problem=FINAL[reason])
    else:
        record["problem"] = NOT_READY if reason == "not_allowed" else (
            "today's limit for gifts is reached, it goes on after midnight" if reason == "daily_limit"
            else f"the database service: {reason or 'unclear answer'}")
        if record["state"] == "waiting":
            record["next"] = 0 if record["tries"] < QUICK_TRIES else now + SLOW_SECONDS
        else:
            record["next"] = now + HELD_SECONDS
    limit = HELD_GIVE_UP_SECONDS if record["state"] == "held" else GIVE_UP_SECONDS
    if record["state"] in ("waiting", "held") and now - record["since"] > limit:
        record["state"] = "gave_up"
    save_data(data)
    return record


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

def nice_day(day: str) -> str:
    d = date.fromisoformat(str(day))
    return f"{d.day} {d:%B %Y}"


def _starts_later(record: dict) -> bool:
    """Another gift of theirs runs first; this one follows it."""
    start = str(record.get("start") or "")
    return _is_day(start) and start > (date.today() + timedelta(days=1)).isoformat()


def _runs(record: dict) -> str:
    begins = f"starts on {nice_day(record['start'])}, after the one you have now, and " if _starts_later(record) else ""
    return f"It {begins}runs until the end of {nice_day(record['until'])}, then it ends by itself."


def channel_line(who: str, record: dict) -> str:
    """Said in the giveaway channel, so nothing about what somebody pays for.
    `who` is one mention, or several when the same goes for all of them."""
    if record["state"] == "given":
        role = "" if _starts_later(record) else " Your Discord role follows in a minute."
        return f"{who}, it's on your launcher account. {_runs(record)}{role}"
    if record["state"] == "held":
        return f"{who}, your days are saved for you. I've sent you a private message about it."
    if record["state"] == "waiting":
        return f"{who}, I couldn't turn it on just now. I keep trying by myself, you don't have to do anything."
    return f"{who}, I couldn't turn it on. Staff have been told and will sort it out with you."


def private_text(giveaway: dict, record: dict) -> str:
    name = NAMES[prize(giveaway)["role"]]
    if record["state"] == "given":
        return f"You won **{name}** in our giveaway! {_runs(record)}"
    if record["state"] == "held":
        days = int(prize(giveaway)["days"])
        return (f"You won **{prize_text(giveaway)}** in our giveaway! You already have that or better, so your "
                f"{'day is' if days == 1 else 'days are'} saved: I turn {'it' if days == 1 else 'them'} on by myself "
                "within about an hour after your own membership has ended. Nothing changes in what you pay.")
    return ""


def staff_text(message_id: str, giveaway: dict, user_id: str, record: dict) -> str:
    """What staff have to know about this winner, or ""."""
    head = f"Giveaway `{message_id}`, winner <@{user_id}> ({prize_text(giveaway)}, Steam ID {record['steam']}): "
    if record["state"] == "held":
        return head + ("they already have the same or a better membership. Their days are saved and start by "
                       "themselves, within about an hour after it has ended. Nothing to do.")
    if record["state"] == "refused":
        return head + f"NOT given: {record.get('problem')}. Please sort it out by hand or reroll."
    if record["state"] == "gave_up":
        return head + (f"I stopped trying ({record.get('problem') or 'their own membership never ended'}). It may "
                       "have been given all the same: look at the list of gifts on the VPS before giving it by hand.")
    if record["state"] == "waiting" and record["tries"] >= QUICK_TRIES:
        return head + (f"not given yet after {record['tries']} tries ({record.get('problem')}). I keep trying every "
                       "10 minutes for two weeks. Please don't give it by hand meanwhile.")
    return ""


def reroll_text(message_id: str, giveaway: dict, before: list, chosen: list) -> str:
    """For staff, after a reroll: who has what now."""
    says = {"given": "keeps it", "held": "keeps the saved days", "refused": "did not get it", "gave_up": "not given"}
    lines = [f"Reroll of giveaway `{message_id}` ({prize_text(giveaway)}). A reroll takes nothing back."]
    for uid in before:
        record = winners(giveaway)[uid]
        until = f" until {nice_day(record['until'])}" if record["state"] == "given" else ""
        lines.append(f"Before: <@{uid}> {says.get(record['state'], record['state'])}{until}.")
    for uid in (str(c) for c in chosen):
        record = winners(giveaway)[uid]
        lines.append("New: " + (f"<@{uid}> has it until {nice_day(record['until'])}." if record["state"] == "given"
                                else f"<@{uid}>, " + {"held": "days saved", "waiting": "still being tried"}.get(
                                    record["state"], "NOT given") + "."))
    if not chosen:
        lines.append("New: nobody, there was no one left to draw.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Telling people
# ---------------------------------------------------------------------------

async def _tell(cog, guild, message_id: str, giveaway: dict, user_id: str) -> None:
    """The private message and the note to staff, each once per state."""
    record = winners(giveaway)[user_id]
    text = private_text(giveaway, record)
    if text and record.get("dm") != record["state"]:
        record["dm"] = record["state"]
        save_data(data)
        member = guild.get_member(int(user_id))
        if member is not None:
            try:
                await member.send(text)
            except discord.HTTPException as error:
                botlog.swallowed("giveaway_membership: telling a winner", error)   # DMs closed
    text = staff_text(message_id, giveaway, user_id, record)
    if text and record.get("staff") != record["state"]:
        record["staff"] = record["state"]
        save_data(data)
        await cog._tell_staff(guild, text)


async def give_all(message_id: str, giveaway: dict, chosen: list) -> list:
    """Right after the draw: one try each. Returns the lines for the channel,
    one for all winners it's the same for, so ten winners fit in one message."""
    _ending[message_id] = time.monotonic()
    same: dict = {}
    for user_id in (str(c) for c in chosen):
        record = await give(message_id, giveaway, user_id)
        same.setdefault(channel_line("", record), (record, []))[1].append(f"<@{user_id}>")
    return [channel_line(", ".join(mentions), record) for record, mentions in same.values()]


def mark_announced(giveaway: dict, chosen: list) -> None:
    """Straight after the message went out, before anything else can fail."""
    for user_id in (str(c) for c in chosen):
        winners(giveaway)[user_id]["announced"] = True
    save_data(data)


async def after_announcing(cog, guild, message_id: str, giveaway: dict, chosen: list) -> None:
    """The private messages and staff notes. Whoever isn't announced by now
    (Discord refused the message) is announced by the 30 second check."""
    _ending.pop(message_id, None)
    for user_id in (str(c) for c in chosen):
        await _tell(cog, guild, message_id, giveaway, user_id)
    await _tell_reroll(cog, guild, message_id, giveaway)


async def _tell_reroll(cog, guild, message_id: str, giveaway: dict) -> None:
    note = giveaway.pop("reroll_note", None)
    if not isinstance(note, dict):
        return
    save_data(data)
    await cog._tell_staff(guild, reroll_text(message_id, giveaway, note["before"], note["new"]))


async def _show_ended(channel, message_id: str, giveaway: dict) -> None:
    """After a restart in the middle of ending: the post still looks open."""
    from cogs import giveaways
    try:
        message = await channel.fetch_message(int(message_id))
        embed = giveaways.build_giveaway_embed(
            giveaways.prize_line(giveaway), giveaway["host_id"], giveaway["winners"],
            datetime.fromisoformat(giveaway["end_time"]), len(giveaway.get("entrants", [])), ended=True,
            giveaway=giveaway)
        await message.edit(embed=embed, view=None)
    except discord.HTTPException as error:
        botlog.swallowed("giveaway_membership: showing the giveaway as ended", error)


async def retry(cog, message_id: str, giveaway: dict) -> None:
    """The 30 second check: winners not settled yet, and winners a restart
    kept us from announcing."""
    if busy(message_id):
        return
    guild = cog.bot.get_guild(giveaway["guild_id"])
    if guild is None:
        return
    channel = guild.get_channel(giveaway["channel_id"])
    if channel is not None and any(not r.get("announced") for r in (giveaway.get("members") or {}).values()):
        await _show_ended(channel, message_id, giveaway)
    for user_id, record in list((giveaway.get("members") or {}).items()):
        before = record["state"]
        if before in ("waiting", "held") and time.time() >= record.get("next", 0):
            await give(message_id, giveaway, user_id)
        if not record.get("announced"):
            text = f"🎉 Congratulations <@{user_id}>! You won **{prize_text(giveaway)}**!\n" + channel_line(f"<@{user_id}>", record)
        elif before == "waiting" and record["state"] != "waiting":
            text = channel_line(f"<@{user_id}>", record)
        else:
            text = ""
        if text and channel is not None:
            try:
                await channel.send(text)
            except discord.HTTPException as error:
                botlog.swallowed("giveaway_membership: telling the channel", error)
        if not record.get("announced"):
            record["announced"] = True
            save_data(data)
        await _tell(cog, guild, message_id, giveaway, user_id)
    await _tell_reroll(cog, guild, message_id, giveaway)
