"""
The Discord categories ticket channels go in: finding one with room, making
an extra one when it is full, and removing empty extras. NOT a cog. Split out
of cogs/tickets.py on 19 Dec 2026.
"""
import discord

import botlog
from storage import data, save_data


# ------------------------------------------------------------
# Opening a ticket (shared by the ticket panel and by other parts of the
# bot, such as creator code requests in cogs/creators.py)
# ------------------------------------------------------------

# DISCORD'S LIMITS, NOT THE BOT'S. Discord allows at most 50 channels inside
# one category and 500 channels in a whole server. Until 1 Oct 2026 the bot
# put every ticket in the one category chosen with /cs setup, so the 51st
# open ticket was refused by Discord and the player heard nothing. Now, when
# the category is full, the bot makes a second one ("Tickets 2", then
# "Tickets 3"...) with the same permissions and carries on. The extra
# categories are deleted again once they are empty.
CATEGORY_LIMIT = 50


def _ticket_categories(guild) -> list:
    """The ticket category from /cs setup followed by any extra ones the bot
    made when it filled up. Extra ones that were deleted are forgotten."""
    config = data["config"]
    base = guild.get_channel(config.get("category_id") or 0)
    if base is None:
        return []
    extra_ids = config.setdefault("overflow_category_ids", [])
    extras = [guild.get_channel(cid) for cid in extra_ids]
    kept = [c for c in extras if c is not None]
    if len(kept) != len(extra_ids):
        config["overflow_category_ids"] = [c.id for c in kept]
    return [base] + kept


async def _category_with_room(guild):
    """The first ticket category with a free place, making another one when
    all are full. None means "no category" (none configured, or a new one
    could not be made): the ticket is then made outside any category, still
    private."""
    categories = _ticket_categories(guild)
    if not categories:
        return None
    for category in categories:
        if len(category.channels) < CATEGORY_LIMIT:
            return category
    base = categories[0]
    name = f"{base.name} {len(categories) + 1}"
    try:
        extra = await guild.create_category(
            name, overwrites=dict(base.overwrites), reason="Ticket category is full (Discord allows 50 channels in one)"
        )
    except Exception as error:  # noqa: BLE001 - whatever went wrong, the ticket must still open
        botlog.problem(f"Ticket categories are all full and a new one ({name}) could not be made", error)
        return None
    data["config"].setdefault("overflow_category_ids", []).append(extra.id)
    save_data(data)
    botlog.decision("tickets", f"every ticket category was full (50 channels each), so made a new one: {name}")
    try:
        await extra.edit(position=base.position + len(categories))
    except (discord.HTTPException, AttributeError, TypeError) as error:
        botlog.swallowed("tickets: moving the new ticket category under the others", error)
    return extra


async def _remove_empty_extra_categories(guild) -> None:
    """Delete extra ticket categories that have emptied out again."""
    for category in _ticket_categories(guild)[1:]:
        if category.channels:
            continue
        try:
            await category.delete(reason="Extra ticket category is empty again")
        except discord.HTTPException as error:
            botlog.swallowed("tickets: deleting an empty extra ticket category", error)
            continue
        ids = data["config"].get("overflow_category_ids", [])
        if category.id in ids:
            ids.remove(category.id)
            save_data(data)
        botlog.decision("tickets", f"deleted the empty extra ticket category {category.name}")
