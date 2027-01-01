"""
Checking people again: everyone the bot turned down by itself (/cs verify
recheckall), applications that had our own bot's Steam account in them, and
people let in while CSTracker or CrossBan did not answer.
NOT a cog: RecheckDenied and OwedChecks are part of the Verification cog in
cogs/verification.py. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import time

import aiohttp
import discord
from discord.ext import tasks

import botlog
from storage import data, save_data
from cogs.profiles import resolve_steam_input
from cogs import verify_sources as vs
from cogs.verify_common import COLOUR, bullet, clip, records, thresholds, vconf


# 4 Oct 2026: OUR OWN STEAM ACCOUNT IN THE FORM. Anyone not approved straight
# away is shown the rank helper's Steam link ("add our Steam account as a
# friend"). Some players then paste THAT link into the form as their own, so
# the bot checked its own account (27 hours, no rank) and denied them. The
# form now refuses that link and asks for the player's own profile instead.
OWN_ACCOUNT_TEXT = (
    "That link is **our bot's Steam account**, not yours, so I haven't checked anything yet.\n\n"
    "Open **your own** Steam profile (in Steam: click your name at the top, then Profile), copy the "
    "address, and press **Start verification** again. It looks like "
    "`https://steamcommunity.com/id/yourname` or `https://steamcommunity.com/profiles/7656119...`."
)

OWN_ACCOUNT_SORRY = (
    "Sorry, that one was our mistake. Your CS:GO Project application was turned down because the "
    "Steam link in it was **our bot's Steam account**, not yours, so the wrong account got checked.\n\n"
    "You can apply again right now. Press **Start verification** and paste the link to **your own** "
    "Steam profile (in Steam: click your name at the top, then Profile, and copy the address)."
)

# Seconds between players when everyone is re-checked, so the websites the
# bot reads are not hit all at once.
RECHECK_GAP_SECONDS = 15
# This many players in a row that CSTracker or CrossBan did not answer for, and
# the re-check stops: the site is down, and asking on only makes it worse.
STOP_AFTER_NO_ANSWER = 3

_LINK_RE = re.compile(r"steamcommunity\.com/(?:profiles|id)/([^/\s?#]+)", re.I)

_helper_id: dict = {}


def _link_key(raw: str) -> str:
    raw = (raw or "").strip()
    m = _LINK_RE.search(raw)
    return (m.group(1) if m else raw).lower()


async def helper_steam_id() -> str | None:
    """The SteamID64 of our own Steam account (the rank helper). Taken from
    RANK_HELPER_STEAM_ID in .env if set, otherwise worked out once from the
    helper's profile link."""
    fixed = (os.getenv("RANK_HELPER_STEAM_ID") or "").strip()
    if fixed:
        return fixed
    if _helper_id.get("id"):
        return _helper_id["id"]
    if not vs.RANK_HELPER_PROFILE:
        return None
    try:
        found, _ = await resolve_steam_input(vs.RANK_HELPER_PROFILE)
    except Exception as error:  # noqa: BLE001
        botlog.swallowed("verification.helper_steam_id", error)
        return None
    if found:
        _helper_id["id"] = found
    return found


async def is_our_own_account(steam_id, typed: str = "") -> bool:
    """True when the account being checked is our own bot's Steam account."""
    if typed and vs.RANK_HELPER_PROFILE and _link_key(typed) == _link_key(vs.RANK_HELPER_PROFILE):
        return True
    if not steam_id:
        return False
    return str(steam_id) == await helper_steam_id()


# People let in while a cheater check did not answer (20 Dec 2026).
OWED_EVERY_MINUTES = 30
OWED_GIVE_UP_DAYS = 7
NOTICE_HOURS = 24        # everyone let in unchecked within a day shares one notice
NOTICE_LINES = 25
# What sending a message can fail with: Discord saying no, or no connection.
NOT_TAKEN = (discord.HTTPException, aiohttp.ClientError, OSError)


