# A part of the bot (cog). /cs automod toggle, addword, removeword, listwords,
# invites, spam, unmute, mutes, mentionlimit, exempt.

import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from storage import data, save_data, send_log
from shared import cs, staff_check

automod_group = app_commands.Group(name="automod", description="Auto-mod settings", parent=cs)

INVITE_RE = re.compile(r"(discord\.gg|discord(?:app)?\.com/invite)/\S+", re.IGNORECASE)

# SPAM MUTES END BY THEMSELVES (1 Oct 2026). A member caught spamming loses
# the right to send messages in that one channel. Before this date nothing
# ever gave it back: the mute lasted until a staff member noticed and undid it
# by hand. Now every spam mute is written down in data.json with the time it
# ends (30 minutes by default, changed with /cs automod spam mute_minutes),
# and the bot gives the right back when that time comes, also after a restart.
SPAM_MUTE_REASON = "Auto-mod: message spam"
DEFAULT_SPAM_MUTE_MINUTES = 30
# How many times lifting one mute is tried before the bot gives up on it and
# asks staff to do it by hand.
LIFT_TRIES = 5


def spam_mute_minutes() -> int:
    try:
        return max(1, int(data["automod"].get("spam_mute_minutes") or DEFAULT_SPAM_MUTE_MINUTES))
    except (TypeError, ValueError):
        return DEFAULT_SPAM_MUTE_MINUTES


def spam_mutes() -> list:
    return data["automod"].setdefault("spam_mutes", [])


def _overwrite_for_id(channel, user_id: int):
    """(target, overwrite) for a member id in a channel, or (None, None).
    Works for members who have since left the server."""
    for target, overwrite in channel.overwrites.items():
        if getattr(target, "id", None) == user_id:
            return target, overwrite
    return None, None


async def end_spam_mutes(guild, member, actor, everything: bool = False):
    """End a member's spam mutes now. Returns (cleared, failed, left_alone),
    each a list of channel mentions.

    14 Nov 2026: shared by /cs automod unmute and /cs mod unmute. Before, /cs
    mod unmute only took away a Discord timeout, but the spam mute is a
    "cannot send messages" setting on the one channel, so the member stayed
    muted there after a moderator unmuted them.

    Only the spam mutes the bot has on record are cleared, unless everything
    is True; other "cannot send" settings may have been put there by staff
    on purpose and are listed in left_alone instead."""
    cleared, failed = [], []
    recorded = {r["channel_id"]: r for r in spam_mutes()
                if r["user_id"] == member.id and r.get("guild_id", guild.id) == guild.id}
    left_alone = []
    failed_ids = set()
    for channel in guild.channels:
        try:
            overwrite = channel.overwrites_for(member)
        except Exception:  # noqa: BLE001
            continue
        if overwrite.send_messages is not False:
            continue
        if channel.id not in recorded and not everything:
            left_alone.append(channel.mention)
            continue
        # A recorded spam mute goes back to what they had before it.
        overwrite.send_messages = (recorded.get(channel.id) or {}).get("previous")
        try:
            await channel.set_permissions(
                member, overwrite=None if overwrite.is_empty() else overwrite,
                reason=f"Spam mute ended early by {actor}",
            )
            cleared.append(channel.mention)
        except discord.HTTPException as error:
            botlog.problem(f"Could not end the spam mute of {botlog.who(member)} in #{channel.name}", error)
            failed.append(channel.mention)
            failed_ids.add(channel.id)
    before = len(spam_mutes())
    # In place (the list is shared), and a mute that could not be lifted
    # stays on record so the 30-second check keeps trying it.
    spam_mutes()[:] = [r for r in spam_mutes()
                       if r["user_id"] != member.id or r["channel_id"] in failed_ids]
    if cleared or before != len(spam_mutes()):
        save_data(data)
    return cleared, failed, left_alone


