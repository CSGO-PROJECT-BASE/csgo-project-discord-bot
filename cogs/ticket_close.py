"""
Closing a ticket: the Close Ticket button, the form with a reason and stars,
the transcript, and deleting the channel. NOT a cog. Split out of
cogs/tickets.py on 19 Dec 2026.
"""
import asyncio
from datetime import datetime, timezone

import discord

import botlog
from storage import data, save_data, send_log
from cogs.ticket_categories import _remove_empty_extra_categories
from cogs.ticket_common import _reply, form_answers
from cogs.ticket_panel import refresh_panel
from cogs.ticket_rating import parse_stars, record_rating, stars_text
from cogs.ticket_rating_dm import ask_owner_for_rating


# ------------------------------------------------------------
# Transcript helper
# ------------------------------------------------------------

# Writes the whole conversation of a ticket into the log channel.
async def send_transcript_embeds(channel, log_channel, ticket_info, closed_by, reason):
    messages = []
    async for msg in channel.history(limit=None, oldest_first=True):
        timestamp = msg.created_at.strftime("%H:%M")
        content = msg.content or "[No text content]"
        messages.append(f"**[{timestamp}] {msg.author}:** {content}")

    transcript_text = "\n".join(messages) or "No messages in this ticket."

    opened = datetime.fromisoformat(ticket_info["opened_at"])
    closed = datetime.now(timezone.utc)
    duration = closed - opened

    header = discord.Embed(
        title=f"Ticket Transcript #{ticket_info['number']:04d}",
        color=discord.Color.blue(),
        timestamp=closed
    )
    header.add_field(name="Opened by", value=f"<@{ticket_info['user_id']}>", inline=True)
    header.add_field(name="Closed by", value=closed_by.mention, inline=True)
    header.add_field(name="Reason", value=reason, inline=False)
    if ticket_info.get("rating"):
        header.add_field(
            name="Support rating",
            value=f"{stars_text(ticket_info['rating'])} {ticket_info['rating']} out of 5", inline=True,
        )
    if ticket_info.get("topic_name"):
        header.add_field(name="Kind of problem", value=ticket_info["topic_name"], inline=True)
    if ticket_info.get("summary"):
        header.add_field(name="The problem", value=str(ticket_info["summary"])[:1024], inline=False)
    header.add_field(name="Opened", value=opened.strftime("%Y-%m-%d %H:%M UTC"), inline=True)
    header.add_field(name="Closed", value=closed.strftime("%Y-%m-%d %H:%M UTC"), inline=True)
    header.add_field(name="Duration", value=str(duration).split(".")[0], inline=True)

    await log_channel.send(embed=header)

    chunk_size = 4000
    for i in range(0, len(transcript_text), chunk_size):
        chunk = transcript_text[i:i + chunk_size]
        embed = discord.Embed(
            title=f"Transcript Part {i // chunk_size + 1}",
            description=chunk,
            color=discord.Color.blurple()
        )
        await log_channel.send(embed=embed)


# ------------------------------------------------------------
# Closing a ticket (21 Nov 2026: reason and star rating, no confirm step)
# ------------------------------------------------------------

CLOSE_DELAY_SECONDS = 5      # how long the "ticket closed" message stays before the channel goes

# Tickets being closed this very moment (by channel id), so two people
# sending the close form in the same second do not post two transcripts.
_closing: set = set()


def _owns(ticket: dict, user) -> bool:
    return ticket.get("user_id") == getattr(user, "id", None)


