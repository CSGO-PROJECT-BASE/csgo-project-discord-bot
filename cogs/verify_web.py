"""
Verify on the website (22 Dec 2026): the same join check as the Discord one,
for players who can't use Discord (it is blocked in Russia).

NOT a cog. cogs/verification.py registers the routes and sends the review
buttons here when the applicant came from the website.

THE FLOW
  1. The website signs the player in with Steam (so the Steam account is
     proven, which the Discord form never is) and sends the form here:
         POST /v1/verify/web/apply  {"steamId", "steamName", "answers", "ip"}
     with "Authorization: Bearer <web token>" (WEB_VERIFY_TOKEN in .env, or
     made once and kept in data.json; /cs verify apitoken shows both).
  2. The bot runs exactly the same checks and rules as the Discord form
     (Verification.run_checks and verify_rules.decide), in the background,
     and the page asks GET /v1/verify/web/state?steamId= until it is done.
  3. Approved: the bot asks the host for the invite code, keeps it with the
     application, and the page shows it with Copy and "Open the launcher".
     Review: the same report in the same review channel, marked "Applied on
     the website", with an extra "Ask a question" button. The question shows
     on the player's page; their answer (POST /v1/verify/web/answer) is posted
     under the report.

ONE APPLICATION PER STEAM ACCOUNT, whichever way. A Steam account that applied
in Discord gets that application's state here, and the other way round
(verify_common.find_other_user_with_steam looks at these too).

WHAT STOPS IT BEING EASIER THAN DISCORD
  * The same waits: 2 minutes between tries (30 seconds after a "fix"), 24
    hours (the reapply setting) after a no.
  * Over 5 applications in a UK day from one internet address, or over 50 in
    all, the rest go to staff, not through on their own. Addresses are kept
    only as a one-way scramble for that day.
  * A Steam account that belongs to someone banned from our Discord server
    goes to staff with that said plainly.

Kept in data.json under verification.web: {steam id: application}.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import discord
from aiohttp import web

import botlog
from storage import data, save_data
from webapp import bearer_ok
from cogs.verify_common import COLOUR, OUTCOME_WORD, bullet, clip, records, vconf

WEB_VERIFY_TOKEN = os.getenv("WEB_VERIFY_TOKEN")
PREFIX = "web:"
STEAM_ID = re.compile(r"7656119\d{10}")
CHECKING_GIVES_UP = 600          # a check that has run this long is treated as broken
PER_ADDRESS_A_DAY = 5
ALL_A_DAY = 50
BANS_KEPT_FOR = 600              # the server's ban list is read again after this
MAX_ANSWER = 1000
CODE_SHAPE = re.compile(r"[A-Za-z0-9-]{4,40}")


def store() -> dict:
    return data["verification"].setdefault("web", {})


def is_web(uid: str) -> bool:
    return str(uid).startswith(PREFIX)


def steam_of(uid: str) -> str:
    return str(uid)[len(PREFIX):]


def web_token() -> str:
    """The website's password. WEB_VERIFY_TOKEN in .env wins; otherwise one is
    made once and kept in data.json, like the launcher backend's."""
    if WEB_VERIFY_TOKEN:
        return WEB_VERIFY_TOKEN
    token = data["verification"].get("web_token")
    if not token:
        token = secrets.token_urlsafe(32)
        data["verification"]["web_token"] = token
        save_data(data)
    return token


def uk_day(now: float | None = None) -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(now or time.time(), ZoneInfo("Europe/London")).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 - no time zone data: UTC is close enough for a daily count
        return datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y-%m-%d")


def _scramble(ip: str, day: str) -> str:
    """One-way, and different every day, so the address can't be read back."""
    salt = data["verification"].setdefault("web_salt", secrets.token_hex(16))
    return hashlib.sha256(f"{salt}|{day}|{ip}".encode()).hexdigest()[:24]


