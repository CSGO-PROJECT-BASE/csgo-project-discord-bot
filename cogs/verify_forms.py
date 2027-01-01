"""
The join form, the Start verification button, and the Approve, Deny and
Recheck buttons under a review. NOT a cog. The button ids (csverify:...) are
saved on messages already in Discord, so they must never change. Split out of
cogs/verification.py on 19 Dec 2026.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord

import botlog
from storage import data, save_data
from cogs.verify_common import is_reviewer, records, thresholds

if TYPE_CHECKING:
    from cogs.verification import Verification


# ---------------------------------------------------------------------------
# Views and forms
# ---------------------------------------------------------------------------

# The form a new member fills in.
class ApplyModal(discord.ui.Modal, title="CS:GO Project application"):
    steam = discord.ui.TextInput(
        label="Your Steam profile link",
        placeholder="https://steamcommunity.com/id/yourname",
        max_length=200,
    )
    faceit = discord.ui.TextInput(
        label="FACEIT username or link (type N/A if none)",
        max_length=100,
    )
    # 13 Dec 2026: optional. A FastCup rating of 750+ (set with /cs verify
    # settings) meets the rank rule, if the profile is linked to the same Steam.
    fastcup = discord.ui.TextInput(
        label="FastCup profile link (leave blank if none)",
        placeholder="https://fastcup.net/cs2/id1234567",
        max_length=200,
        required=False,
    )
    found = discord.ui.TextInput(label="How did you find us?", max_length=200)
    hopes = discord.ui.TextInput(
        label="What do you hope to see in CS:GO Project?",
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    def __init__(self, cog: "Verification"):
        super().__init__()
        self.cog = cog
        if not thresholds().rank_on:  # 20 Dec 2026: no rank rule, so nothing to ask
            self.remove_item(self.faceit)
            self.remove_item(self.fastcup)

    async def on_submit(self, interaction: discord.Interaction):
        answers = {
            "steam": self.steam.value.strip(),
            "faceit": (self.faceit.value or "").strip(),
            "fastcup": (self.fastcup.value or "").strip(),
            "found": self.found.value.strip(),
            "hopes": self.hopes.value.strip(),
        }
        await self.cog.process_application(interaction, answers)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        print(f"Verification form error: {error!r}")
        rec = records().get(str(interaction.user.id))
        if rec and rec.get("status") == "checking":
            rec["status"] = "error"
            rec["submitted_at"] = 0  # let them try again straight away
            save_data(data)
        text = "Something went wrong checking your application. Please try again in a minute."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException as error:
            botlog.swallowed("verification.on_error", error)


class PanelView(discord.ui.View):
    def __init__(self, cog: "Verification"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Start verification", style=discord.ButtonStyle.success, custom_id="csverify:start")
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        # 13 Oct 2026: a result that couldn't be DM'd is shown first.
        if await self.cog.show_pending_result(interaction):
            return
        blocked = self.cog.why_cannot_apply(interaction.user)
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        await interaction.response.send_modal(ApplyModal(self.cog))


class DenyReasonModal(discord.ui.Modal, title="Deny application"):
    reason = discord.ui.TextInput(
        label="Reason (the player will see this)",
        style=discord.TextStyle.paragraph,
        max_length=500,
    )

    def __init__(self, cog: "Verification", uid: str):
        super().__init__()
        self.cog, self.uid = cog, uid

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        msg = await self.cog.deny(interaction.guild, self.uid, [self.reason.value], interaction.user)
        await interaction.followup.send(msg, ephemeral=True)


class ReviewView(discord.ui.View):
    """Persistent: the buttons carry no ids, the applicant is looked up from
    the message the buttons sit on."""

    def __init__(self, cog: "Verification"):
        super().__init__(timeout=None)
        self.cog = cog

    async def _target(self, interaction: discord.Interaction) -> str | None:
        if not isinstance(interaction.user, discord.Member) or not is_reviewer(interaction.user):
            await interaction.response.send_message("Only admins and reviewers can decide applications.", ephemeral=True)
            return None
        uid = data["verification"]["review_messages"].get(str(interaction.message.id))
        if not uid:
            await interaction.response.send_message("I can't find the application for this message.", ephemeral=True)
            return None
        return uid

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="csverify:approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = await self._target(interaction)
        if uid:
            await interaction.response.defer(ephemeral=True)
            msg = await self.cog.approve(interaction.guild, uid, interaction.user)
            await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id="csverify:deny")
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = await self._target(interaction)
        if uid:
            await interaction.response.send_modal(DenyReasonModal(self.cog, uid))

    @discord.ui.button(label="Recheck", style=discord.ButtonStyle.secondary, custom_id="csverify:recheck")
    async def recheck(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = await self._target(interaction)
        if uid:
            await interaction.response.defer(ephemeral=True)
            msg = await self.cog.recheck(interaction.guild, uid)
            await interaction.followup.send(msg, ephemeral=True)