class AutoMod(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # In-memory only: user_id -> deque[timestamp] of recent messages, per channel.
        self._recent_messages = defaultdict(lambda: deque(maxlen=20))
        # When members who have gone quiet are next dropped from the table
        # above, so it does not keep one entry for everyone who ever typed.
        self._next_tidy = 0.0

    async def cog_load(self):
        self.lift_spam_mutes.start()

    async def cog_unload(self):
        self.lift_spam_mutes.cancel()

    # ------------------------------------------------------------
    # Spam mutes that end by themselves
    # ------------------------------------------------------------

    def _remember_spam_mute(self, channel, member, previous) -> float:
        """Write the mute down so it can be lifted later. Returns when it ends."""
        until = time.time() + spam_mute_minutes() * 60
        for record in spam_mutes():
            if record["channel_id"] == channel.id and record["user_id"] == member.id:
                record["until"] = until  # muted again before the first one ended
                record["tries"] = 0
                save_data(data)
                return until
        spam_mutes().append({
            "guild_id": channel.guild.id,
            "channel_id": channel.id,
            "user_id": member.id,
            "until": until,
            # What their own "send messages" setting in this channel was
            # before: None (nothing set, the usual case) or True.
            "previous": previous if previous is not False else None,
            "tries": 0,
        })
        save_data(data)
        return until

    async def _lift_spam_mute(self, record: dict) -> bool:
        """Give the right to send messages back. True when the record is
        finished with (lifted, or nothing left to lift); False to try again
        on the next round."""
        guild = self.bot.get_guild(record["guild_id"])
        channel = guild.get_channel(record["channel_id"]) if guild else None
        if channel is None:
            botlog.decision("automod", f"spam mute of user {record['user_id']} dropped: its channel is gone")
            return True
        target, overwrite = _overwrite_for_id(channel, record["user_id"])
        if overwrite is None or overwrite.send_messages is not False:
            botlog.decision(
                "automod",
                f"spam mute of user {record['user_id']} in #{channel.name} was already undone by staff",
            )
            return True

        overwrite = discord.PermissionOverwrite(**dict(overwrite))  # a copy: nothing changes until Discord says yes
        overwrite.send_messages = record.get("previous")
        member = guild.get_member(record["user_id"])
        reason = "Auto-mod: spam mute ended"
        try:
            if member is None:
                # They left the server: remove the leftover setting outright.
                await self.bot.http.delete_channel_permissions(channel.id, record["user_id"], reason=reason)
            elif overwrite.is_empty():
                await channel.set_permissions(member, overwrite=None, reason=reason)
            else:
                await channel.set_permissions(member, overwrite=overwrite, reason=reason)
        except discord.NotFound:
            return True
        except discord.HTTPException as error:
            record["tries"] = int(record.get("tries") or 0) + 1
            botlog.problem(
                f"Could not lift the spam mute of user {record['user_id']} in #{channel.name} "
                f"(try {record['tries']} of {LIFT_TRIES})",
                error,
            )
            if record["tries"] < LIFT_TRIES:
                return False
            embed = discord.Embed(
                title="Spam Mute Could Not Be Lifted", color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc),
            )
            embed.add_field(name="Member", value=f"<@{record['user_id']}>", inline=True)
            embed.add_field(name="Channel", value=channel.mention, inline=True)
            embed.add_field(
                name="Detail",
                value="I don't have permission to change this channel. A staff member needs to give them "
                      "back the right to send messages here by hand.",
                inline=False,
            )
            await send_log(data["config"]["moderation_log_channel_id"], guild, embed)
            return True

        botlog.decision("automod", f"spam mute ended: user {record['user_id']} can send in #{channel.name} again")
        embed = discord.Embed(
            title="Spam Mute Ended", color=discord.Color.green(), timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="Member", value=f"<@{record['user_id']}>", inline=True)
        embed.add_field(name="Channel", value=channel.mention, inline=True)
        embed.add_field(name="Detail", value="They can send messages in this channel again.", inline=False)
        await send_log(data["config"]["moderation_log_channel_id"], guild, embed)
        return True

    async def lift_due_spam_mutes(self) -> int:
        """Lift every spam mute whose time is up. Returns how many records
        were finished with."""
        now = time.time()
        finished = 0
        handled = False
        for record in [r for r in spam_mutes() if r.get("until", 0) <= now]:
            try:
                done = await self._lift_spam_mute(record)
            except Exception as error:  # noqa: BLE001 - one bad record must not stop the rest
                botlog.problem(f"Lifting a spam mute failed for record {record!r}", error)
                record["tries"] = int(record.get("tries") or 0) + 1
                done = record["tries"] >= LIFT_TRIES
            if done:
                if record in spam_mutes():
                    spam_mutes().remove(record)
                finished += 1
            handled = True
        # 7 Oct 2026: saved once at the end, not once for every record.
        if handled:
            save_data(data)
        return finished

    @tasks.loop(seconds=30)
    async def lift_spam_mutes(self):
        # 10 Nov 2026 sweep: an error that escapes a tasks.loop stops it for
        # good without a word. Logged, and the next pass runs as normal.
        try:
            await self.lift_due_spam_mutes()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Lifting spam mutes failed this time; trying again in 30 seconds", error)

    @lift_spam_mutes.before_loop
    async def _before_lift(self):
        await self.bot.wait_until_ready()
        # 10 Nov 2026 sweep: an unexpected error here used to stop the mute
        # lifter from ever starting, so 30 minute spam mutes would never end.
        try:
            await self._find_old_spam_mutes()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Looking for old spam mutes failed; it will try again on the next start", error)

    async def _find_old_spam_mutes(self) -> None:
        """One time only: find the spam mutes handed out before mutes ended
        by themselves, and put them on the list so they are lifted too. The
        server's audit log (kept by Discord for 45 days) says which channel
        settings the bot made for spam. Anything older can be cleared with
        /cs automod unmute."""
        if data["automod"].get("old_spam_mutes_found"):
            return
        found = 0
        for guild in self.bot.guilds:
            try:
                for action in (discord.AuditLogAction.overwrite_create, discord.AuditLogAction.overwrite_update):
                    async for entry in guild.audit_logs(limit=1000, action=action, user=guild.me):
                        if not (entry.reason or "").startswith(SPAM_MUTE_REASON):
                            continue
                        channel = guild.get_channel(getattr(entry.target, "id", 0))
                        user_id = getattr(entry.extra, "id", None)
                        if channel is None or user_id is None:
                            continue
                        if any(r["channel_id"] == channel.id and r["user_id"] == user_id for r in spam_mutes()):
                            continue
                        _, overwrite = _overwrite_for_id(channel, user_id)
                        if overwrite is None or overwrite.send_messages is not False:
                            continue  # already undone
                        spam_mutes().append({
                            "guild_id": guild.id,
                            "channel_id": channel.id,
                            "user_id": user_id,
                            "until": entry.created_at.timestamp() + spam_mute_minutes() * 60,
                            "previous": None,
                            "tries": 0,
                        })
                        found += 1
            except discord.HTTPException as error:
                botlog.problem(
                    f"Could not read the audit log of {guild.name} to find old spam mutes "
                    "(the bot needs the View Audit Log permission); it will try again on the next start",
                    error,
                )
                return
        data["automod"]["old_spam_mutes_found"] = True
        save_data(data)
        botlog.decision("automod", f"found {found} old spam mute(s) that never ended; they will be lifted now")

    def _forget_quiet_members(self, now: float) -> None:
        if now < self._next_tidy:
            return
        self._next_tidy = now + 60
        # 60 seconds is the longest spam window /cs automod spam allows.
        for key in [k for k, stamps in self._recent_messages.items() if not stamps or now - stamps[-1] > 60]:
            del self._recent_messages[key]

    def _exempt(self, member: discord.Member) -> bool:
        if member.guild_permissions.administrator:
            return True
        exempt_ids = data["automod"].get("exempt_role_ids", [])
        return any(role.id in exempt_ids for role in member.roles)

    # Deletes the message, tells the member why, and mutes them after too many.
    async def _take_action(self, message: discord.Message, title: str, detail: str, delete: bool = True):
        if delete:
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as error:
                botlog.swallowed("automod: deleting the offending message", error)

        botlog.decision(
            "automod",
            f"{title}: {botlog.who(message.author)} in #{getattr(message.channel, 'name', '?')}. {detail} "
            f"Message: {message.content[:300]!r}",
        )

        embed = discord.Embed(title=title, color=discord.Color.red(), timestamp=datetime.now(timezone.utc))
        embed.add_field(name="Member", value=message.author.mention, inline=True)
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        embed.add_field(name="Detail", value=detail, inline=False)
        await send_log(data["config"]["moderation_log_channel_id"], message.guild, embed)

    async def _filter_words_and_invites(self, message: discord.Message, edited: bool = False) -> bool:
        """Delete the message if it holds a banned word or (when invites are
        blocked) a Discord invite. True when it was acted on."""
        content_lower = (message.content or "").lower()
        note = " (added by editing the message)" if edited else ""

        # Banned words
        banned_words = data["automod"].get("banned_words", [])
        for word in banned_words:
            if word.lower() in content_lower:
                await self._take_action(
                    message, "Banned Word Filtered", f"Message contained a blocked word/phrase.{note}"
                )
                return True

        # Invite links
        if data["automod"].get("block_invites") and INVITE_RE.search(message.content or ""):
            await self._take_action(message, "Invite Link Blocked", f"Message contained a Discord invite link.{note}")
            return True
        return False

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        """7 Oct 2026: the word and invite filters only looked at new
        messages, so posting something harmless and then editing a banned word
        or an invite link into it got past them. Edited messages get the same
        two checks. (Discord only tells the bot about edits to messages it
        still remembers, which covers recent ones.)"""
        if after.author.bot or after.guild is None:
            return
        if not data["automod"].get("enabled"):
            return
        if (before.content or "") == (after.content or ""):
            return  # an embed loading, a pin: the words did not change
        if not isinstance(after.author, discord.Member) or self._exempt(after.author):
            return
        await self._filter_words_and_invites(after, edited=True)

    # Checks each message against the rules: words, invites, spam and mentions.
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None:
            return
        if not data["automod"].get("enabled"):
            return
        # 12 Oct 2026: the trap channel for hacked accounts has its own rules
        # (cogs/honeypot.py). A spam mute there would only get in the way.
        trap = data.get("honeypot", {})
        if trap.get("enabled") and trap.get("channel_id") and trap.get("channel_id") in (
                getattr(message.channel, "id", None), getattr(message.channel, "parent_id", None)):
            return
        if not isinstance(message.author, discord.Member) or self._exempt(message.author):
            return

        # Banned words and invite links (shared with edited messages, below)
        if await self._filter_words_and_invites(message):
            return

        # Mention spam
        mention_limit = data["automod"].get("mention_spam_limit", 5)
        if mention_limit and len(message.mentions) + len(message.role_mentions) >= mention_limit:
            await self._take_action(
                message, "Mention Spam Blocked",
                f"Message mentioned {len(message.mentions) + len(message.role_mentions)} users/roles."
            )
            return

        # Rapid message spam
        if data["automod"].get("spam_enabled"):
            threshold = data["automod"].get("spam_message_threshold", 5)
            interval = data["automod"].get("spam_interval_seconds", 5)
            key = (message.guild.id, message.author.id)
            now = time.monotonic()
            bucket = self._recent_messages[key]
            bucket.append(now)
            # Drop the times that fell out of the window, in place. They are
            # in time order, so they only ever come off the front.
            while bucket and now - bucket[0] > interval:
                bucket.popleft()
            recent = list(bucket)
            self._forget_quiet_members(now)

            if len(recent) >= threshold:
                # 7 Oct 2026: the count is emptied BEFORE the mute is asked
                # for. Muting takes Discord a moment, and every message that
                # arrived in that moment still saw a full count, so one burst
                # of spam was muted, logged and answered several times over.
                bucket.clear()
                # A thread has no permissions of its own: the mute goes on
                # the channel the thread belongs to.
                channel = getattr(message.channel, "parent", None) or message.channel
                minutes = spam_mute_minutes()
                muted = False
                try:
                    previous = channel.overwrites_for(message.author).send_messages
                    await channel.set_permissions(
                        message.author, send_messages=False,
                        reason=f"{SPAM_MUTE_REASON} ({minutes} minute mute)"
                    )
                    muted = True
                except (discord.HTTPException, AttributeError) as error:
                    botlog.problem(
                        f"Could not mute {botlog.who(message.author)} for spam in "
                        f"#{getattr(channel, 'name', '?')}",
                        error,
                    )
                if muted:
                    until = self._remember_spam_mute(channel, message.author, previous)
                    await self._take_action(
                        message, "Spam Detected — Muted in Channel",
                        f"Sent {len(recent)} messages within {interval}s. They can't send messages in this "
                        f"channel for {minutes} minutes. It ends by itself <t:{int(until)}:R>."
                    )
                    try:
                        await message.channel.send(
                            f"{message.author.mention} you're sending messages too fast, so you can't send any "
                            f"in this channel for {minutes} minutes.",
                            delete_after=30,
                        )
                    except discord.HTTPException as error:
                        botlog.swallowed("automod: telling the member about their spam mute", error)
                else:
                    await self._take_action(
                        message, "Spam Detected — Could Not Mute",
                        f"Sent {len(recent)} messages within {interval}s. I don't have permission to mute them "
                        f"in this channel, so a staff member should take a look."
                    )
                self._recent_messages[key].clear()
                return

    # ------------------------------------------------------------
    # Config commands
    # ------------------------------------------------------------

    @automod_group.command(name="toggle", description="Turn auto-mod on or off")
    @staff_check()
    async def toggle(self, interaction: discord.Interaction, enabled: bool):
        data["automod"]["enabled"] = enabled
        save_data(data)
        await interaction.response.send_message(f"Auto-moderation is now **{'ON' if enabled else 'OFF'}**.")

    @automod_group.command(name="addword", description="Add a banned word")
    @staff_check()
    async def addword(self, interaction: discord.Interaction, word: str):
        words = data["automod"].setdefault("banned_words", [])
        if word.lower() in [w.lower() for w in words]:
            await interaction.response.send_message("That word is already banned.", ephemeral=True)
            return
        words.append(word)
        save_data(data)
        await interaction.response.send_message(f"Added `{word}` to the banned word list.", ephemeral=True)

    @automod_group.command(name="removeword", description="Remove a banned word")
    @staff_check()
    async def removeword(self, interaction: discord.Interaction, word: str):
        words = data["automod"].setdefault("banned_words", [])
        matched = [w for w in words if w.lower() == word.lower()]
        if not matched:
            await interaction.response.send_message("That word isn't in the list.", ephemeral=True)
            return
        for m in matched:
            words.remove(m)
        save_data(data)
        await interaction.response.send_message(f"Removed `{word}` from the banned word list.", ephemeral=True)

    @automod_group.command(name="listwords", description="List banned words")
    @staff_check()
    async def listwords(self, interaction: discord.Interaction):
        words = data["automod"].get("banned_words", [])
        if not words:
            await interaction.response.send_message("No banned words configured.", ephemeral=True)
            return
        await interaction.response.send_message(
            "**Banned words:**\n" + ", ".join(f"`{w}`" for w in words), ephemeral=True
        )

    @automod_group.command(name="invites", description="Block invite links on or off")
    @staff_check()
    async def invites(self, interaction: discord.Interaction, block: bool):
        data["automod"]["block_invites"] = block
        save_data(data)
        await interaction.response.send_message(f"Invite link blocking is now **{'ON' if block else 'OFF'}**.")

    @automod_group.command(name="spam", description="Spam detection on or off")
    @staff_check()
    async def spam(
        self,
        interaction: discord.Interaction,
        enabled: bool,
        message_threshold: app_commands.Range[int, 2, 20] = None,
        interval_seconds: app_commands.Range[int, 2, 60] = None,
        mute_minutes: app_commands.Range[int, 1, 1440] = None,
    ):
        data["automod"]["spam_enabled"] = enabled
        if mute_minutes is not None:
            data["automod"]["spam_mute_minutes"] = mute_minutes
        if message_threshold is not None:
            data["automod"]["spam_message_threshold"] = message_threshold
        if interval_seconds is not None:
            data["automod"]["spam_interval_seconds"] = interval_seconds
        save_data(data)
        await interaction.response.send_message(
            f"Spam detection is now **{'ON' if enabled else 'OFF'}** "
            f"({data['automod']['spam_message_threshold']} msgs / {data['automod']['spam_interval_seconds']}s). "
            f"A spam mute lasts {spam_mute_minutes()} minutes and ends by itself."
        )

    @automod_group.command(name="unmute", description="End a spam mute now")
    @staff_check()
    @app_commands.describe(
        everything="Clear other send blocks too")
    async def unmute(self, interaction: discord.Interaction, member: discord.Member, everything: bool = False):
        await interaction.response.defer(ephemeral=True)
        # 7 Oct 2026: this used to clear EVERY "cannot send messages" setting
        # the member had, in every channel, including ones a staff member had
        # put there on purpose. It now clears only the spam mutes the bot has
        # on record, and says which other channels it left alone. everything:
        # True clears those too (for spam mutes from before 1 Oct 2026 that
        # are too old to be on record).
        cleared, failed, left_alone = await end_spam_mutes(
            interaction.guild, member, interaction.user, everything=everything)
        botlog.decision(
            "automod",
            f"{botlog.who(interaction.user)} ended the spam mute of {botlog.who(member)} in {len(cleared)} channel(s)",
        )
        other = ""
        if left_alone:
            other = (f"\nThey also can't send in: {', '.join(left_alone[:15])}. That is not a spam mute on record, "
                     "so a staff member may have set it on purpose and I left it alone. "
                     "Run this again with `everything: True` to clear it too.")
        if not cleared and not failed:
            await interaction.followup.send(
                (f"{member.mention} has no spam mute on record." + other) if left_alone
                else f"{member.mention} isn't muted in any channel.", ephemeral=True)
            return
        text = f"{member.mention} can send messages again in: {', '.join(cleared) or 'nowhere'}."
        if failed:
            text += f"\nI couldn't change: {', '.join(failed)} (I'm missing permission there)."
        text += other
        await interaction.followup.send(text[:1900], ephemeral=True)

    @automod_group.command(name="mutes", description="Spam mutes running now")
    @staff_check()
    async def mutes(self, interaction: discord.Interaction):
        rows = [r for r in spam_mutes() if r.get("guild_id") == interaction.guild.id]
        if not rows:
            await interaction.response.send_message("Nobody is spam muted right now.", ephemeral=True)
            return
        lines = [f"<@{r['user_id']}> in <#{r['channel_id']}>, ends <t:{int(r['until'])}:R>" for r in rows[:30]]
        await interaction.response.send_message(
            "**Spam mutes running now:**\n" + "\n".join(lines), ephemeral=True
        )

    @automod_group.command(name="mentionlimit", description="Max mentions per message")
    @staff_check()
    async def mentionlimit(self, interaction: discord.Interaction, limit: app_commands.Range[int, 0, 30]):
        data["automod"]["mention_spam_limit"] = limit
        save_data(data)
        if limit == 0:
            await interaction.response.send_message("Mention spam filtering disabled.")
        else:
            await interaction.response.send_message(f"Mention spam limit set to {limit}.")

    @automod_group.command(name="exempt", description="Exempt a role from auto-mod")
    @staff_check()
    async def exempt(self, interaction: discord.Interaction, role: discord.Role):
        exempt_ids = data["automod"].setdefault("exempt_role_ids", [])
        if role.id in exempt_ids:
            exempt_ids.remove(role.id)
            save_data(data)
            await interaction.response.send_message(f"{role.mention} is no longer exempt from auto-mod.")
        else:
            exempt_ids.append(role.id)
            save_data(data)
            await interaction.response.send_message(f"{role.mention} is now exempt from auto-mod.")


async def setup_cog(bot: commands.Bot):
    cog = AutoMod(bot)
    await bot.add_cog(cog)
    # automod_group is parented externally (parent=cs), so discord.py's cog
    # auto-binding never runs for its commands - bind them manually or every
    # invocation fails with a misleading CommandSignatureMismatch.
    # 12 Oct 2026: only AutoMod's own commands. The trap channel commands
    # (cogs/honeypot.py) sit in the same group and are bound to their own cog.
    for command in automod_group.walk_commands():
        if getattr(command.callback, "__qualname__", "").startswith("AutoMod."):
            command.binding = cog
