import asyncio
from datetime import datetime, timezone, timedelta

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data, send_log, is_moderator
from shared import cs, is_quiet_delete

# How long to give Discord to write the audit-log entry for a deletion.
AUDIT_WAIT_SECONDS = 2


def _clip(text: str, limit: int = 1024) -> str:
    """Discord refuses an embed field over 1024 characters, and a refused log
    message is lost without a word, so long message text is shortened."""
    text = text or "No content"
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Logs(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ------------------------------------------------------------
    # /cs setlogs
    # ------------------------------------------------------------

    @cs.command(name="setlogs", description="Set the log channels")
    @app_commands.checks.has_permissions(administrator=True)
    async def setlogs(
        self,
        interaction: discord.Interaction,
        audit_log_channel: discord.TextChannel,
        moderation_log_channel: discord.TextChannel,
        ticket_log_channel: discord.TextChannel
    ):
        data["config"]["audit_log_channel_id"] = audit_log_channel.id
        data["config"]["moderation_log_channel_id"] = moderation_log_channel.id
        data["config"]["ticket_log_channel_id"] = ticket_log_channel.id

        save_data(data)

        await interaction.response.send_message(
            f"Logs configured:\nAudit: {audit_log_channel.mention}\n"
            f"Moderation: {moderation_log_channel.mention}\nTickets: {ticket_log_channel.mention}",
            ephemeral=True
        )

    # ------------------------------------------------------------
    # Audit logs
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        embed = discord.Embed(title="Channel Created", color=discord.Color.green())
        embed.add_field(name="Channel", value=channel.mention)
        await send_log(data["config"]["audit_log_channel_id"], channel.guild, embed)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        embed = discord.Embed(title="Channel Deleted", color=discord.Color.red())
        embed.add_field(name="Channel", value=channel.name)
        await send_log(data["config"]["audit_log_channel_id"], channel.guild, embed)

    @commands.Cog.listener()
    async def on_message_delete(self, message):
        # Deleted direct messages have no server and no audit log to read.
        if message.author.bot or message.guild is None:
            return
        # Deleted by /cs mod deletehistory, which logs one summary instead.
        if is_quiet_delete(message.id):
            return

        guild = message.guild
        moderator = None

        # 7 Oct 2026, two changes. (1) The audit log was read up to three
        # times for EVERY deleted message, because a member deleting their own
        # message never has an entry to find, so all three tries always ran:
        # three requests and four seconds each. It is now read once, after a
        # short wait for Discord to write the entry. (2) Only "no permission"
        # was caught, so any other answer from Discord (busy, rate limited)
        # stopped this handler and the deletion was not logged at all. Any
        # Discord error now falls through to the plain "Message Deleted" entry.
        try:
            await asyncio.sleep(AUDIT_WAIT_SECONDS)
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.message_delete):
                if (
                    entry.target
                    and entry.target.id == message.author.id
                    and entry.extra.channel.id == message.channel.id
                    and entry.created_at > datetime.now(timezone.utc) - timedelta(seconds=20)
                    and is_moderator(guild, entry.user)
                ):
                    moderator = entry.user
                    break
        except discord.Forbidden:
            print("Missing 'View Audit Log' permission; cannot detect moderator deletions.")
        except (discord.HTTPException, AttributeError) as error:
            botlog.swallowed("logs: reading the audit log for a deleted message", error)

        if moderator:
            embed = discord.Embed(
                title="Message Deleted by Moderator/Admin", color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="Moderator", value=moderator.mention, inline=True)
            embed.add_field(name="Author", value=message.author.mention, inline=True)
            embed.add_field(name="Channel", value=message.channel.mention, inline=True)
            embed.add_field(name="Content", value=_clip(message.content), inline=False)

            await send_log(data["config"]["moderation_log_channel_id"], guild, embed)
            return

        embed = discord.Embed(
            title="Message Deleted", color=discord.Color.red(), timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="Author", value=message.author.mention, inline=True)
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        embed.add_field(name="Content", value=_clip(message.content), inline=False)

        await send_log(data["config"]["audit_log_channel_id"], guild, embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.author.bot or before.content == after.content or before.guild is None:
            return

        embed = discord.Embed(
            title="Message Edited", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="Author", value=before.author.mention, inline=True)
        embed.add_field(name="Channel", value=before.channel.mention, inline=True)
        embed.add_field(name="Original", value=_clip(before.content), inline=False)
        embed.add_field(name="Edited", value=_clip(after.content), inline=False)

        await send_log(data["config"]["audit_log_channel_id"], before.guild, embed)

    # ------------------------------------------------------------
    # Moderation logs (passive - reflects native Discord moderation too)
    # ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        embed = discord.Embed(
            title="Member Banned", color=discord.Color.red(), timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="User", value=f"{user} ({user.id})")
        await send_log(data["config"]["moderation_log_channel_id"], guild, embed)

    # A nickname or a role changed: writes it to the log channel.
    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.nick != after.nick:
            embed = discord.Embed(
                title="Nickname Changed", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="Member", value=after.mention)
            embed.add_field(name="Before", value=before.nick or "None")
            embed.add_field(name="After", value=after.nick or "None")
            await send_log(data["config"]["moderation_log_channel_id"], after.guild, embed)

        if before.timed_out_until != after.timed_out_until:
            embed = discord.Embed(
                title="Timeout Updated", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="Member", value=after.mention)
            embed.add_field(
                name="Timeout Until",
                value=after.timed_out_until.strftime("%Y-%m-%d %H:%M UTC") if after.timed_out_until else "Removed"
            )
            await send_log(data["config"]["moderation_log_channel_id"], after.guild, embed)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if before.mute != after.mute:
            embed = discord.Embed(
                title="Voice Mute Updated", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="Member", value=member.mention)
            embed.add_field(name="Muted", value=str(after.mute))
            await send_log(data["config"]["moderation_log_channel_id"], member.guild, embed)

        if before.deaf != after.deaf:
            embed = discord.Embed(
                title="Voice Deafen Updated", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="Member", value=member.mention)
            embed.add_field(name="Deafened", value=str(after.deaf))
            await send_log(data["config"]["moderation_log_channel_id"], member.guild, embed)


async def setup_cog(bot: commands.Bot):
    cog = Logs(bot)
    await bot.add_cog(cog)
    cog.setlogs.binding = cog