class RecheckDenied:
    """The part of the Verification cog that checks turned-down players again."""

    # ---- double-checking everyone who was turned down (4 Oct 2026) -----------

    async def reopen_wrong_account(self, guild, member, rec) -> None:
        """An application that had our own Steam account in it: wipe the
        result, drop the wait, and ask the player for their own link."""
        old = rec.get("review_message_id")
        if old:
            await self.close_review(guild, rec, "cleared", "automatic recheck")
        rec.pop("steam_id", None)
        rec.pop("steam_name", None)
        rec.pop("evidence", None)
        rec.update({
            "status": "fix",
            "reasons": ["The Steam link was our bot's account, not the player's"],
            "decided_at": time.time(),
            "decided_by": "automatic",
            "reapply_after": None,
            "submitted_at": 0,
            "review_message_id": None,
        })
        save_data(data)
        await self._set_role(member, vconf().get("awaiting_role_id"), add=False)
        botlog.decision(
            "verification",
            f"cleared the application of {botlog.who(member)}: it had our own Steam account in it",
        )
        await self.notify(member, OWN_ACCOUNT_SORRY, COLOUR["fix"])

    async def recheck_denied(self, guild) -> dict:
        """Go through everyone the bot turned down by itself and check them
        again. Denials made by staff are left alone. Someone who is still
        turned down hears nothing and keeps the same wait; anyone whose
        result changes is told."""
        out = {"checked": 0, "wrong_account": [], "approve": [], "review": [], "fix": [],
               "still_denied": 0, "left": 0, "failed": [], "no_answer": [], "not_asked": 0, "meanwhile": 0}
        silent = 0
        todo = [uid for uid, rec in list(records().items())
                if rec.get("status") == "denied" and rec.get("decided_by") == "automatic"]
        for index, uid in enumerate(todo):
            if silent >= STOP_AFTER_NO_ANSWER:
                out["not_asked"] = len(todo) - index
                break
            rec = records().get(uid)
            if not rec or rec.get("status") != "denied":
                continue
            member = guild.get_member(int(uid))
            if member is None:
                out["left"] += 1
                continue
            if index and RECHECK_GAP_SECONDS:
                await asyncio.sleep(RECHECK_GAP_SECONDS)
            out["checked"] += 1
            try:
                typed = (rec.get("answers") or {}).get("steam", "")
                if not rec.get("steam_id") or await is_our_own_account(rec.get("steam_id"), typed):
                    await self.reopen_wrong_account(guild, member, rec)
                    out["wrong_account"].append(uid)
                    continue
                before = (rec.get("decided_at"), rec.get("decided_by"), rec.get("submitted_at"))
                ev, decision = await self.run_checks(uid, rec["steam_id"], rec.get("answers") or {})
                if (records().get(uid) is not rec or rec.get("status") != "denied"
                        or before != (rec.get("decided_at"), rec.get("decided_by"), rec.get("submitted_at"))):
                    out["meanwhile"] += 1  # staff or the player got there first
                    continue
                if decision.outcome == "deny":
                    out["still_denied"] += 1
                    silent = 0
                    continue
                if vs.cannot_tell(ev, rec):
                    # 20 Dec 2026: they may have been turned down for what this
                    # site knows, so they stay turned down.
                    out["no_answer"].append(uid)
                    silent += 1
                    continue
                silent = 0
                rec["steam_name"] = ev.steam_name
                rec["reapply_after"] = None
                text = await self.apply_outcome(guild, member, rec, ev, decision)
                if decision.outcome != "approve":  # approve sends its own DM
                    await self.notify(
                        member,
                        "We double-checked your CS:GO Project application and the result changed.\n\n" + text,
                        COLOUR[decision.outcome],
                    )
                out[decision.outcome].append(uid)
            except Exception as error:  # noqa: BLE001
                botlog.problem(f"Double-check failed for {uid}", error)
                out["failed"].append(uid)
        return out

    # What came out of checking everybody again.
    @staticmethod
    def recheck_summary(out: dict) -> str:
        def names(ids):
            return ", ".join(f"<@{i}>" for i in ids[:40]) + (f" and {len(ids) - 40} more" if len(ids) > 40 else "")
        lines = [f"**Double-check of everyone the bot turned down: done.** {out['checked']} checked again."]
        if out["wrong_account"]:
            lines.append(f"- {len(out['wrong_account'])} had our bot's Steam account in the form instead of their own. "
                         f"Cleared, and asked to apply again: {names(out['wrong_account'])}")
        if out["approve"]:
            lines.append(f"- {len(out['approve'])} now pass and have been let in: {names(out['approve'])}")
        if out["review"]:
            lines.append(f"- {len(out['review'])} now need a manual review (reports posted): {names(out['review'])}")
        if out["fix"]:
            lines.append(f"- {len(out['fix'])} have something to fix themselves and were told: {names(out['fix'])}")
        lines.append(f"- {out['still_denied']} are still turned down for the same kind of reason (nothing sent to them).")
        if out["no_answer"]:
            lines.append(f"- {len(out['no_answer'])} could not be checked, because a site did not answer "
                         f"about bans or cheating. They stay turned down: {names(out['no_answer'])}")
        if out["not_asked"]:
            lines.append(f"- I stopped there, so {out['not_asked']} more were not looked at and stay turned down. "
                         "Run `/cs verify recheckall` again later.")
        if out["meanwhile"]:
            lines.append(f"- {out['meanwhile']} were dealt with by staff or applied again while this ran, so I left them.")
        if out["left"]:
            lines.append(f"- {out['left']} have left the server, so they were skipped.")
        if out["failed"]:
            lines.append(f"- {len(out['failed'])} could not be checked (see the error log): {names(out['failed'])}")
        return "\n".join(lines)

    async def _recheck_denied_and_report(self, guild) -> None:
        out = await self.recheck_denied(guild)
        await self._staff_note(guild, clip(self.recheck_summary(out), 1900))


