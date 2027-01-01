"""
What /cs live remembers (data.json "live_info") and the channels it was told
to use. NOT a cog. Split out of cogs/live_info.py on 19 Dec 2026.
"""
from __future__ import annotations

import discord

from storage import data


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# The settings of this part, with new ones filled in.
def conf() -> dict:
    section = data.setdefault("live_info", {})
    section.setdefault("auto_made", False)
    section.setdefault("category_id", None)
    section.setdefault("counter_ids", {})       # "online" | "searching" | "servers" -> channel id
    section.setdefault("daily_channel_id", None)
    section.setdefault("daily_posted_for", None)
    section.setdefault("graph_channel_id", None)
    section.setdefault("graph_message_id", None)
    section.setdefault("graph_posted_week", None)
    section.setdefault("alerts_channel_id", None)
    section.setdefault("updates_channel_id", None)
    section.setdefault("last_version", None)
    section.setdefault("pug_min_searching", 6)
    section.setdefault("pug_gap_minutes", 45)
    section.setdefault("pug_last_ping", 0)
    section.setdefault("region_role_ids", {})   # continent -> role id
    section.setdefault("region_granted", {})    # Discord id (str) -> continent the BOT gave
    return section


def alerts_channel(guild):
    """Where match pings and league pings go (also used by cogs/league.py)."""
    return guild.get_channel(conf().get("alerts_channel_id") or 0) if guild else None


def updates_channel(guild):
    channel = guild.get_channel(conf().get("updates_channel_id") or 0)
    if channel is None:
        channel = discord.utils.get(guild.text_channels, name="updates")
    return channel
