"""
Small pieces every part of the tickets shares. NOT a cog. Split out of
cogs/tickets.py on 19 Dec 2026.
"""
import discord

import botlog
from storage import is_moderator


class TicketError(Exception):
    """A ticket could not be opened. The text is safe to show the member.
    `channel` is their existing ticket when that is the reason."""

    def __init__(self, text: str, channel=None):
        super().__init__(text)
        self.text = text
        self.channel = channel


def ticket_kind(ticket: dict) -> str:
    return ticket.get("kind") or "support"


def is_staff(member) -> bool:
    """Admins and holders of the staff role. Staff can open as many tickets
    as they like and skip the form (5 Dec 2026): they use tickets for all
    sorts of things, not only player problems."""
    return is_moderator(getattr(member, "guild", None), member)


async def _reply(interaction: discord.Interaction, text: str) -> None:
    """Answer privately, whether or not the interaction was answered already."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as error:
        botlog.swallowed("tickets: answering the member", error)


def form_answers(payload: dict) -> dict:
    """What was typed into each box of a sent form, by the box's id. Reads
    both the old layout (rows of boxes) and Discord's newer one (labels)."""
    answers = {}
    for row in (payload or {}).get("components") or []:
        for item in row.get("components") or [row.get("component") or {}]:
            if item and "custom_id" in item:
                answers[item["custom_id"]] = item.get("value")
    return answers