def connection_of(ip: str) -> str:
    """Review 23 Dec 2026: one home with the newer long addresses (IPv6) has
    millions of them, so it is counted by its connection (the first 64 bits),
    as the website's own limit does. Older addresses count as they are."""
    import ipaddress
    try:
        address = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return "unknown"
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def count_today(ip: str, steam_id: str = "", now: float | None = None) -> tuple[int, int]:
    """Count this application. Returns (from this connection today, all today).
    Review 23 Dec 2026: each Steam account counts once a day, so one account
    trying again and again can't use up the day's total for everyone."""
    day = uk_day(now)
    limits = data["verification"].setdefault("web_limits", {})
    for old in [d for d in limits if d != day]:
        limits.pop(old, None)               # yesterday's counts are forgotten
    today = limits.setdefault(day, {"all": 0, "by": {}, "seen": {}})
    seen = today.setdefault("seen", {})
    key = _scramble(connection_of(ip), day)
    who = _scramble("steam:" + str(steam_id), day) if steam_id else ""
    if who and who in seen:
        return seen[who][0], today["all"]   # this Steam account was already counted today
    today["all"] += 1
    today["by"][key] = today["by"].get(key, 0) + 1
    if who:
        seen[who] = [today["by"][key]]
    return today["by"][key], today["all"]


# ---------------------------------------------------------------------------
# Who may apply now, and what the page shows
# ---------------------------------------------------------------------------

def discord_application(steam_id: str) -> tuple[str, dict] | None:
    """The Discord application for this Steam account, if there is one."""
    best = None
    for uid, rec in records().items():
        if rec.get("steam_id") == steam_id:
            if rec.get("status") == "approved":
                return uid, rec
            best = best or (uid, rec)
    return best


def why_not_now(rec: dict, now: float | None = None) -> str | None:
    """The same gate as the Discord button. None = may apply."""
    now = now or time.time()
    status = rec.get("status")
    if status == "approved":
        return "approved"
    if status == "checking" and now - rec.get("submitted_at", 0) < CHECKING_GIVES_UP:
        return "checking"
    if status == "review":
        return "review"
    if status == "denied" and (rec.get("reapply_after") or 0) > now:
        return "denied"
    wait = 30 if status == "fix" else 120
    if now - rec.get("submitted_at", 0) < wait:
        return "wait"
    return None


def discord_wait(steam_id: str, now: float | None = None) -> float:
    """A Discord denial for this Steam account still running: its end, else 0.
    The website keeps the same wait, so a no in Discord can't be skipped here.
    Round 3 (23 Dec 2026): only a denial of someone who PROVED they own this
    Steam account (launcher link) counts. Anybody can type a Steam id into the
    Discord form, so an impostor's no never makes the real owner wait."""
    from storage import is_proven_link
    now = now or time.time()
    players = data.get("players", {})
    ends = [rec.get("reapply_after") or 0 for uid, rec in records().items()
            if rec.get("steam_id") == steam_id and rec.get("status") == "denied"
            and str((players.get(uid) or {}).get("steam_id") or "") == steam_id
            and is_proven_link(players.get(uid) or {})]
    latest = max(ends, default=0)
    return latest if latest > now else 0


def state_of(steam_id: str, now: float | None = None) -> dict:
    """What the website shows. Only what the player may read: never staff
    notes, the evidence or other players.

    Review 23 Dec 2026: only the website's own application counts here. A
    Discord form only has a typed Steam link, so anybody can type another
    player's link there; the player who proved the account through Steam's
    sign-in must never be blocked by that. The one thing carried over is a
    Discord denial's wait (discord_wait)."""
    now = now or time.time()
    rec = store().get(steam_id)
    via = "website"
    if not rec:
        wait = discord_wait(steam_id, now)
        if wait:
            return {"ok": True, "status": "denied", "via": via, "retryAt": int(wait),
                    "reasons": ["An application for this Steam account was turned down in our Discord. "
                                "The same wait applies here."]}
        return {"ok": True, "status": "not_applied"}
    status = rec.get("status") or "not_applied"
    if status == "checking" and now - rec.get("submitted_at", 0) >= CHECKING_GIVES_UP:
        status = "error"
    if status == "error":
        status = "not_applied"
    out = {"ok": True, "status": status, "via": via}
    if status == "denied":
        out["reasons"] = [str(r) for r in rec.get("reasons") or []][:10]
        out["retryAt"] = int(rec.get("reapply_after") or 0)
    if status == "fix":
        out["reasons"] = [str(r) for r in rec.get("fix") or rec.get("reasons") or []][:10]
    if status in ("fix", "not_applied") or (status == "denied" and out["retryAt"] <= now):
        wait = 30 if status == "fix" else 120
        out["nextTryAt"] = int(max(rec.get("submitted_at", 0) + wait, out.get("retryAt", 0)))
    if status == "approved":
        if rec.get("invite_code"):
            out["code"] = rec["invite_code"]
        elif rec.get("invite") == "not_needed":
            out["already"] = True
        else:
            out["codeComing"] = True
    question = rec.get("question")
    if question:
        out["question"] = {"text": question.get("text", ""), "at": int(question.get("at", 0))}
        out["answered"] = bool(rec.get("answer"))
    return out


