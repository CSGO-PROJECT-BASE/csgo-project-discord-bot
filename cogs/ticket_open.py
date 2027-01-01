"""
Opening a ticket: open_ticket() makes the private channel and its first
message, whoever asked for it (the ticket panel, creator codes, launcher
unlocks). NOT a cog. Split out of cogs/tickets.py on 19 Dec 2026.
"""
from datetime import datetime, timezone

import discord

import botlog
from storage import data, save_data, send_log
from cogs.ticket_categories import _category_with_room
from cogs.ticket_close import TicketCloseView
from cogs.ticket_common import TicketError, is_staff, ticket_kind
from cogs.ticket_rating import rating_line


def forget_missing_tickets(bot) -> int:
    """Drop the records of tickets whose channel no longer exists (someone
    deleted the channel by hand instead of closing the ticket). Left in
    place, such a record told its owner "you already have an open ticket"
    for ever. Returns how many were dropped."""
    if not bot.is_ready():
        return 0  # the channel list is not loaded yet: every ticket would look missing
    gone = [cid for cid in data["open_tickets"] if bot.get_channel(int(cid)) is None]
    for cid in gone:
        ticket = data["open_tickets"].pop(cid)
        if isinstance(ticket, dict) and ticket.get("kind") == "web" and ticket.get("thread_id"):
            # Round 4 (23 Dec 2026): a website ticket deleted while the bot was off is closed on
            # the website too (kept in player_messages' "closing" list until the website hears),
            # or it would hold one of the 40 places for ever.
            from cogs import player_messages
            player_messages.thread_closed(ticket)
        botlog.decision(
            "tickets",
            f"forgot ticket #{ticket.get('number', 0):04d} of user {ticket.get('user_id')}: its channel {cid} is gone",
        )
    if gone:
        save_data(data)
    return len(gone)


# 7 Oct 2026: TWO TICKETS FROM TWO QUICK PRESSES. The "you already have an
# open ticket" check below only sees a ticket once its channel exists, and
# making the channel takes Discord a moment. A member who reacted twice in
# that moment (the bot takes their reaction off straight away, so they can)
# or sent the creator form twice got two tickets. Whoever is being served
# right now is remembered here, and a second request for the same kind of
# ticket is turned away until the first one has finished.
_opening: set = set()


async def open_ticket(guild, member, *, kind: str = "support", **details):
    """Open a ticket (see _open_ticket_now for everything it takes), unless
    one of the same kind is being opened for this member this very moment."""
    key = (member.id, kind)
    if key in _opening:
        botlog.decision(
            "tickets", f"did not open a second {kind} ticket for {botlog.who(member)}: one is being opened right now"
        )
        raise TicketError("Your ticket is being opened right now. Give it a moment and it will appear.")
    _opening.add(key)
    try:
        return await _open_ticket_now(guild, member, kind=kind, **details)
    finally:
        _opening.discard(key)


