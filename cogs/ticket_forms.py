"""
The ticket panel's buttons and the form each one opens. NOT a cog. What each
form asks is in cogs/ticket_topics.py. Split out of cogs/tickets.py on
19 Dec 2026.
"""
import discord

import botlog
from storage import data, save_data
from cogs.ticket_common import TicketError, _reply, form_answers, is_staff, ticket_kind
from cogs.ticket_open import open_ticket
from cogs.ticket_panel import PANEL_TEXT, _panel_message, panel_embed
from cogs.ticket_topics import MIN_SUMMARY_LETTERS, MIN_SUMMARY_WORDS, TOPICS


def too_thin(summary: str) -> bool:
    """True when the description says nothing ("help", "aaaaaaaaaaaaaaaaaaaa")."""
    words = summary.split()
    letters = len("".join(words))
    return letters < MIN_SUMMARY_LETTERS or len(words) < MIN_SUMMARY_WORDS or len(set(summary.lower())) < 6


def steam_on_file(member) -> str:
    player = data["players"].get(str(member.id)) or {}
    steam_id = player.get("steam_id")
    if not steam_id:
        return "None on file."
    proven = "proven through the launcher" if player.get("steam_link_verified") else "typed in by them, not proven"
    name = player.get("cs_name") or player.get("steam_name") or "name not known"
    return f"`{steam_id}` ({name}; {proven})\nhttps://steamcommunity.com/profiles/{steam_id}"


def open_support_ticket_of(member):
    """The channel of the support ticket this member already has open, if any."""
    for channel_id, ticket in data["open_tickets"].items():
        if ticket.get("user_id") == member.id and ticket_kind(ticket) == "support":
            channel = member.guild.get_channel(int(channel_id))
            if channel is not None:
                return channel
    return None


class TicketFormModal(discord.ui.Modal):
    """The form behind each panel button. Built from TOPICS."""

    def __init__(self, topic_key: str):
        topic = TOPICS[topic_key]
        super().__init__(title=topic["button"][:45], custom_id=f"csticket:form:{topic_key}")
        self.topic_key = topic_key
        self.boxes = {}
        for question in topic["questions"]:
            required = bool(question.get("required"))
            box = discord.ui.TextInput(
                label=question["label"],
                placeholder=question.get("placeholder"),
                style=discord.TextStyle.paragraph if question.get("long") else discord.TextStyle.short,
                required=required,
                min_length=question.get("min") if required else None,
                max_length=question.get("max", 300),
                custom_id=question["id"],
            )
            self.boxes[question["id"]] = box
            self.add_item(box)

    async def on_submit(self, interaction: discord.Interaction):
        # Nothing here on purpose (16 Dec 2026), the same as the close form.
        # The bot forgets every open form when it restarts, so a ticket form
        # opened before a restart was thrown away on Submit and Discord said
        # "Something went wrong". The sent form is now handled by
        # Tickets.on_interaction (handle_ticket_form), which works whether or
        # not the bot still remembers this form.
        return

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        # Only reached if discord.py could not read the form back into this
        # object. Tickets.on_interaction still opens the ticket, so just note it.
        botlog.swallowed("tickets: reading the ticket form back into the form object", error)


async def start_ticket_form(interaction: discord.Interaction, topic_key: str) -> None:
    """A panel button was pressed: show the form, unless they already have a ticket."""
    member = interaction.user
    if interaction.guild is None or getattr(member, "guild", None) is None:
        await _reply(interaction, "Please use this inside the CS:GO Project server.")
        return
    if is_staff(member):
        # Staff: no form, no limit. The ticket opens straight away.
        await open_staff_ticket(interaction, topic_key)
        return
    existing = open_support_ticket_of(member)
    if existing is not None:
        botlog.decision("tickets", f"no form for {botlog.who(member)}: they already have #{existing.name}")
        await _reply(
            interaction,
            f"You already have an open ticket: {existing.mention}. Please use that one, or close it before "
            "opening a new one.",
        )
        return
    await interaction.response.send_modal(TicketFormModal(topic_key))