class CloseTicketModal(discord.ui.Modal):
    """The close form. The player who opened the ticket is asked for stars
    and a reason; anyone else (staff) for a reason only."""

    # The form staff see when a ticket is closed.
    def __init__(self, ask_stars: bool):
        super().__init__(title="Close Ticket", custom_id="csticket:close:rated" if ask_stars else "csticket:close")
        self.ask_stars = ask_stars
        self.stars = None
        if ask_stars:
            self.stars = discord.ui.TextInput(
                label="How was our support? Stars out of 5",
                placeholder="Type a number from 1 to 5 (5 is the best)",
                style=discord.TextStyle.short,
                required=True,
                min_length=1,
                max_length=20,
                custom_id="stars",
            )
            self.add_item(self.stars)
        self.reason = discord.ui.TextInput(
            label="Reason for closing",
            placeholder="For example: fixed, thanks" if ask_stars else "For example: fixed, or no reply from the player",
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=3,
            max_length=500,
            custom_id="reason",
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        # Nothing here on purpose (11 Dec 2026). The bot forgets every open
        # form when it restarts, so a close form opened before a restart was
        # thrown away on Submit and Discord said "Something went wrong".
        # The sent form is now handled by Tickets.on_interaction instead,
        # which works whether or not the bot still remembers this form.
        return

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        # Only reached if discord.py could not read the form back into this
        # object. Tickets.on_interaction still closes the ticket, so just note it.
        botlog.swallowed("tickets: reading the close form back into the form object", error)


# The two close forms and whether each one asks for stars.
CLOSE_FORM_IDS = {"csticket:close": False, "csticket:close:rated": True}


async def handle_close_form(interaction: discord.Interaction) -> bool:
    """A close form was sent. True when it was one of ours and was dealt with."""
    payload = interaction.data or {}
    custom_id = payload.get("custom_id")
    if custom_id not in CLOSE_FORM_IDS:
        return False
    answers = form_answers(payload)
    try:
        await close_ticket_now(interaction, answers.get("reason") or "", answers.get("stars"), CLOSE_FORM_IDS[custom_id])
    except Exception as error:  # noqa: BLE001
        reference = botlog.new_reference()
        botlog.problem(f"Closing a ticket failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(
            interaction,
            f"Something went wrong closing this ticket. Please tell staff and quote reference `{reference}`.",
        )
    return True


async def ask_to_close(interaction: discord.Interaction) -> None:
    """The Close Ticket button or /cs close: show the close form."""
    ticket = data["open_tickets"].get(str(interaction.channel.id))
    if not ticket:
        await interaction.response.send_message("This is not a ticket channel.", ephemeral=True)
        return
    ask_stars = _owns(ticket, interaction.user) and not ticket.get("staff_ticket")
    await interaction.response.send_modal(CloseTicketModal(ask_stars=ask_stars))


async def close_ticket_now(interaction: discord.Interaction, reason: str, stars_typed, asked_stars: bool) -> None:
    """Close the ticket this was sent from, straight away."""
    channel = interaction.channel
    guild = interaction.guild
    ticket = data["open_tickets"].get(str(channel.id))
    if not ticket:
        await _reply(interaction, "This is not a ticket channel.")
        return

    reason = " ".join((reason or "").split())
    stars = None
    if asked_stars:
        stars = parse_stars(stars_typed)
        if stars is None:
            await _reply(
                interaction,
                "I couldn't read that star rating, so the ticket is still open. Press **Close Ticket** again and "
                "type a number from 1 to 5 in the stars box (5 is the best)."
                + (f"\n\nYour reason was: {reason[:300]}" if reason else ""),
            )
            return
    if len(reason) < 3:
        await _reply(interaction, "Please give a reason for closing, then the ticket will close.")
        return

    if channel.id in _closing:
        await _reply(interaction, "This ticket is already being closed.")
        return
    _closing.add(channel.id)
    try:
        # Answer the form straight away. Reading a long ticket's history for
        # the transcript takes longer than the three seconds Discord allows.
        try:
            await interaction.response.send_message(
                f"Ticket closed by {interaction.user.mention}. Saving the transcript, then this channel will be deleted."
            )
        except discord.HTTPException as error:
            botlog.swallowed("tickets: saying the ticket is closed", error)

        if stars is not None:
            ticket["rating"] = stars
            record_rating(ticket, interaction.user, stars, "typed when closing")

        closed_embed = discord.Embed(
            title="Ticket Closed", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
        )
        closed_embed.add_field(name="Ticket", value=f"#{ticket['number']:04d}", inline=True)
        closed_embed.add_field(name="Closed by", value=interaction.user.mention, inline=True)
        closed_embed.add_field(
            name="Support rating",
            value=(
                f"{stars_text(stars)} {stars} out of 5" if stars is not None
                else "None (staff ticket)" if ticket.get("staff_ticket")
                else "Asked for in a DM (closed by staff)"
            ),
            inline=True,
        )
        closed_embed.add_field(name="Reason", value=reason, inline=False)
        await send_log(data["config"].get("ticket_log_channel_id"), guild, closed_embed)

        log_channel = guild.get_channel(data["config"].get("ticket_log_channel_id") or 0)
        if log_channel:
            try:
                await send_transcript_embeds(channel, log_channel, ticket, interaction.user, reason)
            except discord.HTTPException as error:
                botlog.problem(f"Ticket #{ticket.get('number', 0):04d} transcript could not be saved", error)

        data["open_tickets"].pop(str(channel.id), None)
        save_data(data)
        if ticket.get("kind") == "web":
            # 22 Dec 2026: a website ticket closes on the website too.
            from cogs import player_messages
            player_messages.thread_closed(ticket)
        botlog.decision(
            "tickets",
            f"closed ticket #{ticket.get('number', 0):04d} ({channel.name}) for {botlog.who(interaction.user)}, "
            f"reason: {reason}; rating: {stars if stars is not None else 'not given yet'}; "
            f"{len(data['open_tickets'])} tickets open now",
        )

        if ticket.get("staff_ticket"):
            pass  # staff tickets are never rated
        elif stars is None:
            await ask_owner_for_rating(guild, ticket, reason)
        else:
            await refresh_panel(guild)

        await asyncio.sleep(CLOSE_DELAY_SECONDS)
        try:
            await channel.delete(reason=f"Ticket closed by {interaction.user}: {reason}")
        except discord.NotFound:
            pass  # already deleted
        except discord.HTTPException as error:
            botlog.problem(f"Closed ticket channel {channel.name} could not be deleted", error)
        await _remove_empty_extra_categories(guild)
    finally:
        _closing.discard(channel.id)


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close Ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="close_ticket_button"
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ask_to_close(interaction)
