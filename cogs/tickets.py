"""
Support tickets.

HOW A TICKET OPENS (21 Nov 2026). The ticket panel has one button per kind of
problem (launcher, game, install, report a player, ban, payment, something
else). Pressing one opens a short form that MUST be filled in: a brief
description of the problem, plus one or two questions that fit that kind of
problem. Only then is the private ticket channel made, with what they wrote
as its first message, followed by a message saying exactly which files to
send and where they are on the player's PC (launcher log, gc_log.txt, crash
log...). Before this, a reaction on the panel opened an empty ticket, and
many sat there with no information and no replies.

HOW A TICKET CLOSES (21 Nov 2026). No "are you sure?" step any more. The
player who opened the ticket must type a reason AND a star rating out of 5,
and the ticket closes straight away. Staff closing somebody else's ticket
type a reason only (they would be rating themselves), and the player is
asked for the stars in a DM. The average is shown on the ticket panel and at
the bottom of each new ticket's first message.

Settings live in data.json: config.panel_* (the panel), open_tickets,
ticket_count and ticket_ratings (count, total, by_star, pending DM asks).

WHERE EACH PART IS (19 Dec 2026, one file per feature). This file is the cog:
the events and the /cs setup, /cs close and /cs ticket commands. The rest, all
needed or the bot will not start:
  ticket_open.py        making the ticket channel (open_ticket)
  ticket_close.py       the close form, the transcript, deleting the channel
  ticket_panel.py       the panel message
  ticket_forms.py       the panel's buttons and the form each opens
  ticket_topics.py      what each form asks (the TOPICS table)
  ticket_rating.py      the support star rating
  ticket_rating_dm.py   asking a player for stars by DM
  ticket_categories.py  the Discord categories tickets go in
  ticket_common.py      small shared helpers
  ticket_export.py      /cs ticket export: closed tickets in one file, names hidden
"""

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data
from shared import cs, staff_check
from cogs import ticket_export, ticket_rating_dm
# Some of these are only here so other cogs can keep using tickets.<name>.
from cogs.ticket_categories import _category_with_room  # noqa: F401
from cogs.ticket_close import TicketCloseView, ask_to_close, handle_close_form
from cogs.ticket_common import TicketError, form_answers  # noqa: F401
from cogs.ticket_forms import TicketPanelView, handle_ticket_form, upgrade_old_panel
from cogs.ticket_open import forget_missing_tickets, open_ticket  # noqa: F401
from cogs.ticket_panel import PANEL_TEXT, panel_embed
from cogs.ticket_rating_dm import RateSupportView

ticket_group = app_commands.Group(name="ticket", description="Ticket management", parent=cs)

# Side jobs started alongside a ticket opening, kept so they are not garbage
# collected before they finish.
_background_jobs: set = set()


async def _remove_panel_reaction(channel, payload) -> None:
    """Take the player's reaction off the ticket panel so they can react
    again later. One call: the message does not need fetching first."""
    try:
        get_partial = getattr(channel, "get_partial_message", None)
        if get_partial is not None:
            await get_partial(payload.message_id).remove_reaction(payload.emoji, payload.member)
        else:
            message = await channel.fetch_message(payload.message_id)
            await message.remove_reaction(payload.emoji, payload.member)
    except discord.HTTPException as error:
        botlog.swallowed("tickets: taking the reaction off the ticket panel", error)


