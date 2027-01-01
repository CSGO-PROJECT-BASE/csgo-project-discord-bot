# A part of the bot (cog). /cs serverinfo, userinfo, botlogs.

import os

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from shared import cs


# The part with small commands: server info, user info and the bot's log files.
class Utility(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @cs.command(name="serverinfo", description="Show information about this server")
    async def serverinfo(self, interaction: discord.Interaction):
        guild = interaction.guild
        embed = discord.Embed(title=guild.name, color=discord.Color.blurple(), timestamp=discord.utils.utcnow())
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="Owner", value=str(guild.owner) if guild.owner else "Unknown", inline=True)
        embed.add_field(name="Members", value=str(guild.member_count), inline=True)
        embed.add_field(name="Created", value=discord.utils.format_dt(guild.created_at, "D"), inline=True)
        embed.add_field(name="Text Channels", value=str(len(guild.text_channels)), inline=True)
        embed.add_field(name="Voice Channels", value=str(len(guild.voice_channels)), inline=True)
        embed.add_field(name="Roles", value=str(len(guild.roles)), inline=True)
        embed.add_field(name="Boost Level", value=str(guild.premium_tier), inline=True)
        embed.add_field(name="Boosts", value=str(guild.premium_subscription_count), inline=True)
        await interaction.response.send_message(embed=embed)

    @cs.command(name="userinfo", description="Show information about a member")
    async def userinfo(self, interaction: discord.Interaction, user: discord.Member = None):
        member = user or interaction.user
        embed = discord.Embed(title=str(member), color=member.color if member.color.value else discord.Color.blurple())
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="ID", value=str(member.id), inline=True)
        embed.add_field(name="Nickname", value=member.nick or "None", inline=True)
        embed.add_field(name="Joined Server", value=discord.utils.format_dt(member.joined_at, "R") if member.joined_at else "Unknown", inline=True)
        embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, "R"), inline=True)
        roles = [r.mention for r in member.roles if r.name != "@everyone"]
        embed.add_field(name=f"Roles ({len(roles)})", value=", ".join(roles) if roles else "None", inline=False)
        await interaction.response.send_message(embed=embed)


    # ------------------------------------------------------------
    # /cs botlogs: the log files from the bot host, sent privately
    # ------------------------------------------------------------

    # Command: sends the bot's log files to staff.
    @cs.command(name="botlogs", description="Get the bot's log files")
    @app_commands.checks.has_permissions(administrator=True)
    async def botlogs(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        botlog.flush()
        files, notes = [], []
        for path in botlog.newest_files():
            size = os.path.getsize(path)
            # Discord takes files up to 10 MB from a bot.
            if size > 9 * 1024 * 1024:
                notes.append(f"`{os.path.basename(path)}` is too big to send here; download it from the logs folder on the bot host.")
                continue
            files.append(discord.File(path, filename=os.path.basename(path)))
        if not files:
            await interaction.followup.send(
                "\n".join(notes) or "There are no log files yet. They are made in the `logs` folder on the bot host.",
                ephemeral=True,
            )
            return
        text = (
            "Here are the bot's log files. `errors.log` holds only the problems; `bot.log` holds everything "
            "(every command, button and decision). Older ones are in the `logs` folder on the bot host."
        )
        if not os.path.isfile(botlog.ERROR_LOG) or os.path.getsize(botlog.ERROR_LOG) == 0:
            text += "\nNo errors have been recorded, so there is no `errors.log`."
        await interaction.followup.send("\n".join([text] + notes), files=files, ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Utility(bot)
    await bot.add_cog(cog)
    cog.serverinfo.binding = cog
    cog.userinfo.binding = cog
    cog.botlogs.binding = cog
