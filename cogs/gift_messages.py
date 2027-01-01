"""
What the bot privately tells somebody who won a membership (24 Dec 2026): in
the 5v5 cup, the 2v2 cup, the Major or a giveaway.

Only words and choices, no Discord and no web calls, so it is easy to test.
cogs/supporter_roles.py asks the website for the gifts (listGifts), sends what
plan_messages returns and remembers it.

Each gift is told once. A saved Major month (the winner already pays) is told
once more when it starts. The website's rules for gifts are in
server/lib/giftRules.js.
"""
from __future__ import annotations

from datetime import date

ROLE_NAMES = {"donator": "Supporter", "supporter": "Supporter+"}
ORDER = {"donator": 0, "supporter": 1}

# Gifts older than this are not told about for the first time: the first time
# this runs, older gifts must not get a message out of the blue.
NEW_FOR_SECONDS = 3 * 24 * 60 * 60


def prize_place(ref: str) -> str:
    ref = str(ref or "")
    if ref.startswith("cup5v5-"):
        return "the 5v5 cup"
    if ref.startswith("cup2v2-"):
        return "the 2v2 cup"
    if ref.startswith("major-"):
        return "the Major"
    return "our giveaway"


def nice_day(day: str) -> str:
    """'2027-01-13' -> '13 January 2027'"""
    d = date.fromisoformat(str(day))
    return f"{d.day} {d:%B %Y}"


def gift_key(gift: dict) -> str:
    return f"{gift.get('ref')}:{gift.get('steamId')}"


def told_by_the_giveaway(key: str, giveaways: dict) -> bool:
    """True for a win in one of the bot's own membership giveaways: that
    winner hears it from cogs/giveaway_membership.py, so not here as well."""
    ref, _, steam = str(key).rpartition(":")
    if not ref.startswith("giveaway-"):
        return False
    winners = ((giveaways or {}).get(ref[len("giveaway-"):]) or {}).get("members") or {}
    return any(r.get("steam") == steam and r.get("state") in ("waiting", "held", "given") for r in winners.values())


def won_text(gift: dict, others: list) -> str:
    """The first message about a gift. others: the same player's other gifts."""
    name = ROLE_NAMES[gift["role"]]
    place = prize_place(gift["ref"])
    state = gift.get("state")
    if state == "saved":
        return (f"You won a free month of **{name}** in {place}. Your free month is saved. It starts when the "
                "membership you pay for ends. Nothing changes in what Patreon charges you.")
    if state == "waiting":
        ahead = next((o for o in others if o.get("state") == "running"), None)
        when = f", when your {ROLE_NAMES[ahead['role']]} ends," if ahead else ""
        return (f"You won **{name}** in {place}. It starts on {nice_day(gift['start'])}{when} and runs until the end "
                f"of {nice_day(gift['until'])}.")
    text = (f"You won **{name}** in {place}. It runs until the end of {nice_day(gift['until'])} and then ends by "
            "itself.")
    lower = next((o for o in others if o.get("state") == "waiting" and ORDER[o["role"]] < ORDER[gift["role"]]
                  and o.get("createdAt", 0) < gift.get("createdAt", 0)), None)
    if lower:
        text += (f" The days you had left of {ROLE_NAMES[lower['role']]} are not lost: they go on from "
                 f"{nice_day(lower['start'])}.")
    return text


def started_text(gift: dict) -> str:
    return (f"Your free month of **{ROLE_NAMES[gift['role']]}** from {prize_place(gift['ref'])} has started. It runs "
            f"until the end of {nice_day(gift['until'])} and then ends by itself.")


def plan_messages(gifts, told: dict, now: int) -> list:
    """[(key, steam_id, text, what to remember)] for everything still to say.

    told: {key: "won" | "saved"}. "saved" means a second message follows when
    the gift starts."""
    by_player: dict = {}
    good = []
    for gift in gifts or []:
        if (isinstance(gift, dict) and gift.get("role") in ROLE_NAMES
                and gift.get("state") in ("running", "waiting", "saved") and gift.get("steamId") and gift.get("ref")):
            good.append(gift)
            by_player.setdefault(str(gift["steamId"]), []).append(gift)
    out = []
    for gift in good:
        key = gift_key(gift)
        steam = str(gift["steamId"])
        before = told.get(key)
        if before is None:
            if now - int(gift.get("createdAt") or 0) > NEW_FOR_SECONDS:
                continue
            others = [g for g in by_player[steam] if g is not gift]
            out.append((key, steam, won_text(gift, others), "saved" if gift["state"] == "saved" else "won"))
        elif before == "saved" and gift["state"] == "running":
            out.append((key, steam, started_text(gift), "won"))
        elif before == "won" and gift["state"] == "saved":
            # They started paying again: the days left are saved again, and
            # they hear it when the gift goes on.
            out.append((key, steam, None, "saved"))
    return out