# The part for support tickets: the button, the channel, closing and stars.
class Tickets(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        ticket_rating_dm._bot = bot

    async def cog_load(self):
        self.bot.add_view(TicketCloseView())
        self.bot.add_view(TicketPanelView())
        self.bot.add_view(RateSupportView())

    # ------------------------------------------------------------
    # A reaction on the panel (how tickets opened before 21 Nov 2026)
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """Close forms and ticket forms are handled here, so they still work
        after a restart."""
        if interaction.type == discord.InteractionType.modal_submit:
            if not await handle_close_form(interaction):
                await handle_ticket_form(interaction)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """Reactions no longer open a ticket: an empty ticket helped nobody.
        The reaction is taken off, the panel is given its buttons if it
        somehow still has none, and the player is pointed at them."""
        if payload.member is None or payload.member.bot:
            return
        if payload.message_id != data["config"].get("panel_message_id"):
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        panel_channel = guild.get_channel(payload.channel_id)
        if panel_channel:
            job = asyncio.create_task(_remove_panel_reaction(panel_channel, payload))
            _background_jobs.add(job)
            job.add_done_callback(_background_jobs.discard)
            if data["config"].get("panel_style") != "buttons":
                await upgrade_old_panel(guild, panel_channel)

        botlog.decision("tickets", f"{botlog.who(payload.member)} reacted on the ticket panel: pointed at the buttons")
        try:
            await payload.member.send(
                "Tickets are opened with the buttons under that message now. Press the one that matches your "
                "problem and you'll be asked for a short description, then your ticket opens."
            )
        except discord.HTTPException as dm_error:
            botlog.swallowed("tickets: pointing the player at the ticket buttons (their DMs are closed)", dm_error)

    @commands.Cog.listener()
    async def on_ready(self):
        dropped = forget_missing_tickets(self.bot)
        botlog.event(
            f"Tickets: {len(data['open_tickets'])} open"
            + (f", {dropped} forgotten because their channel was deleted by hand" if dropped else "")
        )
        # 21 Nov 2026: a panel made before the buttons existed gets them now,
        # once, without anyone having to run /cs setup again.
        for guild in self.bot.guilds:
            try:
                await upgrade_old_panel(guild)
            except Exception as error:  # noqa: BLE001 - never stop the bot starting over the panel
                botlog.problem("Giving the ticket panel its buttons failed", error)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        """A ticket channel deleted by hand (not closed) no longer counts as
        an open ticket."""
        ticket = data["open_tickets"].pop(str(channel.id), None)
        if ticket is not None:
            save_data(data)
            if ticket.get("kind") == "web":
                # Round 3 (23 Dec 2026): a website ticket deleted by hand is closed on the website too,
                # or it keeps one of its places for ever.
                from cogs import player_messages
                player_messages.thread_closed(ticket)
            botlog.decision(
                "tickets",
                f"ticket #{ticket.get('number', 0):04d} channel was deleted, so the ticket no longer counts as open",
            )

    # ------------------------------------------------------------
    # /cs setup
    # ------------------------------------------------------------

    @cs.command(name="setup", description="Create the ticket panel")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        category: discord.CategoryChannel,
        staff_role: discord.Role = None,
        title: str = "Support Tickets",
        description: str = None,
    ):
        config = data["config"]
        config["panel_title"] = title
        config["panel_description"] = description or PANEL_TEXT

        message = await channel.send(embed=panel_embed(), view=TicketPanelView())

        config["category_id"] = category.id
        config["panel_message_id"] = message.id
        config["panel_channel_id"] = channel.id
        config["panel_style"] = "buttons"
        if staff_role:
            config["staff_role_id"] = staff_role.id

        save_data(data)

        await interaction.response.send_message(f"Ticket panel created in {channel.mention}.", ephemeral=True)

    # ------------------------------------------------------------
    # /cs close (kept at top level to match the existing README/workflow)
    # ------------------------------------------------------------

    @cs.command(name="close", description="Close the current ticket")
    async def close(self, interaction: discord.Interaction):
        await ask_to_close(interaction)

    # ------------------------------------------------------------
    # /cs ticket add / remove  (previously documented, never implemented)
    # ------------------------------------------------------------

    @ticket_group.command(name="add", description="Add a user to the current ticket")
    @staff_check()
    async def ticket_add(self, interaction: discord.Interaction, user: discord.Member):
        ticket = data["open_tickets"].get(str(interaction.channel.id))
        if not ticket:
            await interaction.response.send_message("This is not a ticket channel.", ephemeral=True)
            return

        await interaction.channel.set_permissions(
            user, view_channel=True, send_messages=True, read_message_history=True,
            attach_files=True, embed_links=True,
        )
        await interaction.response.send_message(f"{user.mention} has been added to this ticket.")

    @ticket_group.command(name="remove", description="Remove a user from this ticket")
    @staff_check()
    async def ticket_remove(self, interaction: discord.Interaction, user: discord.Member):
        ticket = data["open_tickets"].get(str(interaction.channel.id))
        if not ticket:
            await interaction.response.send_message("This is not a ticket channel.", ephemeral=True)
            return

        if user.id == ticket["user_id"]:
            await interaction.response.send_message(
                "You can't remove the ticket owner. Close the ticket instead.", ephemeral=True
            )
            return

        await interaction.channel.set_permissions(user, overwrite=None)
        await interaction.response.send_message(f"{user.mention} has been removed from this ticket.")


    # ------------------------------------------------------------
    # /cs ticket export (22 Dec 2026): closed tickets in one file, names hidden
    # ------------------------------------------------------------

    @ticket_group.command(name="export", description="Admin: closed tickets file")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(start="From, YYYY-MM-DD", end="To, YYYY-MM-DD")
    async def export_tickets(self, interaction: discord.Interaction, start: str = None, end: str = None):
        await ticket_export.export_command(interaction, start, end)


async def setup_cog(bot: commands.Bot):
    cog = Tickets(bot)
    await bot.add_cog(cog)
    for command in ticket_group.walk_commands():
        command.binding = cog
    cog.setup.binding = cog
    cog.close.binding = cog