def player_reasons(decision) -> list:
    return [str(r) for r in decision.deny]


# ---------------------------------------------------------------------------
# Discord bans: someone banned from our server must not get in this way
# ---------------------------------------------------------------------------

_bans: dict = {"at": 0.0, "ids": set()}


async def banned_discord_ids(guild) -> set | None:
    """The server's banned Discord accounts, or None when they can't be read
    (review 23 Dec 2026: then the application goes to staff, never through)."""
    if guild is None:
        return None
    if time.time() - _bans["at"] < BANS_KEPT_FOR:
        return _bans["ids"]
    try:
        ids = {str(entry.user.id) async for entry in guild.bans(limit=None)}
    except (discord.HTTPException, AttributeError) as error:
        botlog.swallowed("verify_web: reading the server's ban list", error)
        return None
    _bans.update(at=time.time(), ids=ids)
    return ids


def discord_accounts_with(steam_id: str) -> set:
    """Discord accounts that applied with, or linked, this Steam account."""
    found = {uid for uid, rec in records().items() if rec.get("steam_id") == steam_id}
    found |= {uid for uid, p in data.get("players", {}).items()
              if isinstance(p, dict) and p.get("steam_id") == steam_id}
    return found


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

class _WebApplicant:
    """Stands in for a Discord member where the invite code request and the
    log lines want one. There is no Discord account."""

    def __init__(self, steam_id: str, name: str):
        self.id = ""
        self.steam_id = steam_id
        # Review 23 Dec 2026: a Steam name like a role tag must not ping
        # anybody: no @ or < > and no markdown survive into staff posts.
        clean = re.sub(r"[@<>*_`~|#\\]", "", str(name or "")).strip()[:32]
        self.name = clean or steam_id
        self.mention = f"**{self.name}** (website, Steam `{steam_id}`)"
        self.display_name = self.name

    def __str__(self):
        return f"{self.name} (website)"


_running: set = set()


