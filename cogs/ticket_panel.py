"""
The ticket panel message: its words, finding it and keeping the rating on it
up to date. NOT a cog. Its buttons and forms are in cogs/ticket_forms.py.
Split out of cogs/tickets.py on 19 Dec 2026.
"""
import discord

import botlog
from storage import data
from cogs.ticket_rating import rating_line


# ------------------------------------------------------------
# The ticket form: what each kind of problem is asked (21 Nov 2026)
# ------------------------------------------------------------

PANEL_TEXT = (
    "Need help? Press the button below that matches your problem.\n\n"
    "You'll be asked for a short description first. Then a private ticket opens, and it tells you "
    "exactly which files to send so staff can help you straight away."
)


def panel_embed() -> discord.Embed:
    config = data["config"]
    embed = discord.Embed(
        title=config.get("panel_title") or "Support Tickets",
        description=config.get("panel_description") or PANEL_TEXT,
        color=discord.Color.green(),
    )
    line = rating_line()
    if line:
        embed.add_field(name="How players rate our support", value=line, inline=False)
    return embed


async def _panel_message(guild, channel=None):
    """The ticket panel message and the channel it is in, or (None, None).
    Older setups never saved which channel the panel is in, so every text
    channel is tried once; the channel is remembered from then on."""
    config = data["config"]
    message_id = config.get("panel_message_id")
    if not message_id:
        return None, None
    if channel is not None:
        places = [channel]
    else:
        known = guild.get_channel(config.get("panel_channel_id") or 0)
        places = [known] if known is not None else list(getattr(guild, "text_channels", []))
    for place in places:
        try:
            return await place.fetch_message(message_id), place
        except (discord.NotFound, discord.Forbidden):
            continue
        except (discord.HTTPException, AttributeError) as error:
            botlog.swallowed(f"tickets: looking for the ticket panel in #{getattr(place, 'name', '?')}", error)
    return None, None


async def refresh_panel(guild) -> None:
    """Redraw the panel so it shows the newest support rating."""
    if guild is None or data["config"].get("panel_style") != "buttons":
        return
    message, _place = await _panel_message(guild)
    if message is None:
        return
    try:
        await message.edit(embed=panel_embed())
    except discord.HTTPException as error:
        botlog.swallowed("tickets: putting the new support rating on the ticket panel", error)
