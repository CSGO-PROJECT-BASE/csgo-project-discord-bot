"""
Small pieces every part of the Discord league teams shares: the settings and
records in data.json, team names, and who is linked. NOT a cog. Split out of
cogs/league.py on 19 Dec 2026.
"""
from __future__ import annotations

import re

from cogs import live_info
from cogs.supporter_roles import is_proven_link
from storage import data


def conf() -> dict:
    section = data.setdefault("league", {})
    section.setdefault("category_ids", [])
    section.setdefault("board_channel_id", None)
    section.setdefault("board_message_id", None)
    section.setdefault("board_hash", "")
    # team id (str) -> {"name", "role_id", "channel_id", "granted": [discord ids],
    #   "asked": [steam ids], "hours_message_id", "hours_hash", "missing_since"}
    section.setdefault("teams", {})
    # Discord id (str) -> {"days": [0=Mon..6], "from": hour, "to": hour, "utc_offset": hours}
    section.setdefault("player_hours", {})
    section.setdefault("last_ping", {})     # team id -> unix time of the last search ping
    section.setdefault("searching", [])     # team ids that were searching last time
    section.setdefault("held_removals", False)
    return section


clean_name = live_info.clean_name


def channel_slug(name: str, team_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:80]
    return slug or f"team-{team_id}"


def role_name(name: str) -> str:
    return ("Team: " + " ".join(str(name or "").split()))[:100]


def proven_links() -> dict:
    """Steam id -> Discord id (str), launcher-proven links only."""
    links = {}
    for uid, player in data["players"].items():
        # The same rule as the supporter roles, including links made through
        # the launcher before the "proven" mark existed.
        if is_proven_link(player):
            links[str(player["steam_id"])] = str(uid)
    return links


def typed_links() -> set:
    """Steam ids that are linked but NOT proven: typed into /cs link or the
    join form. The launcher shows these as connected too, so the player has
    to press Disconnect and then Connect Discord there to prove the link."""
    return {str(p["steam_id"]) for p in data["players"].values()
            if isinstance(p, dict) and p.get("steam_id") and not is_proven_link(p)}