async def open_staff_ticket(interaction: discord.Interaction, topic_key: str) -> None:
    """A staff member pressed a panel button: open a ticket at once, with no
    form, no evidence list and no limit on how many they have open. Closing
    it asks for no star rating, so staff never rate their own support."""
    member = interaction.user
    topic = TOPICS[topic_key]
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
    except discord.HTTPException as error:
        botlog.swallowed("tickets: acknowledging a staff ticket", error)
    try:
        channel, number = await open_ticket(
            interaction.guild,
            member,
            kind="support",
            name_prefix=topic["prefix"],
            title=f"Ticket #{{number}}: {topic['button']}",
            description=f"Staff ticket opened by {member.mention}.",
            fields=[("Kind", topic["button"]), ("Opened by", "Staff")],
            log_fields=[("Kind", topic["button"]), ("Opened by", "Staff (no form)")],
            extra={"topic": topic_key, "topic_name": topic["button"], "staff_ticket": True},
        )
    except TicketError as error:
        await _reply(interaction, error.text + (f" {error.channel.mention}" if error.channel else ""))
        return
    botlog.decision("tickets", f"opened staff ticket #{number:04d} for {botlog.who(member)} with no form")
    await _reply(interaction, f"Your ticket is open: {channel.mention}.")


async def submit_ticket_form(interaction: discord.Interaction, topic_key: str, answers: dict) -> None:
    """Check what they typed, open the ticket with it, and ask for the files."""
    member = interaction.user
    guild = interaction.guild
    topic = TOPICS[topic_key]
    if guild is None or getattr(member, "guild", None) is None:
        await _reply(interaction, "Please use this inside the CS:GO Project server.")
        return

    answers = {key: " ".join((value or "").split()) if key != "summary" else (value or "").strip()
               for key, value in answers.items()}
    summary = answers.get("summary", "")
    if too_thin(summary):
        botlog.decision("tickets", f"refused a ticket form from {botlog.who(member)}: description too short: {summary!r}")
        await _reply(
            interaction,
            "That description is too short for staff to work with, so no ticket was opened. Press the button "
            "again and say what's going wrong in a sentence or two: what you were doing, and what happened."
            + (f"\n\nYou wrote: {summary[:300]}" if summary else ""),
        )
        return

    # Making a channel can take longer than the three seconds Discord allows
    # for an answer, so say "working on it" first.
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
    except discord.HTTPException as error:
        botlog.swallowed("tickets: acknowledging the ticket form", error)

    fields = [("Kind of problem", topic["button"]), ("The problem", summary)]
    for question in topic["questions"]:
        if question["id"] != "summary" and answers.get(question["id"]):
            fields.append((question["label"], answers[question["id"]]))
    fields.append(("Steam account on file", steam_on_file(member)))

    try:
        channel, number = await open_ticket(
            guild,
            member,
            kind="support",
            name_prefix=topic["prefix"],
            title=f"Ticket #{{number}}: {topic['button']}",
            description=(
                f"{member.mention}, thanks for the details. A staff member will answer you here.\n\n"
                "**Please send what's asked for in the message below now.** Staff can then help you straight "
                "away, instead of having to ask for it first."
            ),
            fields=fields,
            log_fields=[("Kind of problem", topic["button"]), ("The problem", summary[:300])],
            extra={"topic": topic_key, "topic_name": topic["button"], "summary": summary[:1000]},
        )
    except TicketError as error:
        await _reply(interaction, error.text + (f" {error.channel.mention}" if error.channel else ""))
        return

    wanted = discord.Embed(
        title="What to send us now", description=topic["evidence"], color=discord.Color.blue()
    )
    wanted.set_footer(text="Drag the files into this channel, or press the + next to the message box.")
    try:
        await channel.send(embed=wanted)
    except discord.HTTPException as error:
        botlog.problem(f"Ticket #{number:04d} was opened but the list of what to send could not be posted", error)

    await _reply(
        interaction,
        f"Your ticket is open: {channel.mention}. Please send the files it asks for there.",
    )


