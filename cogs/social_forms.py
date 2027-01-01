"""
The message, buttons and forms of the social post reward: the claim panel,
linking an account, and the staff Remove, Approve, Refuse and Try again
buttons. NOT a cog. The button ids are saved on messages already in Discord,
so they must never change. Split out of cogs/social_rewards.py on 19 Dec 2026.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from social_check import SITES, SITE_NAMES
from cogs.social_rules import is_staff, link_account, status_text

if TYPE_CHECKING:
    from cogs.social_rewards import SocialRewards


def panel_embed() -> discord.Embed:
    return discord.Embed(
        title="Post about CS:GO Project, get rewarded",
        colour=discord.Colour.blue(),
        description=(
            "Once a day, post about CS:GO Project and get **5 cases** and **24 hours of Supporter**.\n\n"
            "**1.** Connect Discord in the launcher (Settings, **Connect Discord**), if you haven't already.\n"
            "**2.** Press **Link an account** and add your TikTok, YouTube, X or Instagram.\n"
            "**3.** Post gameplay or a launcher screenshot. Start the caption with **#ad** and put "
            "**#csgoproject** in it.\n"
            "**4.** Press **Claim today's reward** and paste the link.\n\n"
            "One claim a day (UK time). Posts must show CS:GO Project. Staff remove junk posts, and three "
            "removals stop you claiming. Already a Supporter or Supporter+? You still get the cases."
        ),
    )


# ----------------------------------------------------------------------------
# Buttons
# ----------------------------------------------------------------------------

class ClaimModal(discord.ui.Modal, title="Claim today's reward"):
    link = discord.ui.TextInput(label="Link to your post", placeholder="https://www.tiktok.com/@you/video/...",
                                max_length=400)

    def __init__(self, cog: "SocialRewards"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.process_claim(interaction.guild, interaction.user, str(self.link.value))
        await interaction.followup.send(text, ephemeral=True)


class LinkModal(discord.ui.Modal):
    account = discord.ui.TextInput(label="Your account name or profile link", placeholder="@yourname",
                                   max_length=200)

    def __init__(self, site: str):
        super().__init__(title=f"Link your {SITE_NAMES[site]} account")
        self.site = site

    async def on_submit(self, interaction: discord.Interaction):
        _ok, text = link_account(interaction.user.id, self.site, str(self.account.value))
        await interaction.response.send_message(text, ephemeral=True)


class SitePicker(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)

    @discord.ui.select(placeholder="Which site?",
                       options=[discord.SelectOption(label=SITE_NAMES[s], value=s) for s in SITES])
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        await interaction.response.send_modal(LinkModal(select.values[0]))


# The buttons for claiming a social post.
class ClaimPanel(discord.ui.View):
    def __init__(self, cog: "SocialRewards"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Claim today's reward", style=discord.ButtonStyle.success,
                       custom_id="social_claim_button")
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ClaimModal(self.cog))

    @discord.ui.button(label="Link an account", style=discord.ButtonStyle.primary, custom_id="social_link_button")
    async def link(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Which account do you want to link?", view=SitePicker(),
                                                ephemeral=True)

    @discord.ui.button(label="My status", style=discord.ButtonStyle.secondary, custom_id="social_status_button")
    async def status(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(status_text(interaction.user.id), ephemeral=True)


class RemoveView(discord.ui.View):
    """Under each repost. Staff only."""

    def __init__(self, cog: "SocialRewards"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, custom_id="social_remove_button")
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can remove a post's reward.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.remove_claim(interaction.guild, interaction.message, interaction.user)
        await interaction.followup.send(text, ephemeral=True)


class ReviewView(discord.ui.View):
    """In the staff channel, for posts the bot can't read itself."""

    def __init__(self, cog: "SocialRewards"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="social_approve_button")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.review_claim(interaction.guild, interaction.message, interaction.user, True)
        await interaction.followup.send(text, ephemeral=True)

    @discord.ui.button(label="Refuse", style=discord.ButtonStyle.secondary, custom_id="social_refuse_button")
    async def refuse(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.review_claim(interaction.guild, interaction.message, interaction.user, False)
        await interaction.followup.send(text, ephemeral=True)


class RetryDayView(discord.ui.View):
    """On the staff message when a day of Supporter couldn't be given
    (22 Nov 2026). Staff press it once the website side is fixed."""

    def __init__(self, cog: "SocialRewards"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Try again", style=discord.ButtonStyle.primary, custom_id="social_retry_day_button")
    async def retry(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.retry_day(interaction.guild, interaction.message, interaction.user)
        await interaction.followup.send(text, ephemeral=True)
