"""
The buttons, menus and forms for reviews and feedback. NOT a cog. The button
ids are saved on messages already in Discord, so they must never change. Split
out of cogs/feedback.py on 19 Dec 2026.
"""
from __future__ import annotations

import discord

import botlog
from cogs.feedback_common import BOX_LABELS, FEEDBACK_KINDS, STAR_WORDS, kind_of, name_for, star_text


# ---------------------------------------------------------------------------
# The buttons, menus and forms
# ---------------------------------------------------------------------------

async def _reply(interaction: discord.Interaction, text: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as error:
        botlog.swallowed("feedback: answering the member", error)


def _wait_text(seconds: int) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


# The form for a review.
class ReviewModal(discord.ui.Modal):
    def __init__(self, cog, stars: int, member):
        super().__init__(title=f"Your review: {stars} out of 5")
        self.cog = cog
        self.stars = stars
        self.shown_name = discord.ui.TextInput(
            label="Name to show on the website", default=name_for(member), min_length=1, max_length=32)
        self.words = discord.ui.TextInput(
            label="Your review (optional)", style=discord.TextStyle.paragraph, required=False, max_length=1000,
            placeholder="What do you think of CS:GO Project?")
        self.add_item(self.shown_name)
        self.add_item(self.words)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.submit_review(interaction, self.stars, str(self.shown_name.value), str(self.words.value or ""))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"A review form failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")


class StarSelect(discord.ui.Select):
    def __init__(self, cog):
        options = [
            discord.SelectOption(label=f"{n} star{'s' if n != 1 else ''}: {STAR_WORDS[n]}", value=str(n),
                                 emoji="⭐", description=star_text(n))
            for n in (5, 4, 3, 2, 1)
        ]
        super().__init__(placeholder="How many stars?", options=options, min_values=1, max_values=1)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ReviewModal(self.cog, int(self.values[0]), interaction.user))


# The form for feedback.
class FeedbackModal(discord.ui.Modal):
    def __init__(self, cog, kind: str):
        _key, label, _emoji, _colour, _title, ask = kind_of(kind)
        super().__init__(title=f"Feedback: {label}"[:45])
        self.cog = cog
        self.kind = kind
        self.words = discord.ui.TextInput(label=BOX_LABELS.get(kind, "Your feedback"),
                                          style=discord.TextStyle.paragraph, min_length=10,
                                          max_length=1500, placeholder=ask[:100])
        self.add_item(self.words)
        self.where = None
        if kind == "bug":
            self.where = discord.ui.TextInput(label="Where and when did it happen? (optional)", required=False,
                                              max_length=200, placeholder="e.g. in the launcher, Mirage, last night")
            self.add_item(self.where)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        where = str(self.where.value or "") if self.where is not None else ""
        await self.cog.submit_feedback(interaction, self.kind, str(self.words.value), where)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"A feedback form failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")


class KindSelect(discord.ui.Select):
    def __init__(self, cog):
        options = [discord.SelectOption(label=label, value=key, emoji=emoji)
                   for key, label, emoji, _c, _t, _a in FEEDBACK_KINDS]
        super().__init__(placeholder="What kind of feedback?", options=options, min_values=1, max_values=1)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(FeedbackModal(self.cog, self.values[0]))


class _OneSelectView(discord.ui.View):
    def __init__(self, select):
        super().__init__(timeout=300)
        self.add_item(select)


class PanelView(discord.ui.View):
    """The two buttons in #leave-feedback. Persistent (works after restarts)."""

    def __init__(self, cog=None):
        super().__init__(timeout=None)
        self.cog = cog

    def _cog(self, interaction):
        return self.cog or interaction.client.get_cog("Feedback")

    @discord.ui.button(label="Leave a review", emoji="⭐", style=discord.ButtonStyle.primary,
                       custom_id="csfeedback:review")
    async def review(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cog(interaction).start_review(interaction)

    @discord.ui.button(label="Send feedback", emoji="\U0001F4AC", style=discord.ButtonStyle.secondary,
                       custom_id="csfeedback:feedback")
    async def feedback(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cog(interaction).start_feedback(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"A feedback button failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")


class ReviewStaffView(discord.ui.View):
    """The Hide / Show button under each review in the staff channel. One
    custom id for every review: the review's number is read from the
    message's footer, so it keeps working after a restart."""

    def __init__(self, cog=None, hidden: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        button = discord.ui.Button(
            label="Show on website" if hidden else "Hide from website",
            emoji="\U0001F441️" if hidden else "\U0001F6AB",
            style=discord.ButtonStyle.success if hidden else discord.ButtonStyle.danger,
            custom_id="csfeedback:togglereview",
        )
        button.callback = self.toggle
        self.add_item(button)

    async def toggle(self, interaction: discord.Interaction):
        cog = self.cog or interaction.client.get_cog("Feedback")
        await cog.toggle_review(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"The review hide button failed for {botlog.who(interaction.user)}, reference {reference}",
                       error)
        await _reply(interaction, f"Something went wrong. Reference `{reference}`.")
