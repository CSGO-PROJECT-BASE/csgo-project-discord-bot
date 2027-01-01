"""
Stars by DM: when staff close a ticket, the player is asked to rate the
support. NOT a cog. Split out of cogs/tickets.py on 19 Dec 2026.
"""
import time
from datetime import datetime, timezone

import discord

import botlog
from storage import data, save_data, send_log
from cogs.ticket_common import _reply
from cogs.ticket_panel import refresh_panel
from cogs.ticket_rating import ratings, record_rating, stars_text


# ------------------------------------------------------------
# Support rating (21 Nov 2026): the stars given when a ticket closes
# ------------------------------------------------------------

PENDING_RATING_DAYS = 14     # how long a "rate our support" DM can still be answered

PENDING_RATING_LIMIT = 300   # most DM asks remembered at once

_bot = None                  # set when the cog loads; used to find the panel from a DM


# ------------------------------------------------------------
# Stars by DM, for a ticket that staff closed
# ------------------------------------------------------------

def _forget_old_pending() -> None:
    pending = ratings()["pending"]
    cutoff = time.time() - PENDING_RATING_DAYS * 86400
    for key in [k for k, ask in pending.items() if ask.get("asked_at", 0) < cutoff]:
        del pending[key]
    while len(pending) > PENDING_RATING_LIMIT:
        del pending[min(pending, key=lambda k: pending[k].get("asked_at", 0))]


async def ask_owner_for_rating(guild, ticket: dict, reason: str) -> bool:
    """DM the player whose ticket staff just closed and ask for the stars.
    True when the DM went out (their DMs may be closed: then nothing more
    is done, the rating is simply not collected)."""
    member = guild.get_member(ticket.get("user_id") or 0)
    if member is None or getattr(member, "bot", False):
        return False
    number = ticket.get("number", 0)
    try:
        message = await member.send(
            f"Your CS:GO Project ticket #{number:04d} was closed by staff.\n"
            f"Reason: {reason[:300]}\n\n"
            "How was our support? Press a star rating below. It takes one click.",
            view=RateSupportView(),
        )
    except discord.HTTPException as error:
        botlog.swallowed(f"tickets: asking {botlog.who(member)} to rate ticket #{number:04d} (their DMs are closed)", error)
        return False
    message_id = getattr(message, "id", None)
    if message_id is None:
        return False
    _forget_old_pending()
    ratings()["pending"][str(message_id)] = {
        "number": number, "user_id": member.id, "guild_id": guild.id, "asked_at": time.time(),
    }
    save_data(data)
    botlog.decision("tickets", f"asked {botlog.who(member)} by DM to rate the support on ticket #{number:04d}")
    return True


async def rate_from_dm(interaction: discord.Interaction, stars: int) -> None:
    """A star button under the "rate our support" DM was pressed."""
    section = ratings()
    ask = section["pending"].get(str(interaction.message.id))
    if ask is None or ask.get("user_id") != interaction.user.id:
        await _reply(interaction, "This rating was already counted, or the ticket was closed too long ago to rate.")
        return
    del section["pending"][str(interaction.message.id)]
    record_rating(ask, interaction.user, stars, "star button in a DM")
    try:
        await interaction.response.edit_message(
            content=f"Thanks! You gave our support {stars_text(stars)} ({stars} out of 5) for ticket "
                    f"#{ask.get('number', 0):04d}.",
            view=None,
        )
    except discord.HTTPException as error:
        botlog.swallowed("tickets: thanking the player for their rating", error)

    guild = _bot.get_guild(ask.get("guild_id") or 0) if _bot is not None else None
    if guild is None:
        return
    rated = discord.Embed(title="Ticket Rated", color=discord.Color.blue(), timestamp=datetime.now(timezone.utc))
    rated.add_field(name="Ticket", value=f"#{ask.get('number', 0):04d}", inline=True)
    rated.add_field(name="Rated by", value=interaction.user.mention, inline=True)
    rated.add_field(name="Support rating", value=f"{stars_text(stars)} {stars} out of 5", inline=True)
    await send_log(data["config"].get("ticket_log_channel_id"), guild, rated)
    await refresh_panel(guild)


def _star_button(stars: int) -> discord.ui.Button:
    button = discord.ui.Button(
        label=f"{stars} ★", style=discord.ButtonStyle.secondary, custom_id=f"csticket:rate:{stars}"
    )

    async def pressed(interaction: discord.Interaction):
        await rate_from_dm(interaction, stars)

    button.callback = pressed
    return button


class RateSupportView(discord.ui.View):
    """Five star buttons under the DM. Lasting: they still work after a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for stars in range(1, 6):
            self.add_item(_star_button(stars))
