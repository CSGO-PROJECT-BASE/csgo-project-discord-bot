"""
The channels reviews and feedback use: finding or making the staff
notifications channel (other cogs use that one too), the review score channel,
and where #leave-feedback goes. NOT a cog. Split out of cogs/feedback.py on
19 Dec 2026.
"""
from __future__ import annotations

import os
import re

import discord

import botlog
from cogs import live_info, set_roles
from storage import MODERATOR_ROLE_ID, OWNER_ROLE_ID, data, save_data
from cogs.feedback_common import conf

STAFF_CHANNEL_NAME = "staff-notifications"

# Our staff notifications channel (given 2 Nov 2026). Used until staff pick
# another with /cs live feedback staff_channel.
DEFAULT_STAFF_CHANNEL_ID = int(os.getenv("STAFF_CHANNEL_ID") or 100000000000000006)  # put your own ID in .env


# ---------------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------------

def staff_overwrites(guild) -> dict:
    over = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                              read_message_history=True),
    }
    staff = guild.get_role(data["config"].get("staff_role_id") or 0)
    if staff is not None:
        over[staff] = discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=True)
    return over


def _looks_like_staff_notifications(name: str) -> bool:
    plain = re.sub(r"[^a-z]", "", (name or "").lower())
    return "staff" in plain and "notif" in plain


def is_our_server(guild) -> bool:
    """Our own Discord server: it has our owner or moderator role, or our staff
    notifications channel. No other server can have those ids."""
    return any((guild.get_role(OWNER_ROLE_ID), guild.get_role(MODERATOR_ROLE_ID),
                guild.get_channel(DEFAULT_STAFF_CHANNEL_ID)))


def find_staff_channel(guild):
    """The staff notifications channel: the one picked with /cs live feedback,
    or else our staff notifications channel (DEFAULT_STAFF_CHANNEL_ID), or
    else a channel with "staff" and "notification" in its name. Never one in
    another server the bot is in (20 Dec 2026)."""
    if not is_our_server(guild):
        return None
    channel = guild.get_channel(conf().get("staff_channel_id") or 0)
    if channel is not None:
        return channel
    channel = guild.get_channel(DEFAULT_STAFF_CHANNEL_ID)
    if channel is not None:
        conf()["staff_channel_id"] = channel.id
        save_data(data)
        return channel
    for candidate in guild.text_channels:
        if _looks_like_staff_notifications(candidate.name):
            conf()["staff_channel_id"] = candidate.id
            save_data(data)
            return candidate
    return None


async def ensure_staff_channel(guild):
    channel = find_staff_channel(guild)
    if channel is not None:
        return channel
    channel = await guild.create_text_channel(
        STAFF_CHANNEL_NAME, topic="Player feedback and new reviews from the leave-feedback channel.",
        overwrites=staff_overwrites(guild), reason="Feedback channel")
    conf()["staff_channel_id"] = channel.id
    save_data(data)
    botlog.decision("feedback", f"made #{channel.name} for staff notifications in {guild.name}")
    return channel


async def ensure_counter(guild):
    """The review score channel, made under the live numbers if it is missing."""
    c = conf()
    channel = guild.get_channel(c.get("counter_id") or 0)
    if channel is not None:
        return channel
    live = live_info.conf()
    category = guild.get_channel(live.get("category_id") or 0)
    counters = [guild.get_channel(cid or 0) for cid in live.get("counter_ids", {}).values()]
    counters = [ch for ch in counters if ch is not None]
    kwargs = {"category": category, "overwrites": live_info.counter_overwrites(guild), "reason": "Review score"}
    if counters and all(isinstance(getattr(ch, "position", None), int) for ch in counters):
        # Straight under the last of the players online / searching / servers counters.
        kwargs["position"] = max(ch.position for ch in counters) + 1
    try:
        channel = await guild.create_voice_channel("⭐ Reviews: loading", **kwargs)
    except TypeError:
        kwargs.pop("position", None)
        channel = await guild.create_voice_channel("⭐ Reviews: loading", **kwargs)
    c["counter_id"] = channel.id
    save_data(data)
    botlog.decision("feedback", f"made the review score channel in {guild.name}")
    return channel


def find_updates_channel(guild):
    """The updates channel: the one update pings go to (cogs/live_info.py),
    or else a text channel with "updates" in its name."""
    channel = live_info.updates_channel(guild)
    if channel is not None:
        return channel
    for candidate in guild.text_channels:
        plain = re.sub(r"[^a-z]", "", (candidate.name or "").lower())
        if "updates" in plain and "staff" not in plain:
            return candidate
    return None


async def place_below_updates(channel) -> bool:
    """Puts the leave-feedback channel in the same category as #updates (the
    information section), straight under it. Its own permissions are kept,
    so it stays verified-only. Done once: if staff drag it somewhere else
    afterwards, it is left there."""
    updates = find_updates_channel(channel.guild)
    if updates is None or updates.id == channel.id:
        return False
    await channel.move(after=updates, category=updates.category, sync_permissions=False,
                       reason="Leave-feedback goes below updates")
    conf()["placed_below_updates"] = True
    save_data(data)
    botlog.decision("feedback", f"moved #{channel.name} below #{updates.name}")
    return True


def panel_overwrites(guild) -> dict:
    """Verified players can read it and press the buttons; nobody can type."""
    return set_roles.channel_overwrites(guild)