async def _open_ticket_now(
    guild,
    member,
    *,
    kind: str = "support",
    name_prefix: str = "ticket",
    title: str | None = None,
    description: str | None = None,
    fields: list | None = None,
    log_title: str = "Ticket Opened",
    log_fields: list | None = None,
    extra: dict | None = None,
):
    """Open a private ticket channel for `member` and return (channel, number).

    kind         "support" for the ticket panel; other parts of the bot pass
                 their own (for example "creator"). A member may have one
                 open ticket of each kind.
    name_prefix  the channel is called <name_prefix>-0042.
    title, description, fields
                 the first message in the ticket. fields is a list of
                 (name, value) pairs. "{number}" in the title becomes
                 the ticket number (0042).
    log_fields   extra (name, value) pairs for the ticket log entry.
    extra        anything else to remember with the ticket in data.json.

    Raises TicketError (with text for the member) when it cannot be opened.
    """
    # Staff have no one-ticket limit (5 Dec 2026).
    for cid, ticket in ([] if is_staff(member) else list(data["open_tickets"].items())):
        if ticket["user_id"] != member.id or ticket_kind(ticket) != kind:
            continue
        channel = guild.get_channel(int(cid))
        if channel is None:
            # Its channel was deleted by hand: the ticket is not really open.
            data["open_tickets"].pop(cid, None)
            save_data(data)
            botlog.decision("tickets", f"forgot ticket #{ticket.get('number', 0):04d}: its channel is gone")
            continue
        botlog.decision(
            "tickets", f"did not open a {kind} ticket for {botlog.who(member)}: they already have #{channel.name}"
        )
        raise TicketError("You already have an open ticket. Please use that one, or close it before opening a new one.", channel)

    category = await _category_with_room(guild)

    staff_role_id = data["config"].get("staff_role_id")
    staff_role = guild.get_role(staff_role_id) if staff_role_id else None

    data["ticket_count"] += 1
    ticket_number = data["ticket_count"]

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            attach_files=True, embed_links=True,
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True,
            attach_files=True, embed_links=True,
        ),
    }
    if staff_role:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            attach_files=True, embed_links=True,
        )

    channel_name = f"{name_prefix}-{ticket_number:04d}"
    ticket_channel = None
    last_error = None
    # First in the category with room; if Discord still refuses (the category
    # filled up this very second, say), once more outside any category.
    for place in ([category, None] if category is not None else [None]):
        try:
            ticket_channel = await guild.create_text_channel(
                name=channel_name,
                category=place,
                overwrites=overwrites,
                reason=f"Ticket opened by {member}"
            )
            break
        except discord.Forbidden as error:
            last_error = error
            break  # a permission problem is the same everywhere
        except discord.HTTPException as error:
            last_error = error
            botlog.problem(
                f"Discord refused to make {channel_name} in "
                f"{'category ' + place.name if place is not None else 'no category'}",
                error,
            )

    if ticket_channel is None:
        data["ticket_count"] -= 1
        save_data(data)
        botlog.problem(f"Could not open a {kind} ticket for {botlog.who(member)}", last_error)
        raise TicketError("Sorry, I couldn't open a ticket channel. Please contact staff directly.")

    opened_at = datetime.now(timezone.utc).isoformat()
    record = {
        "number": ticket_number,
        "user_id": member.id,
        "opened_at": opened_at,
        "kind": kind,
    }
    if extra:
        record.update(extra)
    data["open_tickets"][str(ticket_channel.id)] = record
    save_data(data)
    botlog.decision(
        "tickets",
        f"opened {kind} ticket #{ticket_number:04d} ({channel_name}) for {botlog.who(member)} in "
        f"{'category ' + ticket_channel.category.name if getattr(ticket_channel, 'category', None) else 'no category'}; "
        f"{len(data['open_tickets'])} tickets open now",
    )

    embed = discord.Embed(
        title=(title or "Ticket #{number}").replace("{number}", f"{ticket_number:04d}"),
        description=description or f"Welcome {member.mention}! A staff member will be with you shortly.",
        color=discord.Color.green(),
        timestamp=datetime.now(timezone.utc)
    )
    for name, value in fields or []:
        embed.add_field(name=name, value=str(value)[:1024] or "-", inline=False)
    # 21 Nov 2026: how players rate the support, once there is a rating.
    line = rating_line()
    embed.set_footer(
        text=(f"How players rate our support: {line}. " if line else "")
        + "When you're done, press Close Ticket and leave a star rating."
    )

    mention_str = member.mention
    if staff_role:
        mention_str += f" {staff_role.mention}"

    try:
        # 7 Oct 2026: said out loud who this message pings (the member and
        # the staff role), because the bot no longer pings roles by default
        # (see the note in bot.py).
        await ticket_channel.send(
            content=mention_str, embed=embed, view=TicketCloseView(),
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=[member], roles=[staff_role] if staff_role else False),
        )
    except discord.HTTPException as error:
        botlog.problem(f"Ticket #{ticket_number:04d} was opened but its first message could not be posted", error)

    log_embed = discord.Embed(
        title=log_title, color=discord.Color.green(), timestamp=datetime.now(timezone.utc)
    )
    log_embed.add_field(name="Ticket", value=f"#{ticket_number:04d}", inline=True)
    log_embed.add_field(name="Opened by", value=member.mention, inline=True)
    log_embed.add_field(name="Channel", value=ticket_channel.mention, inline=True)
    for name, value in log_fields or []:
        log_embed.add_field(name=name, value=str(value)[:1024] or "-", inline=False)
    await send_log(data["config"].get("ticket_log_channel_id"), guild, log_embed)
    return ticket_channel, ticket_number
