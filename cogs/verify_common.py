"""
Small pieces every part of join verification shares: the /cs verify command
group, the settings and records in data.json, the wording tables, and a few
text helpers. NOT a cog. Split out of cogs/verification.py on 19 Dec 2026.
"""
from __future__ import annotations

import asyncio
import re

import discord
from discord import app_commands

from shared import cs
from storage import data, is_moderator
from cogs import verify_sources as vs

verify_group = app_commands.Group(name="verify", description="Join verification", parent=cs)

COLOUR = {
    "approve": discord.Color.green(),
    "review": discord.Color.gold(),
    "deny": discord.Color.red(),
    "fix": discord.Color.blue(),
}

INVITE_WORD = {"sent": "sent", "not_needed": "not needed (already has a launcher account)", "needed": "still needed"}

OUTCOME_WORD = {"approve": "Approved", "review": "Needs manual review", "deny": "Denied", "fix": "Needs a fix from the player"}

NA_WORDS = {"", "n/a", "na", "none", "no", "-", "nope", "dont have", "don't have"}

# Jobs started with _in_background(). Kept here so they are not garbage
# collected before they finish.
_BACKGROUND_JOBS: set = set()


def _in_background(coro) -> None:
    """Run a side job (a staff log message, a DM copy) alongside, so the
    player's reply does not wait for it. Errors are printed, never raised."""
    async def guarded():
        try:
            await coro
        except Exception as error:  # noqa: BLE001
            print(f"Verification side job failed: {error!r}")
    task = asyncio.create_task(guarded())
    _BACKGROUND_JOBS.add(task)
    task.add_done_callback(_BACKGROUND_JOBS.discard)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def vconf() -> dict:
    return data["verification"]["config"]


def records() -> dict:
    return data["verification"]["records"]


# The limits from the settings.
def thresholds() -> vs.Thresholds:
    c = vconf()
    return vs.Thresholds(
        premier_min=int(c["premier_min"]),
        faceit_min_level=int(c["faceit_min_level"]),
        # 13 Dec 2026: FastCup CS2 5v5 rating, set with /cs verify settings.
        fastcup_min=int(c.get("fastcup_min", 750)),
        # 14 Dec 2026: Esplay (Esportal's successor) rating, read from Leetify.
        esplay_min=int(c.get("esplay_min", 1)),
        min_hours=float(c["min_hours"]),
        # 20 Dec 2026: the cheater check is not a requirement, so a 0 here does
        # not switch it off. It means the normal line (75).
        trust_review_at=float(c["trust_review_at"]) or vs.Thresholds.trust_review_at,
        review_unknown_trust=bool(c["review_unknown_trust"]),
        # 7 Oct 2026: a new rule staff can switch on with /cs verify settings.
        # It is OFF unless they do: with it on, every player CSTracker cannot
        # answer for (not listed, or csst.at down) goes to a manual review,
        # and the owner wants the bot, not moderators, to be the gate.
        review_unknown_vaclive=bool(c.get("review_unknown_vaclive", False)),
        # 20 Dec 2026: off is the owner's choice ("just notify for now"): they are
        # let in and the mods get a notice (cogs/verify_recheck.py, OwedChecks).
        review_no_answer=bool(c.get("review_no_answer", False)),
        # 17 Oct 2026: set with /cs crossban settings, not /cs verify settings.
        crossban_deny=data.get("crossban", {}).get("verify_action") == "deny",
    )


def clean_faceit(raw: str) -> str | None:
    raw = (raw or "").strip()
    if raw.lower() in NA_WORDS:
        return None
    m = re.search(r"faceit\.com/(?:[a-z]{2}/)?players/([^/?#\s]+)", raw, re.I)
    return m.group(1) if m else raw.split()[0][:40]


def bullet(lines) -> str:
    return "\n".join(f"- {line}" for line in lines) or "- (none)"


def clip(text: str, limit: int = 1024) -> str:
    text = text or "(blank)"
    return text if len(text) <= limit else text[: limit - 3] + "..."


def is_reviewer(member: discord.Member) -> bool:
    if member.guild_permissions.administrator or is_moderator(member.guild, member):
        return True
    rid = vconf().get("reviewer_role_id")
    return bool(rid) and any(r.id == rid for r in member.roles)


def find_other_user_with_steam(steam_id: str, uid: str) -> str | None:
    """Another Discord account already approved, waiting, or linked with
    this Steam account (the usual sign of an alt or a borrowed account)."""
    for other, rec in records().items():
        if other != uid and rec.get("steam_id") == steam_id and rec.get("status") in ("approved", "review", "checking"):
            return other
    # 22 Dec 2026: an application made on the website for the same Steam account.
    web_rec = data["verification"].get("web", {}).get(steam_id)
    if (web_rec and uid != f"web:{steam_id}"
            and web_rec.get("status") in ("approved", "review", "checking")):
        return f"web:{steam_id}"
    # 7 Oct 2026: only a link PROVEN through the launcher counts here. Anyone
    # can type any Steam id into /cs link, and doing that with somebody else's
    # account used to push that person's application to a manual review as a
    # "duplicate". Typed links prove nothing everywhere else in the bot
    # (roles, team channels, name sync), and now here too. Applications made
    # with the same Steam account are still caught by the loop above.
    from cogs.supporter_roles import is_proven_link
    for other, player in data["players"].items():
        if other != uid and player.get("steam_id") == steam_id and is_proven_link(player):
            return other
    return None