def _in_background(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    task.add_done_callback(lambda t: t.cancelled() or not t.exception()
                           or botlog.swallowed("verify_web: background step", t.exception()))


async def apply(cog, guild, steam_id: str, steam_name: str, answers: dict, ip: str) -> dict:
    """Start a check. Returns the page's state at once; the check runs on."""
    if steam_id in _running:
        return state_of(steam_id)
    if discord_wait(steam_id):
        return state_of(steam_id)
    rec = store().setdefault(steam_id, {"steam_id": steam_id})
    blocked = why_not_now(rec)
    if blocked:
        return state_of(steam_id)
    from_here, all_today = count_today(ip, steam_id)
    rec.update({
        "status": "checking",
        "steam_id": steam_id,
        "steam_name": steam_name or rec.get("steam_name"),
        "answers": answers,
        "submitted_at": time.time(),
        "question": None,
        "answer": None,
        "limits": {"fromThisAddress": from_here, "allToday": all_today},
    })
    save_data(data)
    _in_background(cog.tell_host_state(steam_id, _WebApplicant(steam_id, rec.get("steam_name")), "checking"))
    _running.add(steam_id)
    task = asyncio.get_running_loop().create_task(_check(cog, guild, steam_id))
    task.add_done_callback(lambda _t: _running.discard(steam_id))
    return state_of(steam_id)


async def website_extras(cog, guild, steam_id: str, rec: dict, decision, *, first: bool) -> None:
    """What only the website check adds, on the first check and on every
    recheck (review 23 Dec 2026): the daily limits and our Discord's ban list.
    Anything here sends the application to staff; nothing here lets anybody in."""
    extra = []
    limits = rec.get("limits") or {}
    if limits.get("fromThisAddress", 0) > PER_ADDRESS_A_DAY:
        extra.append(f"This is application number {limits['fromThisAddress']} that day from the same internet "
                     f"connection (more than {PER_ADDRESS_A_DAY} always go to staff).")
    if limits.get("allToday", 0) > ALL_A_DAY:
        extra.append(f"Over {ALL_A_DAY} website applications that day, so every one went to staff.")
        if first and limits.get("allToday") == ALL_A_DAY + 1:
            await cog._staff_note(guild, f"\u26A0\uFE0F Over {ALL_A_DAY} applications on the website today. "
                                         "Every further one goes to the review channel.")
    banned_ids = await banned_discord_ids(guild)
    if banned_ids is None:
        extra.append("I could not read our Discord server's ban list, so I can't tell whether this Steam account "
                     "belongs to someone banned there.")
    else:
        banned = discord_accounts_with(steam_id) & banned_ids
        if banned:
            extra.append("This Steam account belongs to " + ", ".join(f"<@{b}>" for b in sorted(banned))
                         + ", who is banned from our Discord server.")
    if extra and decision.outcome in ("approve", "fix"):
        decision.outcome = "review"
    decision.review.extend(extra)


def _version(rec) -> tuple:
    """What a running check must still find before it decides: the same
    application, and no staff decision since it started (round 4, 23 Dec 2026)."""
    return (id(rec), rec.get("submitted_at"), int(rec.get("staff_rev") or 0))


def _still(steam_id: str, version: tuple) -> bool:
    rec = store().get(steam_id)
    return rec is not None and _version(rec) == version


def _staff_decided(rec) -> None:
    """Any staff decision wins over a check that is still running."""
    rec["staff_rev"] = int(rec.get("staff_rev") or 0) + 1


# Checks one person who applied on the website.
async def _check(cog, guild, steam_id: str) -> None:
    uid = PREFIX + steam_id
    rec = store()[steam_id]
    version = _version(rec)
    try:
        ev, decision = await cog.run_checks(uid, steam_id, rec.get("answers") or {})
        if not _still(steam_id, version):
            return  # staff cleared or decided it while the check ran
        rec["steam_name"] = ev.steam_name or rec.get("steam_name")
        await website_extras(cog, guild, steam_id, rec, decision, first=True)
        await outcome(cog, guild, steam_id, ev, decision, version)
        if decision.outcome == "approve" and ev.unanswered() and store().get(steam_id, {}).get("status") == "approved":
            # Like a Discord player: noted, and asked again later (review 23 Dec 2026).
            await cog.let_in_unchecked(guild, uid, ev.unanswered())
    except Exception as error:  # noqa: BLE001 - the page must never wait for ever
        botlog.problem(f"Website verification broke for Steam {steam_id}", error)
        if not _still(steam_id, version):
            return  # staff decided while it ran: their decision stands (review round 4)
        rec.update({"status": "error", "submitted_at": 0})
        save_data(data)
        await cog._staff_note(guild, f"\u26A0\uFE0F **Website verification broke** for Steam `{steam_id}`: "
                                     f"`{error!r}`. They can try again on the website.")


async def outcome(cog, guild, steam_id: str, ev, decision, version: tuple | None = None) -> None:
    # Round 4: looked at again here, with no wait between this look and the saving below
    # (approve and deny save before their first wait), so a staff decision made while
    # the check ran always wins.
    if version is not None and not _still(steam_id, version):
        botlog.decision("verification", f"website application, Steam {steam_id}: staff decided while the "
                                        "check ran, so the check's result was dropped")
        return
    rec = store()[steam_id]
    rec["evidence"] = ev.to_dict()
    rec["reasons"] = decision.reasons()
    applicant = _WebApplicant(steam_id, rec.get("steam_name"))
    botlog.decision("verification", f"website application, Steam {steam_id}: "
                    f"{OUTCOME_WORD.get(decision.outcome, decision.outcome)}. Reasons: "
                    + clip("; ".join(str(r) for r in decision.reasons()) or "none given", 800))
    if decision.outcome == "approve":
        await approve(cog, guild, steam_id, "automatic")
    elif decision.outcome == "deny":
        await deny(cog, guild, steam_id, decision.deny, "automatic")
    elif decision.outcome == "fix":
        rec.update({"status": "fix", "fix": list(decision.fix), "decided_at": time.time(), "decided_by": "automatic"})
        save_data(data)
        await cog.tell_host_state(steam_id, applicant, "fix")
    else:
        rec.update({"status": "review", "decided_at": None, "decided_by": None})
        save_data(data)
        await cog.tell_host_state(steam_id, applicant, "staff")
        await post_review(cog, guild, applicant, ev, decision, rec)
    if decision.outcome != "review":
        await cog.log(guild, applicant, ev, decision, rec.get("answers"))


# ---------------------------------------------------------------------------
# Staff decisions (the review buttons send web applicants here)
# ---------------------------------------------------------------------------

# Lets a website applicant in.
async def approve(cog, guild, steam_id: str, by) -> str:
    rec = store().get(steam_id)
    if rec is None:
        return "There's no website application for that Steam account any more."
    if rec.get("status") == "approved" and rec.get("invite") in ("sent", "not_needed"):
        if not isinstance(by, str):
            await cog.close_review(guild, rec, "approved", by)
        return "They're already approved and have their code (or need none)."
    # Review 23 Dec 2026: approved while the host was down, so no code yet: approving again asks for it again.
    rec.update({"status": "approved", "decided_at": time.time(),
                "decided_by": by if isinstance(by, str) else str(by.id), "reapply_after": None})
    if not isinstance(by, str):
        _staff_decided(rec)
    save_data(data)
    if not isinstance(by, str):
        await cog.close_review(guild, rec, "approved", by)
    applicant = _WebApplicant(steam_id, rec.get("steam_name"))
    invite = await cog.fetch_invite(applicant, rec)
    code = invite.get("code")
    if code and CODE_SHAPE.fullmatch(code):
        rec["invite_code"] = code
        rec["invite"] = "sent"
        rec["web_mark"] = bool(invite.get("via_web"))
    elif invite.get("already"):
        rec["invite"] = "not_needed"
    elif invite.get("waiting"):
        # The host hasn't said it knows website codes yet: asked again when they look.
        rec["invite"] = "needed"
        rec["code_tried_at"] = time.time()
    else:
        rec["invite"] = "needed"
        await cog._staff_note(guild, f"\u26A0\uFE0F Website applicant {applicant.mention} was approved but no invite "
                                     f"code could be made: {invite.get('error', 'no reason given')}. Their page says "
                                     "the code is on its way; run `/cs verify sendcode` once the host answers.")
    save_data(data)
    if not isinstance(by, str):
        await cog._log_line(guild, f"\u2705 Website applicant {applicant.mention} was **approved by hand** by "
                                   f"{by.mention}. Invite code: {rec['invite']}.")
    return f"Approved {applicant.mention}. Their code shows on their verify page when they sign in."


CODE_RETRY_SECONDS = 120
_code_running: set = set()


async def retry_code(cog, steam_id: str) -> bool:
    """An approved website player whose code could not be made yet: ask again, at
    most every 2 minutes, quietly. True when they now have one (or need none)."""
    rec = store().get(steam_id)
    if not rec or rec.get("status") != "approved" or rec.get("invite") != "needed" or steam_id in _code_running:
        return False
    if time.time() - float(rec.get("code_tried_at") or 0) < CODE_RETRY_SECONDS:
        return False
    _code_running.add(steam_id)
    try:
        rec["code_tried_at"] = time.time()
        invite = await cog.fetch_invite(_WebApplicant(steam_id, rec.get("steam_name")), rec)
        code = invite.get("code")
        if store().get(steam_id) is not rec or rec.get("status") != "approved":
            return False
        if code and CODE_SHAPE.fullmatch(code):
            rec.update(invite_code=code, invite="sent", web_mark=bool(invite.get("via_web")))
        elif invite.get("already"):
            rec["invite"] = "not_needed"
        save_data(data)
        return rec["invite"] != "needed"
    finally:
        _code_running.discard(steam_id)


async def ensure_web_mark(steam_id: str) -> bool:
    """Round 3: a website player whose code was made without the "verified on our
    website" mark (an older host) gets it added later through POST /v1/bot/web-verified,
    with the code the host made for exactly that Steam account as proof. Only for
    applications made HERE on the website, so a Discord check never gets the skip.
    At most every 2 minutes; a refusal (409) is final. True once the mark is there."""
    rec = store().get(steam_id)
    if not rec or rec.get("status") != "approved" or rec.get("invite") != "sent":
        return False
    if rec.get("web_mark") or rec.get("web_mark_refused"):
        return bool(rec.get("web_mark"))
    code = str(rec.get("invite_code") or "")
    if not CODE_SHAPE.fullmatch(code) or time.time() - float(rec.get("mark_tried_at") or 0) < CODE_RETRY_SECONDS:
        return False
    import host_api
    if await host_api.has("web_verified_later") is not True:
        return False
    rec["mark_tried_at"] = time.time()
    ok, answer, problem = await host_api.call("POST", "web-verified", {"steamId": steam_id, "code": code}, quiet=True)
    if ok:
        rec["web_mark"] = True
    elif str(problem).startswith(host_api.REFUSED_409):
        rec["web_mark_refused"] = True
        botlog.event(f"Website verification: the host refused the website mark for Steam {steam_id}: {problem}")
    save_data(data)
    return bool(rec.get("web_mark"))


# Refuses a website applicant.
async def deny(cog, guild, steam_id: str, reasons: list, by) -> str:
    rec = store().get(steam_id)
    if rec is None:
        return "There's no website application for that Steam account any more."
    hours = int(vconf().get("reapply_hours", 24))
    rec.update({"status": "denied", "decided_at": time.time(), "reasons": list(reasons),
                "decided_by": by if isinstance(by, str) else str(by.id),
                "reapply_after": time.time() + hours * 3600, "invite_code": None})
    if not isinstance(by, str):
        _staff_decided(rec)
    save_data(data)
    applicant = _WebApplicant(steam_id, rec.get("steam_name"))
    await cog.tell_host_state(steam_id, applicant, "denied", rec["reapply_after"])
    if not isinstance(by, str):
        await cog.close_review(guild, rec, "denied", by)
        await cog._log_line(guild, f"\u274C Website applicant {applicant.mention} was **denied by hand** by "
                                   f"{by.mention}: " + clip("; ".join(str(r) for r in reasons), 600))
    return f"Denied {applicant.mention}. They see the reason on their verify page."


# Checks a website applicant again.
async def recheck(cog, guild, steam_id: str) -> str:
    rec = store().get(steam_id)
    if rec is None:
        return "There's no website application for that Steam account any more."
    if steam_id in _running:
        return "They're being checked right now. Try again in a few minutes."
    _running.add(steam_id)
    try:
        version = _version(rec)
        ev, decision = await cog.run_checks(PREFIX + steam_id, steam_id, rec.get("answers") or {})
        if not _still(steam_id, version):
            return "Staff decided while the recheck ran, so that decision stands."
        await website_extras(cog, guild, steam_id, rec, decision, first=False)
        if not _still(steam_id, version):
            return "Staff decided while the recheck ran, so that decision stands."
        if decision.outcome == "review":
            rec["evidence"] = ev.to_dict()
            rec["reasons"] = decision.reasons()
            save_data(data)
            return "Rechecked. It still needs a manual decision."
        if rec.get("review_message_id"):
            await cog.close_review(guild, rec, "rechecked", "automatic recheck")
            rec["review_message_id"] = None
        if not _still(steam_id, version):
            return "Staff decided while the recheck ran, so that decision stands."
        await outcome(cog, guild, steam_id, ev, decision, version)
        if not _still(steam_id, version) and rec.get("decided_by") != "automatic":
            return "Staff decided while the recheck ran, so that decision stands."
        if decision.outcome == "approve" and ev.unanswered():
            await cog.let_in_unchecked(guild, PREFIX + steam_id, ev.unanswered())
        return f"Rechecked. Result: {OUTCOME_WORD[decision.outcome]}."
    finally:
        _running.discard(steam_id)


# Sends a website applicant's report to staff.
async def post_review(cog, guild, applicant, ev, decision, rec) -> None:
    from cogs.verify_report import evidence_embed
    channel = guild.get_channel(vconf().get("review_channel_id") or 0) if guild else None
    if channel is None:
        if guild is not None:
            await cog._staff_note(guild, f"\u26A0\uFE0F Website applicant {applicant.mention} needs a manual review, "
                                         "but the review channel can't be found. Run `/cs verify pending`.")
        return
    embed = evidence_embed(ev, decision, rec.get("answers"), clip(f"Manual review (website): {applicant.name}", 256))
    embed.set_footer(text=f"Applied on the website, no Discord. Steam {applicant.steam_id}")
    rid = vconf().get("reviewer_role_id") or data["config"].get("staff_role_id")
    ping = f"<@&{rid}> " if rid else ""
    try:
        msg = await channel.send(
            content=f"{ping}{applicant.mention} applied **on the website** and is waiting for a manual review. "
                    "They have no Discord: use **Ask a question** to reach them.",
            embed=embed, view=WebReviewView(cog),
            allowed_mentions=discord.AllowedMentions(roles=True, users=False))
    except discord.HTTPException as error:
        botlog.problem(f"Website verification: the review for Steam {applicant.steam_id} could not be posted", error)
        # Round 3: staff must hear, or the player waits for ever.
        await cog._staff_note(guild, f"\u26A0\uFE0F The review card for website applicant {applicant.mention} could not "
                                     f"be posted in the review channel ({error}). Run `/cs verify pending` and decide "
                                     "it with `/cs verify approve`, `deny` or `recheck` and their Steam id.")
        return
    old = rec.get("review_message_id")
    if old:
        data["verification"]["review_messages"].pop(str(old), None)
    rec["review_message_id"] = msg.id
    data["verification"]["review_messages"][str(msg.id)] = PREFIX + applicant.steam_id
    save_data(data)


# ---------------------------------------------------------------------------
# Asking the player a question, when there is no Discord to DM
# ---------------------------------------------------------------------------

# The form staff use to ask a website applicant something.
class QuestionModal(discord.ui.Modal, title="Ask the player a question"):
    text = discord.ui.TextInput(label="Your question (the player sees this)", style=discord.TextStyle.paragraph,
                                max_length=500)

    def __init__(self, steam_id: str, message):
        super().__init__()
        self.steam_id, self.message = steam_id, message

    # Sends the question to the website.
    async def on_submit(self, interaction: discord.Interaction):
        rec = store().get(self.steam_id)
        if rec is None or rec.get("status") != "review":
            await interaction.response.send_message("That application isn't waiting for a review any more.",
                                                    ephemeral=True)
            return
        rec["question"] = {"text": self.text.value.strip(), "by": str(interaction.user.id), "at": int(time.time())}
        rec["answer"] = None
        save_data(data)
        botlog.decision("verification", f"{botlog.who(interaction.user)} asked website applicant {self.steam_id} a question")
        await interaction.response.send_message(
            "Asked. It shows on their verify page the next time they sign in, and their answer is posted here.",
            ephemeral=True)
        try:
            await self.message.reply(f"\u2753 {interaction.user.mention} asked: {clip(self.text.value, 1500)}",
                                     allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("verify_web: noting the question under the report", error)


# The buttons under a website applicant's report.
def _review_view_class():
    from cogs.verify_forms import ReviewView

    class _WebReviewView(ReviewView):
        """The usual three buttons and "Ask a question", for website applicants."""

        @discord.ui.button(label="Ask a question", style=discord.ButtonStyle.primary, custom_id="csverify:webask")
        async def ask(self, interaction: discord.Interaction, button: discord.ui.Button):
            uid = await self._target(interaction)
            if not uid:
                return
            if not is_web(uid):
                await interaction.response.send_message("This applicant has Discord: message them there.",
                                                        ephemeral=True)
                return
            await interaction.response.send_modal(QuestionModal(steam_of(uid), interaction.message))

    return _WebReviewView


def WebReviewView(cog):  # noqa: N802 - built late so verify_forms is loaded first
    return _review_view_class()(cog)


async def post_answer(guild, steam_id: str, text: str) -> bool:
    rec = store().get(steam_id)
    if rec is None or not rec.get("question") or rec.get("status") != "review" or rec.get("answer"):
        return False   # review 23 Dec 2026: one answer per question
    rec["answer"] = {"text": text, "at": int(time.time())}
    save_data(data)
    channel = guild.get_channel(vconf().get("review_channel_id") or 0) if guild else None
    mid = rec.get("review_message_id")
    if channel is not None and mid:
        try:
            msg = await channel.fetch_message(mid)
            await msg.reply(f"\U0001F4AC The player answered: {clip(text, 1500)}",
                            allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("verify_web: posting the player's answer", error)
    return True


# ---------------------------------------------------------------------------
# The routes the website calls
# ---------------------------------------------------------------------------

def _clean(text, limit: int) -> str:
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", str(text or ""))
    return text.strip()[:limit]


# The web addresses the website calls for all this.
def routes(cog) -> list:
    def guild():
        gid = data.get("config", {}).get("guild_id")
        g = cog.bot.get_guild(int(gid)) if gid else None
        return g or (cog.bot.guilds[0] if cog.bot.guilds else None)

    def refused(request):
        if not bearer_ok(request, web_token()):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        return None

    # The website sends an application: starts the check.
    async def handle_apply(request: web.Request) -> web.Response:
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        steam_id = str(body.get("steamId") or "")
        if not STEAM_ID.fullmatch(steam_id):
            return web.json_response({"ok": False, "error": "bad_steam_id"}, status=400)
        if not vconf().get("verified_role_id") or not vconf().get("review_channel_id"):
            return web.json_response({"ok": False, "error": "not_set_up"}, status=503)
        raw = body.get("answers") if isinstance(body.get("answers"), dict) else {}
        answers = {
            "steam": f"https://steamcommunity.com/profiles/{steam_id}",
            "faceit": _clean(raw.get("faceit"), 100),
            "fastcup": _clean(raw.get("fastcup"), 200),
            "found": _clean(raw.get("found"), 200),
            "hopes": _clean(raw.get("hopes"), 1000),
            "via": "website",
        }
        if not answers["found"] or not answers["hopes"]:
            return web.json_response({"ok": False, "error": "missing_answers"}, status=400)
        state = await apply(cog, guild(), steam_id, _clean(body.get("steamName"), 64), answers,
                            _clean(body.get("ip"), 64))
        return web.json_response(state)

    async def handle_state(request: web.Request) -> web.Response:
        if (no := refused(request)) is not None:
            return no
        steam_id = (request.query.get("steamId") or "").strip()
        if not STEAM_ID.fullmatch(steam_id):
            return web.json_response({"ok": False, "error": "bad_steam_id"}, status=400)
        rec = store().get(steam_id)
        if rec and rec.get("status") == "approved" and rec.get("invite") == "needed":
            await retry_code(cog, steam_id)
        if rec and rec.get("status") == "approved" and rec.get("invite") == "sent" and not rec.get("web_mark"):
            await ensure_web_mark(steam_id)
        return web.json_response(state_of(steam_id))

    async def handle_answer(request: web.Request) -> web.Response:
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        steam_id = str(body.get("steamId") or "")
        text = _clean(body.get("text"), MAX_ANSWER)
        if not STEAM_ID.fullmatch(steam_id) or not text:
            return web.json_response({"ok": False, "error": "bad_request"}, status=400)
        if not await post_answer(guild(), steam_id, text):
            return web.json_response({"ok": False, "error": "no_question"}, status=409)
        return web.json_response(state_of(steam_id))

    return [("POST", "/v1/verify/web/apply", handle_apply),
            ("GET", "/v1/verify/web/state", handle_state),
            ("POST", "/v1/verify/web/answer", handle_answer)]
