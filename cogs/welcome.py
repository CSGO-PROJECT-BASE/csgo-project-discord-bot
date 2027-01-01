# A part of the bot (cog). Join and leave messages. /cs welcome setjoin,
# setleave, toggle, test.

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data
from shared import cs, staff_check

welcome_group = app_commands.Group(name="welcome", description="Welcome / leave message settings", parent=cs)


def render(template: str, member: discord.Member, guild: discord.Guild) -> str:
    return (
        template
        .replace("{mention}", member.mention)
        .replace("{user}", str(member))
        .replace("{name}", member.display_name)
        .replace("{server}", guild.name)
        .replace("{count}", str(guild.member_count))
    )


# The part that greets new members and says goodbye.
class Welcome(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        cfg = data["welcome"]
        if not cfg.get("enabled") or not cfg.get("channel_id"):
            return
        channel = member.guild.get_channel(cfg["channel_id"])
        if not channel:
            return

        embed = discord.Embed(
            description=render(cfg["join_message"], member, member.guild),
            color=discord.Color.green()
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            botlog.swallowed("welcome.on_member_join", error)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        cfg = data["welcome"]
        if not cfg.get("leave_enabled") or not cfg.get("leave_channel_id"):
            return
        channel = member.guild.get_channel(cfg["leave_channel_id"])
        if not channel:
            return

        embed = discord.Embed(
            description=render(cfg["leave_message"], member, member.guild),
            color=discord.Color.red()
        )
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            botlog.swallowed("welcome.on_member_remove", error)

    # ------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------

    @welcome_group.command(name="setjoin", description="Configure the welcome message")
    @app_commands.describe(message="Placeholders: {mention} {user} {name} {server} {count}")
    @staff_check()
    async def setjoin(self, interaction: discord.Interaction, channel: discord.TextChannel, message: str = None):
        data["welcome"]["channel_id"] = channel.id
        data["welcome"]["enabled"] = True
        if message:
            data["welcome"]["join_message"] = message
        save_data(data)
        await interaction.response.send_message(f"Welcome messages will be sent in {channel.mention}.", ephemeral=True)

    @welcome_group.command(name="setleave", description="Configure the leave message")
    @app_commands.describe(message="Placeholders: {user} {name} {server} {count}")
    @staff_check()
    async def setleave(self, interaction: discord.Interaction, channel: discord.TextChannel, message: str = None):
        data["welcome"]["leave_channel_id"] = channel.id
        data["welcome"]["leave_enabled"] = True
        if message:
            data["welcome"]["leave_message"] = message
        save_data(data)
        await interaction.response.send_message(f"Leave messages will be sent in {channel.mention}.", ephemeral=True)

    @welcome_group.command(name="toggle", description="Welcome or leave messages on/off")
    @staff_check()
    async def toggle(self, interaction: discord.Interaction, join: bool = None, leave: bool = None):
        if join is not None:
            data["welcome"]["enabled"] = join
        if leave is not None:
            data["welcome"]["leave_enabled"] = leave
        save_data(data)
        await interaction.response.send_message(
            f"Welcome: **{'ON' if data['welcome']['enabled'] else 'OFF'}**, "
            f"Leave: **{'ON' if data['welcome']['leave_enabled'] else 'OFF'}**"
        )

    @welcome_group.command(name="test", description="Preview the welcome message")
    @staff_check()
    async def test(self, interaction: discord.Interaction):
        cfg = data["welcome"]
        embed = discord.Embed(
            description=render(cfg["join_message"], interaction.user, interaction.guild),
            color=discord.Color.green()
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Welcome(bot)
    await bot.add_cog(cog)
    for command in welcome_group.walk_commands():
        command.binding = cog
