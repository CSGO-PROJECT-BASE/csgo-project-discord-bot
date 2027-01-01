"""
Small pieces every part of reviews and feedback shares: the settings in
data.json, the wording, and the messages it posts (the panel, a review and a
piece of feedback). NOT a cog. Split out of cogs/feedback.py on 19 Dec 2026.
"""
from __future__ import annotations

import re
import time
from typing import Optional

import discord

from storage import data
# Taken from supporter_roles (like live_info and league do) rather than from
# storage, so this file also works with an older storage.py on the bot host.
from cogs.supporter_roles import is_proven_link

REVIEWS_PAGE = "https://example.com/reviews.html"

STAR_WORDS = {1: "Poor", 2: "Not great", 3: "OK", 4: "Good", 5: "Brilliant"}

# key, label, emoji, colour, title in the staff channel, what to ask
FEEDBACK_KINDS = (
    ("bug", "Bug", "\U0001F41B", 0xE34B57, "Bug report",
     "What went wrong? Say what you were doing and what happened."),
    ("improvement", "Improvement", "\U0001F527", 0xF5B74E, "Improvement idea",
     "What could be better, and how?"),
    ("like", "What I like", "\U0001F44D", 0x3BCB73, "What a player likes",
     "What do you like about CS:GO Project right now?"),
    ("wish", "What I'd like to see", "✨", 0x4E82FF, "What a player would like to see",
     "What would you like to see added?"),
)


# The label above the writing box (Discord allows 45 characters there).
BOX_LABELS = {
    "bug": "What went wrong?",
    "improvement": "What could be better?",
    "like": "What do you like?",
    "wish": "What would you like to see?",
}


def kind_of(key: str):
    return next((k for k in FEEDBACK_KINDS if k[0] == key), None)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# The settings of this part, with new ones filled in.
def conf() -> dict:
    section = data.setdefault("feedback", {})
    section.setdefault("channel_id", None)
    section.setdefault("panel_message_id", None)
    section.setdefault("auto_made", False)
    section.setdefault("staff_channel_id", None)
    section.setdefault("counter_id", None)
    # The leave-feedback channel has been put below #updates (done once).
    section.setdefault("placed_below_updates", False)
    # Reviews the database API could not take yet; sent again every 5 minutes.
    section.setdefault("pending_reviews", [])
    # Review number (str) -> 0 shown, 1 hidden by staff, 2 held for a banned word.
    section.setdefault("review_state", {})
    # Discord id (str) -> unix time of their last review / feedback.
    section.setdefault("last_review_at", {})
    section.setdefault("last_feedback_at", {})
    section.setdefault("reviews_sent", 0)
    section.setdefault("feedback_sent", 0)
    # The support rating totals last sent to the website (17 Dec 2026), so
    # they are only sent again when they change.
    section.setdefault("support_sent", None)
    return section


# ---------------------------------------------------------------------------
# Texts (kept apart from Discord so they can be tested)
# ---------------------------------------------------------------------------

def star_text(stars: int) -> str:
    stars = max(0, min(5, int(stars)))
    return "⭐" * stars + "☆" * (5 - stars)


def counter_name(summary) -> Optional[str]:
    """The review score channel's name, or None when the summary is no use."""
    if not isinstance(summary, dict):
        return None
    count = summary.get("count")
    average = summary.get("average")
    if not isinstance(count, int) or count < 0:
        return None
    if count == 0 or average is None:
        return "⭐ Reviews: none yet"
    try:
        average = float(average)
    except (TypeError, ValueError):
        return None
    if not 1 <= average <= 5:
        return None
    return f"⭐ Reviews: {average:.1f} / 5 ({count})"


def has_banned_word(*texts: str) -> bool:
    """Same rule as the automod: a banned word or phrase anywhere in the text."""
    words = [w.lower() for w in data.get("automod", {}).get("banned_words", []) if w]
    joined = " ".join(t or "" for t in texts).lower()
    return any(word in joined for word in words)


def clean(text, limit: int) -> str:
    """Plain text for a Discord message: no pings, no formatting tricks."""
    text = discord.utils.escape_mentions(str(text or "")).strip()
    return discord.utils.escape_markdown(text)[:limit]


def name_for(member) -> str:
    """The name to suggest: their CS:GO Project name when it is linked,
    otherwise their Discord name."""
    player = data.get("players", {}).get(str(member.id)) or {}
    name = player.get("cs_name") or getattr(member, "display_name", None) or getattr(member, "name", "")
    return str(name or "Player").strip()[:32]


def steam_for(member) -> Optional[str]:
    player = data.get("players", {}).get(str(member.id)) or {}
    if is_proven_link(player) and player.get("steam_id"):
        return str(player["steam_id"])
    return None


def wait_left(stamps: dict, uid: int, gap: int, now: Optional[float] = None) -> int:
    """Seconds the member still has to wait, 0 when they may go ahead."""
    last = float(stamps.get(str(uid)) or 0)
    left = gap - ((now or time.time()) - last)
    return int(left) if left > 0 else 0


# The card of one review.
def review_embed(review: dict, member, review_id, state: int) -> discord.Embed:
    states = {
        0: ("On the website", 0x3BCB73),
        1: ("Hidden by staff", 0x838C9B),
        2: ("Held back: it has a word from the banned word list. Press Show on website if it is fine.", 0xF5B74E),
    }
    where, colour = states.get(state, states[0])
    embed = discord.Embed(
        title=f"New review: {star_text(review['stars'])} ({review['stars']} out of 5)",
        description=clean(review.get("text"), 1000) or "*No words, just stars.*",
        colour=colour,
    )
    embed.add_field(name="From", value=f"{member.mention} ({member.id})" if member else str(review.get("discordId")),
                    inline=True)
    embed.add_field(name="Name on the website", value=clean(review.get("name"), 40) or "-", inline=True)
    embed.add_field(name="Status", value=where, inline=False)
    if review_id is not None:
        embed.set_footer(text=f"Review number {review_id}")
    return embed


def review_id_from(message) -> Optional[int]:
    for embed in getattr(message, "embeds", None) or []:
        footer = getattr(getattr(embed, "footer", None), "text", None) or ""
        match = re.search(r"Review number (\d+)", footer)
        if match:
            return int(match.group(1))
    return None


def feedback_embed(kind: str, member, text: str, where: str = "") -> discord.Embed:
    _key, _label, emoji, colour, title, _ask = kind_of(kind)
    embed = discord.Embed(title=f"{emoji} {title}", description=clean(text, 1500), colour=colour)
    embed.add_field(name="From", value=f"{member.mention} ({member.id})", inline=True)
    steam = steam_for(member)
    embed.add_field(name="Steam", value=f"[{steam}](https://steamcommunity.com/profiles/{steam})" if steam else "Not linked",
                    inline=True)
    if where:
        embed.add_field(name="Where and when", value=clean(where, 300), inline=False)
    embed.set_footer(text="Sent from the leave-feedback channel")
    return embed


def panel_embed() -> discord.Embed:
    return discord.Embed(
        title="Tell us what you think",
        colour=discord.Color.blurple(),
        description=(
            "⭐ **Leave a review**: give CS:GO Project 1 to 5 stars and a few words. "
            f"Your review goes on our website ({REVIEWS_PAGE}) with the name you pick, "
            "and counts towards our star rating. Leave another one any time to change it.\n\n"
            "\U0001F4AC **Send feedback**: a bug, an idea to make something better, what you like, "
            "or what you'd like to see added. Only staff see it.\n\n"
            "Only you see the bot's answers. Need help with something? Open a ticket instead."
        ),
    )