def check_names(names) -> str:
    return " and ".join(vs.CHEATER_CHECKS[name][0] for name in names)


def _rec_of(uid: str, missing=KeyError):
    """An application by its key: a Discord id, or "web:<steam id>" for one
    made on the website (22 Dec 2026)."""
    uid = str(uid)
    if uid.startswith("web:"):
        rec = data["verification"].get("web", {}).get(uid[4:])
    else:
        rec = records().get(uid)
    if rec is None and missing is KeyError:
        raise KeyError(uid)
    return rec


def _who(uid: str) -> str:
    uid = str(uid)
    return f"website applicant `{uid[4:]}`" if uid.startswith("web:") else f"<@{uid}>"


class OwedChecks:
    """The part of the Verification cog for people who were let in while
    CSTracker or CrossBan did not answer (20 Dec 2026, the owner: "just notify
    for now"). The mods get ONE notice in the review channel: everyone let in
    like that within a day is added to the same message. The bot asks again by
    itself every half hour and writes something new only when it finds
    something bad. It never takes access away by itself."""

    @staticmethod
    def _notice() -> dict:
        return data["verification"].setdefault("no_answer_notice", {})

    async def let_in_unchecked(self, guild, uid: str, names: list) -> None:
        _rec_of(uid).update(owed_checks=list(names), owed_since=time.time())
        async with self.__dict__.setdefault("_notice_lock", asyncio.Lock()):
            notice = self._notice()
            if time.time() - notice.get("at", 0) > NOTICE_HOURS * 3600 and not notice.get("not_shown"):
                notice.clear()
                notice.update(at=time.time(), message_id=None, people={})
            notice["people"][uid] = {"steam": _rec_of(uid).get("steam_name") or "?", "silent": check_names(names)}
            await self._show_notice(guild)
        botlog.decision("verification", f"let in {uid} although {check_names(names)} did not answer; it is asked again later")

    async def note_result(self, guild, uid: str, result: str) -> None:
        """Write what became of one person in the notice they are in."""
        async with self.__dict__.setdefault("_notice_lock", asyncio.Lock()):
            person = self._notice().get("people", {}).get(uid)
            if person is not None:
                person["result"] = result
                await self._show_notice(guild)

    def notice_text(self) -> str:
        people = self._notice().get("people", {})
        # Those still waiting first, so they are never the ones cut off.
        rows = sorted(people.items(), key=lambda row: bool(row[1].get("result")))
        lines = [f"- {_who(uid)} ({clip(p['steam'], 32)}): " + (p.get("result") or f"{p['silent']} did not answer")
                 for uid, p in rows[:NOTICE_LINES]]
        if len(rows) > NOTICE_LINES:
            lines.append(f"- and {len(rows) - NOTICE_LINES} more")
        return clip(
            "\u2139\uFE0F **Let in with one check missing.** Everything else was fine. I ask again by myself every "
            f"{OWED_EVERY_MINUTES} minutes and write here again only if something bad comes out. "
            "To check somebody now: `/cs verify recheck`.\n" + "\n".join(lines), 1990)

    # Shows or changes the "checks are running" note.
    async def _show_notice(self, guild) -> None:
        notice, quiet = self._notice(), discord.AllowedMentions.none()
        notice["not_shown"] = True  # until Discord has taken it: the next round tries again
        save_data(data)
        channel = guild.get_channel(vconf().get("review_channel_id") or 0)
        if channel is None:
            return
        try:
            if notice.get("message_id"):
                try:
                    message = await channel.fetch_message(notice["message_id"])
                    await message.edit(content=self.notice_text(), allowed_mentions=quiet)
                    notice.pop("not_shown", None)
                    save_data(data)
                    return
                except discord.NotFound:
                    pass  # somebody deleted it: post it again
            notice["message_id"] = (await channel.send(self.notice_text(), allowed_mentions=quiet)).id
            notice.pop("not_shown", None)
            save_data(data)
        except NOT_TAKEN as error:
            botlog.swallowed("verification.no_answer_notice", error)

    @tasks.loop(minutes=OWED_EVERY_MINUTES)
    async def owed_checks(self):
        try:
            for guild in self.bot.guilds:
                if guild.get_channel(vconf().get("review_channel_id") or 0):
                    await self.check_owed(guild)
        except Exception as error:  # noqa: BLE001 - an escaped error would stop the loop for good
            botlog.problem("Verification: asking the silent checks again failed this time", error)

    @owed_checks.before_loop
    async def _before_owed_checks(self):
        await self.bot.wait_until_ready()

    async def check_owed(self, guild) -> None:
        """Ask the checks that did not answer once more, for everyone let in
        without them. Whoever waited longest since the last try goes first, so
        somebody a site always fails on ends up behind the others. A site that
        is silent for STOP_AFTER_NO_ANSWER people in a row is down, and is left
        alone until the next round."""
        if self._notice().get("not_shown"):
            async with self.__dict__.setdefault("_notice_lock", asyncio.Lock()):
                await self._show_notice(guild)
        silent: dict = {}
        everyone = list(records().items()) + [(f"web:{steam}", rec) for steam, rec in
                                              list(data["verification"].get("web", {}).items())]
        owed = [(uid, rec) for uid, rec in everyone if rec.get("owed_checks") or rec.get("owed_found")]
        owed.sort(key=lambda row: row[1].get("owed_asked", 0))
        for uid, rec in owed:
            try:
                await self._check_one_owed(guild, uid, rec, silent)
            except Exception as error:  # noqa: BLE001 - the ones after them still get their turn
                botlog.problem(f"Verification: asking again about {uid} failed this time", error)
        if owed:
            save_data(data)

    # Does a check that could not be done when the member was let in.
    async def _check_one_owed(self, guild, uid: str, rec: dict, silent: dict) -> None:
        owed = list(rec.get("owed_checks") or [])
        web = str(uid).startswith("web:")
        gone = ("dealt with by staff" if rec.get("status") != "approved" else
                None if web else "left the server" if guild.get_member(int(uid)) is None else None)
        if gone:
            rec.pop("owed_checks", None)
            rec.pop("owed_found", None)
            await self.note_result(guild, uid, gone)
            return
        if rec.get("owed_found") and not await self._tell_found(guild, uid, rec):
            return  # found before, but Discord still does not take the message
        if not owed:
            return
        if time.time() - rec.get("owed_since", 0) > OWED_GIVE_UP_DAYS * 86400:
            if await self._staff_note(guild, f"{_who(uid)}: {check_names(owed)} has not answered for "
                                             f"{OWED_GIVE_UP_DAYS} days, so I stopped asking. Please look by hand."):
                rec.pop("owed_checks", None)
                await self.note_result(guild, uid, "no answer for a week, please look by hand")
            return
        now_asked = [name for name in owed if silent.get(name, 0) < STOP_AFTER_NO_ANSWER]
        if not now_asked:
            return
        if silent.get("asked"):
            await asyncio.sleep(RECHECK_GAP_SECONDS)
        silent["asked"] = 1
        rec["owed_asked"] = time.time()
        # Everything else was fine when they were let in, so only what these
        # checks say is looked at, by the same rules as always.
        ev = vs.Evidence(steam_id=str(rec.get("steam_id")), profile_public=True, vac_bans=0, game_bans=0)
        ev.sources = {name: "error (not asked yet)" for name in now_asked}
        await vs.ask_again(ev, None if web else uid)
        for name in now_asked:
            silent[name] = silent.get(name, 0) + 1 if name in ev.unanswered() else 0
        if _rec_of(uid, None) is not rec or rec.get("status") != "approved" or rec.get("owed_checks") != owed:
            return  # staff dealt with them meanwhile
        rules = dataclasses.replace(thresholds(), premier_min=0, min_hours=0, review_unknown_trust=False,
                                    review_unknown_vaclive=False, review_no_answer=False)
        decision = vs.decide(ev, rules)
        bad = decision.deny + decision.review
        answered = [name for name in now_asked if name not in ev.unanswered()]
        if bad and not answered:
            answered = now_asked  # an odd answer, but with a VAC live flag in it
        if not answered:
            return
        left = [name for name in owed if name not in answered]
        rec["owed_checks"] = left
        if not left:
            rec.pop("owed_checks")
        if bad:
            # Kept until Discord has taken the message.
            rec["owed_found"] = {"answered": answered, "bad": bad}
            save_data(data)
            await self._tell_found(guild, uid, rec)
        elif not left:
            await self.note_result(guild, uid, "checked since, nothing found")

    async def _tell_found(self, guild, uid: str, rec: dict) -> bool:
        found = rec["owed_found"]
        if not await self._found_bad(guild, uid, rec, found["answered"], found["bad"]):
            return False
        rec.pop("owed_found", None)
        save_data(data)
        await self.note_result(guild, uid, "**something came out, see my message about them**")
        return True

    async def _found_bad(self, guild, uid: str, rec: dict, answered: list, bad: list) -> bool:
        """True when Discord has taken the warning."""
        channel = guild.get_channel(vconf().get("review_channel_id") or 0)
        rid = vconf().get("reviewer_role_id") or data["config"].get("staff_role_id")
        botlog.decision("verification", f"a late answer about {uid}: {clip('; '.join(bad), 600)}")
        if channel is None:
            return False
        try:
            await channel.send(
                clip((f"<@&{rid}> " if rid else "") + f"**Please look at {_who(uid)}** ({rec.get('steam_name') or '?'}, "
                     f"`{rec.get('steam_id')}`). I let them in when {check_names(answered)} did not answer. "
                     f"Now it has:\n{bullet(bad)}\nThey still have access. `/cs verify recheck` runs every check "
                     "again and acts on it, `/cs verify deny` turns them down.", 1990),
                allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=True))
            return True
        except NOT_TAKEN as error:
            botlog.swallowed("verification.late_answer", error)
            return False
