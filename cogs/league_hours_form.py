"""
The form that asks a team member when they can play. NOT a cog. The button id
(csleague:hours) is saved on messages already in Discord, so it must never
change. Split out of cogs/league.py on 19 Dec 2026.
"""
from __future__ import annotations

import time

import discord

import botlog
from storage import data, save_data
from cogs.league_common import conf

ZONE_HINTS = {
    -8: "Los Angeles", -7: "Denver", -6: "Chicago", -5: "New York", -3: "Brazil, Argentina",
    0: "UK in winter", 1: "UK in summer, Central Europe in winter", 2: "Central Europe in summer",
    3: "Turkey, Moscow", 4: "Dubai", 7: "Thailand, Vietnam", 8: "China, Singapore, Perth",
    9: "Japan, Korea", 10: "Sydney", 12: "New Zealand",
}


# ---------------------------------------------------------------------------
# The availability form
# ---------------------------------------------------------------------------

async def _reply(interaction: discord.Interaction, text: str, view=None) -> None:
    kwargs = {"ephemeral": True}
    if view is not None:
        kwargs["view"] = view
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, **kwargs)
        else:
            await interaction.response.send_message(text, **kwargs)
    except discord.HTTPException as error:
        botlog.swallowed("league: answering the member", error)


class HoursForm(discord.ui.View):
    """Shown only to the player who pressed the button. Four menus and Save."""

    # The form where a player fills in when they can play.
    def __init__(self, cog, existing: dict | None = None):
        super().__init__(timeout=600)
        self.cog = cog
        existing = existing or {}
        self.days = list(existing.get("days") or [])
        self.start = existing.get("from")
        self.end = existing.get("to")
        self.offset = existing.get("utc_offset")

        days = discord.ui.Select(
            placeholder="Which days can you usually play?", min_values=1, max_values=7, row=0,
            options=[discord.SelectOption(label=name, value=str(i), default=i in self.days)
                     for i, name in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                                               "Saturday", "Sunday"))])
        start = discord.ui.Select(
            placeholder="From what time? (your own time)", row=1,
            options=[discord.SelectOption(label=f"From {h:02d}:00", value=str(h), default=self.start == h)
                     for h in range(24)])
        end = discord.ui.Select(
            placeholder="Until what time? (your own time)", row=2,
            options=[discord.SelectOption(label=f"Until {h:02d}:00", value=str(h), default=self.end == h)
                     for h in range(24)])
        zone = discord.ui.Select(
            placeholder="Your time zone", row=3,
            options=[discord.SelectOption(
                label=f"UTC{o:+d}" if o else "UTC", value=str(o), description=ZONE_HINTS.get(o),
                default=self.offset == o) for o in range(-11, 14)])

        async def on_days(interaction: discord.Interaction):
            self.days = sorted(int(v) for v in days.values)
            await interaction.response.defer()

        async def on_start(interaction: discord.Interaction):
            self.start = int(start.values[0])
            await interaction.response.defer()

        async def on_end(interaction: discord.Interaction):
            self.end = int(end.values[0])
            await interaction.response.defer()

        async def on_zone(interaction: discord.Interaction):
            self.offset = int(zone.values[0])
            await interaction.response.defer()

        days.callback, start.callback, end.callback, zone.callback = on_days, on_start, on_end, on_zone
        for item in (days, start, end, zone):
            self.add_item(item)

    @discord.ui.button(label="Save", style=discord.ButtonStyle.success, row=4)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.days or self.start is None or self.end is None or self.offset is None:
            await _reply(interaction, "Pick something in all four menus first, then press Save.")
            return
        conf()["player_hours"][str(interaction.user.id)] = {
            "days": self.days, "from": self.start, "to": self.end, "utc_offset": self.offset,
            "saved_at": time.time(),
        }
        save_data(data)
        botlog.decision("league", f"{botlog.who(interaction.user)} saved their availability")
        await _reply(interaction, "Saved. Your team can see it in the Team availability message. "
                                  "Press the button again any time to change it.")
        try:
            await self.cog.refresh_hours_for_member(interaction.guild, interaction.user)
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("league: refreshing the team availability message", error)


class AskView(discord.ui.View):
    """The button under the bot's "when can you play?" message. Persistent."""

    def __init__(self, cog=None):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Set my availability", emoji="\U0001F5D3️",
                       style=discord.ButtonStyle.primary, custom_id="csleague:hours")
    async def hours(self, interaction: discord.Interaction, button: discord.ui.Button):
        existing = conf()["player_hours"].get(str(interaction.user.id))
        await _reply(interaction,
                     "When can you usually play? Pick your days, the hours in your own time, and your "
                     "time zone, then press Save.",
                     view=HoursForm(self.cog, existing))

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"The availability button failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")
