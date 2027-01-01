"""
The automatic "here is the new update" message for players who have been away.
NOT a cog: cogs/comeback.py sends it. Written 20 Dec 2026.

OFF until staff run `/cs comeback news text:auto` AND come-back messages are on.

The update's name comes from the newest post on our News page (news.json on our
website). The "best bits" are a short line staff type for that post:
`/cs comeback news text:auto three loadouts, 40 new music kits, ...`. Without
one the message leaves them out.

Who gets it: players who have finished a match before and whose last match was 21 to 180 days ago, before
that update came out. Each update is sent to a player at most once, and a
player gets at most one in 28 days.
"""
from __future__ import annotations

import datetime

NEWS_URL = "https://example.com/news.json"

# THE NAME THE MESSAGE IS WRITTEN IN. Only here. Empty ("") = from
# "CS:GO Project" instead of a person.
SENDER = "the owner"

# The launcher's own welcome back reward (kWelcomeBackCents = 62500 US cents in
# src/inventory_bonuses.cpp): paid on the first rated match a player finishes
# after 7 days or more without one. Change it here when it changes there, and
# make it "" if it is ever switched off.
REWARD = "£500 ($625) of in-game money"

AWAY_FROM_DAYS = 21
AWAY_UNTIL_DAYS = 180
LONG_AWAY_DAYS = 43           # from here on they get the "been a while" version
DAYS_BETWEEN_NEWS = 28
BUSY_HOURS_UK = (16, 21)     # when most matches are played
SETTLE_HOURS = 20            # a new post waits until the next evening, so a typing mistake can be put right first
NEWS_OLD_AFTER_DAYS = 60     # older than this is not news any more
DAY = 86400

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")


def _clip(text, size: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 3].rstrip(" ,.") + "..."


def month_start(date_text: str) -> int:
    """The first second of "December 2026", or 0 when it can't be read."""
    words = str(date_text or "").lower().split()
    if len(words) < 2 or words[-2] not in MONTHS or not words[-1].isdigit() or len(words[-1]) != 4:
        return 0
    return int(datetime.datetime(int(words[-1]), MONTHS.index(words[-2]) + 1, 1,
                                 tzinfo=datetime.timezone.utc).timestamp())


def newest_item(feed) -> dict | None:
    """The newest post, or None when the answer is not a feed we can use."""
    items = feed.get("items") if isinstance(feed, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    item = items[0]
    if not all(str(item.get(key) or "").strip() for key in ("id", "title")):
        return None
    return {"id": str(item["id"])[:100], "title": _clip(item["title"], 100), "month": month_start(item.get("date"))}


def remember(settings: dict, item: dict, now: float) -> dict:
    """When the bot first saw this post. The first one it ever sees was there
    before, so the start of its month is used; a later one came out just now."""
    seen = settings.setdefault("news_seen", {})
    if item["id"] not in seen:
        seen[item["id"]] = {"at": int(now), "out": int(item["month"] if not seen else now)}
    return seen[item["id"]]


def is_current(first_seen: dict, now: float) -> bool:
    """Out long enough to be checked, and still news."""
    return (first_seen["out"] > 0 and now - first_seen["at"] >= SETTLE_HOURS * 3600
            and now - first_seen["out"] <= NEWS_OLD_AFTER_DAYS * DAY)


def plan_news(links: dict, last_played: dict, settings: dict, now: float, item_id: str, out_at: float) -> list:
    """Who gets the message about this update, as (discord_id, "update",
    lastMatchAt), the ones who left most recently first. Pure."""
    plan = []
    opted_out = set(settings.get("opted_out", []))
    for uid, steam_id in links.items():
        last_match = last_played.get(steam_id)
        if uid in opted_out or not last_match or last_match >= out_at:
            continue
        if not AWAY_FROM_DAYS * DAY <= now - last_match <= AWAY_UNTIL_DAYS * DAY:
            continue
        if now - settings.get("last_sent", {}).get(uid, 0) < DAYS_BETWEEN_NEWS * DAY:
            continue
        if settings.get("sent_for", {}).get(uid, {}).get("update") == item_id:
            continue
        plan.append((uid, "update", last_match))
    return sorted(plan, key=lambda row: -row[2])


def best_line(settings: dict, item: dict) -> str:
    """The "best bits" staff typed for this very post, or "" when there are none.

    Nothing is made up from the post itself: the bot can't tell whether
    something in it has been switched off since, or is for Supporters only."""
    best = settings.get("news_best") or {}
    return str(best.get("text") or "") if best.get("id") == item["id"] else ""


def clean_best(line: str) -> str:
    return _clip(line, 200).rstrip(" .")


def busy_times(now: float, uk: datetime.datetime) -> tuple[str, str]:
    """4pm and 9pm UK today as Discord time stamps: every player sees their
    own clock. uk is the UK time at `now`."""
    midnight = int(now) - (uk.hour * 3600 + uk.minute * 60 + uk.second)
    return tuple(f"<t:{midnight + hour * 3600}:t>" for hour in BUSY_HOURS_UK)


def text(name: str, item: dict, best: str, away_days: float, times: tuple[str, str]) -> str:
    """Marketing's words (20 Dec 2026). Two versions, by how long they were away."""
    name = _clip(name, 40)
    out = f"**{item['title']}** is out." + (f" The best bits: {best}." if best else "")
    if away_days < LONG_AWAY_DAYS:
        hello = f"{SENDER} here from CS:GO Project" if SENDER else "CS:GO Project here"
        parts = [f"Hiya {name}, {hello}.",
                 f"Not seen you in a match for a few weeks, so here's what you've missed. {out}",
                 f"There's also {REWARD} waiting for you. Just finish one ranked match and it's yours." if REWARD else "",
                 f"{times[0]} to {times[1]} your time is when it's easiest to get a game. "
                 "Open the app, let it update and press search."]
    else:
        hello = f"it's {SENDER} from CS:GO Project" if SENDER else "it's CS:GO Project"
        parts = [f"Hiya {name}, {hello}. Been a while!",
                 f"No hard feelings, life gets busy. We've kept at it though, and {out}",
                 "Fancy one match to see what you think?"
                 + (f" Finish a ranked one and you get {REWARD} for coming back." if REWARD else ""),
                 f"Try {times[0]} to {times[1]} your time, that's when most people are on. "
                 "Open the app, let it update and press search."]
    parts.append(f"Don't want these? Press \"Stop these messages\" below and {'I' if SENDER else 'we'}'ll leave you be.")
    return "\n\n".join(part for part in parts if part)