def _panel_button(topic_key: str) -> discord.ui.Button:
    topic = TOPICS[topic_key]
    button = discord.ui.Button(
        label=topic["button"], emoji=topic["emoji"], style=discord.ButtonStyle.secondary,
        custom_id=f"csticket:open:{topic_key}",
    )

    async def pressed(interaction: discord.Interaction):
        await start_ticket_form(interaction, topic_key)

    button.callback = pressed
    return button


class TicketPanelView(discord.ui.View):
    """The buttons under the ticket panel. Lasting: they still work after a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for index, topic_key in enumerate(TOPICS):
            button = _panel_button(topic_key)
            button.row = index // 4
            self.add_item(button)


async def upgrade_old_panel(guild, channel=None) -> bool:
    """Turn the old react-to-open panel into the panel with buttons, in
    place: same message, same channel. Done once. True when it was changed."""
    config = data["config"]
    if not config.get("panel_message_id") or config.get("panel_style") == "buttons":
        return False
    message, place = await _panel_message(guild, channel)
    if message is None:
        botlog.problem(
            "The ticket panel message could not be found, so it still has no buttons. "
            "Run /cs setup again to post a new panel."
        )
        return False
    old = message.embeds[0] if getattr(message, "embeds", None) else None
    old_text = (getattr(old, "description", None) or "").strip()
    config["panel_title"] = getattr(old, "title", None) or "Support Tickets"
    if not old_text or "react" in old_text.lower() or "emoji" in old_text.lower():
        config["panel_description"] = PANEL_TEXT   # the old words told people to react
    else:
        config["panel_description"] = f"{old_text}\n\n{PANEL_TEXT}"
    try:
        await message.edit(embed=panel_embed(), view=TicketPanelView())
    except discord.HTTPException as error:
        botlog.problem("The ticket panel could not be given its buttons", error)
        return False
    config["panel_style"] = "buttons"
    config["panel_channel_id"] = place.id
    save_data(data)
    try:
        await message.clear_reactions()
    except discord.HTTPException as error:
        # Needs Manage Messages. Without it, at least the bot's own reaction goes.
        botlog.swallowed("tickets: taking the old reactions off the ticket panel", error)
        try:
            await message.remove_reaction(config.get("emoji") or "🎫", guild.me)
        except (discord.HTTPException, AttributeError, TypeError) as own_error:
            botlog.swallowed("tickets: taking the bot's own reaction off the ticket panel", own_error)
    botlog.decision("tickets", f"the ticket panel in #{getattr(place, 'name', '?')} now has buttons and a form")
    return True


TICKET_FORM_PREFIX = "csticket:form:"


async def handle_ticket_form(interaction: discord.Interaction) -> bool:
    """A ticket form was sent (16 Dec 2026). True when it was one of ours and
    was dealt with. Read straight from what Discord sends, so it still works
    for a form that was opened before the bot restarted."""
    payload = interaction.data or {}
    custom_id = payload.get("custom_id") or ""
    if not custom_id.startswith(TICKET_FORM_PREFIX):
        return False
    topic_key = custom_id[len(TICKET_FORM_PREFIX):]
    if topic_key not in TOPICS:
        # a kind of ticket that has since been taken off the panel
        await _reply(
            interaction,
            "That kind of ticket isn't on the panel any more. Press one of the buttons under the ticket panel again.",
        )
        return True
    answers = form_answers(payload)
    try:
        await submit_ticket_form(interaction, topic_key, answers)
    except Exception as error:  # noqa: BLE001
        reference = botlog.new_reference()
        botlog.problem(f"Ticket form failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(
            interaction,
            f"Something went wrong opening your ticket. Please tell staff and quote reference `{reference}`.",
        )
    return True
