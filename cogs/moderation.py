# A part of the bot (cog). /cs mod ban, unban, kick, mute, unmute, resettoken,
# warn, warnings, clearwarnings, purge, deletehistory, slowmode.

import re
from typing import Optional, Union
from datetime import datetime, timezone, timedelta

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data, send_log
import shared
from shared import cs, staff_check
from cogs import history_delete

mod_group = app_commands.Group(name="mod", description="Moderation actions", parent=cs)

DURATION_RE = re.compile(r"^(\d+)\s*([smhdw])$", re.IGNORECASE)
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str):
    """'10m', '2h', '1d' -> timedelta. Returns None if it doesn't parse."""
    match = DURATION_RE.match(text.strip())
    if not match:
        return None
    amount, unit = match.groups()
    seconds = int(amount) * DURATION_UNITS[unit.lower()]
    return timedelta(seconds=seconds)


def outranks(moderator, target) -> bool:
    """7 Oct 2026: the rule ban and kick already had, now shared with mute,
    unmute and warn (which had no check, so a moderator could time out or
    warn someone senior to them). An administrator may act on anyone; anyone
    else only on members whose highest role is below their own."""
    if moderator.guild_permissions.administrator:
        return True
    return target.top_role < moderator.top_role


class Moderation(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ------------------------------------------------------------
    # Ban / Unban
    # ------------------------------------------------------------

    @mod_group.command(name="ban", description="Ban a member from the server")
    @staff_check()
    @app_commands.describe(
        delete_message_days="Days of messages to delete (0-7)",
        crossban="Also add to CrossBan (default yes)",
    )
    async def ban(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str = "No reason provided",
        delete_message_days: app_commands.Range[int, 0, 7] = 0,
        crossban: bool = True,
    ):
        if user.top_role >= interaction.user.top_role and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You can't ban someone with an equal or higher role than you.", ephemeral=True
            )
            return

        # 17 Oct 2026: tells cogs/crossban.py the plain reason and who banned
        # them, or not to share this ban at all.
        shared.note_ban(user.id, share=crossban, reason=reason, moderator_id=interaction.user.id)
        try:
            await interaction.guild.ban(
                user, reason=f"{interaction.user}: {reason}", delete_message_seconds=delete_message_days * 86400
            )
        except discord.Forbidden:
            shared.take_ban_note(user.id)
            await interaction.response.send_message("I don't have permission to ban that user.", ephemeral=True)
            return

        embed = discord.Embed(title="Member Banned", color=discord.Color.red(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=f"{user} ({user.id})", inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="CrossBan", value="Shared" if crossban else "Not shared", inline=True)
        # Answer first (Discord allows three seconds), then log.
        await interaction.response.send_message(f"🔨 Banned **{user}**.\nReason: {reason}")
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

    @mod_group.command(name="unban", description="Unban a user by their ID")
    @staff_check()
    async def unban(self, interaction: discord.Interaction, user_id: str, reason: str = "No reason provided"):
        try:
            user = await self.bot.fetch_user(int(user_id))
            await interaction.guild.unban(user, reason=f"{interaction.user}: {reason}")
        except (ValueError, discord.NotFound):
            await interaction.response.send_message("That user ID isn't valid or isn't banned.", ephemeral=True)
            return
        except discord.Forbidden:
            await interaction.response.send_message("I don't have permission to unban that user.", ephemeral=True)
            return

        embed = discord.Embed(title="Member Unbanned", color=discord.Color.green(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=f"{user} ({user.id})", inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        await interaction.response.send_message(f"✅ Unbanned **{user}**.")
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

    # ------------------------------------------------------------
    # Kick
    # ------------------------------------------------------------

    # Command: kicks a member. Nobody can kick somebody with the same or a
    # higher role.
    @mod_group.command(name="kick", description="Kick a member from the server")
    @staff_check()
    async def kick(self, interaction: discord.Interaction, user: discord.Member, reason: str = "No reason provided"):
        if user.top_role >= interaction.user.top_role and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You can't kick someone with an equal or higher role than you.", ephemeral=True
            )
            return

        try:
            await interaction.guild.kick(user, reason=f"{interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.response.send_message("I don't have permission to kick that user.", ephemeral=True)
            return

        embed = discord.Embed(title="Member Kicked", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=f"{user} ({user.id})", inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        await interaction.response.send_message(f"👢 Kicked **{user}**.\nReason: {reason}")
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

    # ------------------------------------------------------------
    # Timeout (mute) / Untimeout
    # ------------------------------------------------------------

    @mod_group.command(name="mute", description="Timeout a member (e.g. 10m, 2h, 1d)")
    @staff_check()
    async def mute(
        self, interaction: discord.Interaction, user: discord.Member, duration: str, reason: str = "No reason provided"
    ):
        delta = parse_duration(duration)
        if delta is None:
            await interaction.response.send_message(
                "Invalid duration. Use a number plus s/m/h/d/w, e.g. `10m`, `2h`, `1d`.", ephemeral=True
            )
            return
        if delta > timedelta(days=28):
            await interaction.response.send_message("Timeouts can't exceed 28 days.", ephemeral=True)
            return
        if not outranks(interaction.user, user):
            await interaction.response.send_message(
                "You can't mute someone with an equal or higher role than you.", ephemeral=True
            )
            return

        try:
            await user.timeout(delta, reason=f"{interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.response.send_message("I don't have permission to timeout that user.", ephemeral=True)
            return

        until = datetime.now(timezone.utc) + delta
        embed = discord.Embed(title="Member Muted (Timeout)", color=discord.Color.orange(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=user.mention, inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Until", value=until.strftime("%Y-%m-%d %H:%M UTC"), inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        await interaction.response.send_message(f"🔇 Muted **{user}** for {duration}.\nReason: {reason}")
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

    @mod_group.command(name="unmute", description="End a member's timeout and any spam mute")
    @staff_check()
    @app_commands.describe(
        everything="Also clear 'cannot send' blocks that are not spam mutes")
    # Command: lifts a mute, whichever way it was given.
    async def unmute(self, interaction: discord.Interaction, user: discord.Member,
                     reason: str = "No reason provided", everything: bool = False):
        if not outranks(interaction.user, user):
            await interaction.response.send_message(
                "You can't unmute someone with an equal or higher role than you.", ephemeral=True
            )
            return
        await interaction.response.defer()
        # 14 Nov 2026: a spam mute from the auto-mod is not a Discord timeout,
        # it is a "cannot send messages" setting on the channel they spammed.
        # This command only removed timeouts, so the member stayed muted in
        # that channel after a moderator unmuted them. It now ends both.
        had_timeout = user.is_timed_out()
        timeout_failed = False
        if had_timeout:
            try:
                await user.timeout(None, reason=f"{interaction.user}: {reason}")
            except discord.HTTPException:
                timeout_failed = True
        from cogs.automod import end_spam_mutes
        cleared, failed, left_alone = await end_spam_mutes(
            interaction.guild, user, interaction.user, everything=everything)

        lines = []
        if had_timeout and not timeout_failed:
            lines.append("Their timeout is removed.")
        if timeout_failed:
            lines.append("I don't have permission to remove their timeout.")
        if cleared:
            lines.append(f"They can send messages again in: {', '.join(cleared)}.")
        if failed:
            lines.append(f"I couldn't change: {', '.join(failed)} (I'm missing permission there).")
        if left_alone:
            lines.append(f"They still can't send in: {', '.join(left_alone[:15])}. That block was not put there "
                         "by the auto-mod, so I left it alone. Run this again with `everything: True` to clear it too.")
        if not had_timeout and not cleared and not failed and not left_alone:
            await interaction.followup.send(f"**{user}** isn't muted.")
            return
        botlog.decision(
            "moderation",
            f"{botlog.who(interaction.user)} unmuted {botlog.who(user)}: timeout "
            f"{'removed' if had_timeout and not timeout_failed else 'none'}, spam mutes ended in {len(cleared)} channel(s)",
        )
        embed = discord.Embed(title="Member Unmuted", color=discord.Color.green(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=user.mention, inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="What changed", value="\n".join(lines)[:1000], inline=False)
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)
        await interaction.followup.send((f"🔊 Unmuted **{user}**.\n" + "\n".join(lines))[:1900])

    # ------------------------------------------------------------
    # Launcher account unlock (14 Nov 2026)
    # ------------------------------------------------------------

    @mod_group.command(name="resettoken",
                       description="Unlock a launcher account: reset its identity token on the host")
    @staff_check()
    @app_commands.describe(
        steam_id="The account's 17-digit Steam id",
        user="Or the Discord member, if they linked the account with Connect Discord",
        reason="Why (written in the moderation log)")
    async def resettoken(self, interaction: discord.Interaction, reason: str,
                         steam_id: Optional[str] = None, user: Optional[discord.Member] = None):
        """The identity token is the auth_token in the host's players table.
        Emptying it lets the next launcher that signs in to the account claim
        it, so only a moderator who has checked the request may do it. The
        launcher's "Open a ticket" button brings the request to a ticket with
        the same reset as a button (cogs/identity_resets.py)."""
        from cogs import ban_on_request, identity_resets
        steam = (steam_id or "").strip()
        if not steam and user is not None:
            player = data.get("players", {}).get(str(user.id))
            from storage import is_proven_link
            if not is_proven_link(player):
                await interaction.response.send_message(
                    f"{user.mention} hasn't linked a launcher account with Connect Discord, so I don't know "
                    "which account is theirs. Use `steam_id` instead.", ephemeral=True)
                return
            steam = str(player["steam_id"])
        if not (steam.isdigit() and len(steam) == 17 and steam.startswith("7656119")):
            await interaction.response.send_message(
                "Give a 17-digit Steam id (it starts with 7656119), or a member who linked their account.",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        ok, problem, answer = await identity_resets.reset_token(steam, interaction.user)
        if not ok:
            await interaction.followup.send(f"The reset didn't go through: {problem}", ephemeral=True)
            return
        name = answer.get("name") or steam
        await identity_resets.log_reset(interaction.guild, interaction.user, steam, name, reason,
                                        bool(answer.get("hadToken", True)))
        await interaction.followup.send(ban_on_request.command_words(name, steam, answer), ephemeral=True,
                                        suppress_embeds=True, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------
    # Warnings
    # ------------------------------------------------------------

    # Command: warns a member and remembers it.
    @mod_group.command(name="warn", description="Warn a member (logged and DMed)")
    @staff_check()
    async def warn(self, interaction: discord.Interaction, user: discord.Member, reason: str):
        if not outranks(interaction.user, user):
            await interaction.response.send_message(
                "You can't warn someone with an equal or higher role than you.", ephemeral=True
            )
            return
        warnings = data["warnings"].setdefault(str(user.id), [])
        warnings.append({
            "reason": reason,
            "moderator_id": interaction.user.id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        save_data(data)

        embed = discord.Embed(title="Member Warned", color=discord.Color.gold(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="User", value=user.mention, inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Total Warnings", value=str(len(warnings)), inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        # Answer first (Discord allows three seconds), then log and DM.
        await interaction.response.send_message(f"⚠️ Warned **{user}** (warning #{len(warnings)}).\nReason: {reason}")
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

        try:
            await user.send(f"You were warned in **{interaction.guild.name}**.\nReason: {reason}")
        except discord.Forbidden as error:
            botlog.swallowed("moderation.warn", error)

    @mod_group.command(name="warnings", description="View a member's warning history")
    @staff_check()
    async def warnings_cmd(self, interaction: discord.Interaction, user: discord.Member):
        warnings = data["warnings"].get(str(user.id), [])
        if not warnings:
            await interaction.response.send_message(f"{user.mention} has no warnings.", ephemeral=True)
            return

        embed = discord.Embed(title=f"Warnings for {user}", color=discord.Color.gold())
        for i, w in enumerate(warnings[-25:], start=1):
            mod = interaction.guild.get_member(w["moderator_id"])
            mod_str = mod.mention if mod else f"<@{w['moderator_id']}>"
            when = datetime.fromisoformat(w["timestamp"]).strftime("%Y-%m-%d %H:%M UTC")
            embed.add_field(name=f"#{i} — {when}", value=f"By {mod_str}: {w['reason']}", inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @mod_group.command(name="clearwarnings", description="Clear all warnings for a member")
    @staff_check()
    async def clearwarnings(self, interaction: discord.Interaction, user: discord.Member):
        count = len(data["warnings"].pop(str(user.id), []))
        save_data(data)
        await interaction.response.send_message(f"Cleared {count} warning(s) for {user.mention}.")

    # ------------------------------------------------------------
    # Purge / Slowmode
    # ------------------------------------------------------------

    @mod_group.command(name="purge", description="Bulk delete recent messages")
    @staff_check()
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: discord.Member = None,
    ):
        await interaction.response.defer(ephemeral=True)

        def check(m):
            return user is None or m.author.id == user.id

        deleted = await interaction.channel.purge(limit=amount, check=check)

        embed = discord.Embed(title="Messages Purged", color=discord.Color.red(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="Channel", value=interaction.channel.mention, inline=True)
        embed.add_field(name="Moderator", value=interaction.user.mention, inline=True)
        embed.add_field(name="Deleted", value=str(len(deleted)), inline=True)
        if user:
            embed.add_field(name="Filtered to", value=user.mention, inline=True)
        await interaction.followup.send(f"🧹 Deleted {len(deleted)} message(s).", ephemeral=True)
        await send_log(data["config"]["moderation_log_channel_id"], interaction.guild, embed)

    # ------------------------------------------------------------
    # Delete everything one person has written (12 Oct 2026)
    # ------------------------------------------------------------

    @mod_group.command(
        name="deletehistory",
        description="Delete someone's messages everywhere",
    )
    @staff_check()
    @app_commands.describe(
        user="The person whose messages to delete",
        user_id="Or their user ID if they left",
        days="Only the last this many days (empty = all)",
        channel="Only this channel (empty = all)",
        reason="Why (shown in the moderation log)",
    )
    async def deletehistory(
        self,
        interaction: discord.Interaction,
        user: Optional[discord.User] = None,
        user_id: Optional[str] = None,
        days: Optional[app_commands.Range[int, 1, 3650]] = None,
        channel: Optional[Union[
            discord.TextChannel, discord.VoiceChannel, discord.StageChannel,
            discord.ForumChannel, discord.Thread,
        ]] = None,
        reason: str = "No reason provided",
    ):
        # Who: the picked user, or a typed ID for someone no longer here.
        if user is not None:
            target_id, label = user.id, f"{user.mention} ({user}, {user.id})"
        elif user_id:
            cleaned = user_id.strip().strip("<@!>")
            if not cleaned.isdigit():
                await interaction.response.send_message(
                    "That user ID isn't valid. It is a long number, e.g. `123456789012345678`.", ephemeral=True
                )
                return
            target_id = int(cleaned)
            try:
                found = await self.bot.fetch_user(target_id)
                label = f"{found.mention} ({found}, {found.id})"
            except discord.HTTPException as error:
                botlog.swallowed("moderation.deletehistory: looking up the user ID", error)
                label = f"<@{target_id}> ({target_id})"
        else:
            await interaction.response.send_message(
                "Pick a member with `user`, or type their ID into `user_id` if they already left.", ephemeral=True
            )
            return

        if self.bot.user and target_id == self.bot.user.id:
            await interaction.response.send_message("I can't delete my own messages this way.", ephemeral=True)
            return
        member = interaction.guild.get_member(target_id)
        if member is not None and member.id != interaction.user.id and not outranks(interaction.user, member):
            await interaction.response.send_message(
                "You can't delete the messages of someone with an equal or higher role than you.", ephemeral=True
            )
            return
        if (interaction.guild.id, target_id) in history_delete.running:
            await interaction.response.send_message(
                "A delete for this person is already running. Its progress message has a Stop button.",
                ephemeral=True,
            )
            return

        job = history_delete.DeleteJob(
            interaction.guild, target_id, label, interaction.user,
            days=days or 0, only_channel=channel, reason=reason,
        )
        log_channel = None
        log_id = data["config"].get("moderation_log_channel_id")
        if log_id:
            log_channel = interaction.guild.get_channel(log_id)

        where = channel.mention if channel is not None else "**every channel, voice chat, thread and forum post**"
        how_far = f"from the last **{days} day(s)**" if days else "from **all of their history**"
        progress_in = log_channel.mention if log_channel else "this channel"
        await interaction.response.send_message(
            f"This will delete every message from {label} in {where}, {how_far}.\n"
            f"It cannot be undone. Messages older than 14 days are deleted one at a time "
            f"(about one a second), so a big history can take a while. "
            f"Progress will show in {progress_in}, with a Stop button.\n\nAre you sure?",
            view=history_delete.ConfirmView(job, log_channel),
            ephemeral=True,
        )

    @mod_group.command(name="slowmode", description="Set slowmode (0 turns it off)")
    @staff_check()
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
        await interaction.channel.edit(slowmode_delay=seconds)
        if seconds == 0:
            await interaction.response.send_message("Slowmode disabled.")
        else:
            await interaction.response.send_message(f"Slowmode set to {seconds} second(s).")


async def setup_cog(bot: commands.Bot):
    cog = Moderation(bot)
    await bot.add_cog(cog)
    for command in mod_group.walk_commands():
        command.binding = cog
