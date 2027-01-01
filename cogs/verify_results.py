"""
Getting a result to the player: by DM, or, when their DMs are closed, in a
private thread in #verify or behind a Show my result button, and tidying those
up later. NOT a cog: ResultDelivery is part of the Verification cog in
cogs/verification.py. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import tasks

import botlog
from storage import data, save_data
from cogs.verify_common import clip, vconf

if TYPE_CHECKING:
    from cogs.verification import Verification


# 13 Oct 2026: WHERE A RESULT GOES WHEN THE PLAYER'S DMs ARE CLOSED. It used
# to be posted in the verify channel with a ping, for everyone to read for 10
# minutes (on an approval that included the player's invite code). Now it goes
# to a private thread only the player and staff can see, or, if that can't be
# made, behind a "Show my result" button only that player can use. See
# Verification.notify().
RESULT_THREAD_HOURS = 72   # private result threads are deleted after this

RESULT_PING_HOURS = 24     # a "your result is ready" ping is deleted after this

RESULT_KEEP_DAYS = 7       # Start verification shows a missed result for this long

# 16 Dec 2026: the private thread for a player with closed DMs always goes in
# #verify (this channel, or "result_channel_id" in the verification config).
# It used to fall back to the first channel the player could see, and as
# verified players can't see #verify that was the do-not-type-here trap at the
# top, which kicked them when they replied in the thread. If they can't see
# #verify, they're given view access to it until the thread is deleted.
RESULT_CHANNEL_ID = int(os.getenv("VERIFY_RESULT_CHANNEL_ID") or 100000000000000003)  # put your own ID in .env

HOW_WORDS = {
    "dm": "by DM",
    "thread": "in a private thread only they and staff can see (their DMs are closed)",
    "button": "behind a button in the verify channel that only they can use (their DMs are closed)",
    "none": ("nowhere yet, because their DMs are closed and I couldn't make a private thread. "
             "They'll see it when they next press Start verification"),
}


def pending_results() -> dict:
    """Results that couldn't be DM'd, by Discord ID: shown when the player
    presses Show my result or Start verification."""
    return data["verification"].setdefault("pending_results", {})


def result_threads() -> dict:
    """Private result threads, thread ID -> when to delete it."""
    return data["verification"].setdefault("result_threads", {})


def result_access() -> dict:
    """Players given view access to #verify for their result thread,
    thread ID -> {"channel_id", "member_id"}. Taken away when the thread goes."""
    return data["verification"].setdefault("result_access", {})


class ResultView(discord.ui.View):
    """13 Oct 2026: the button under a "your result is ready" ping in the
    verify channel, for a player whose DMs are closed. The ping says nothing
    about the result; the button shows it only to the player it pings."""
    def __init__(self, cog: "Verification"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Show my result", style=discord.ButtonStyle.primary, custom_id="csverify:myresult")
    async def show(self, interaction: discord.Interaction, button: discord.ui.Button):
        pending = pending_results().get(str(interaction.user.id)) or {}
        if pending.get("message_id") != getattr(interaction.message, "id", None):
            await interaction.response.send_message(
                "This one is for someone else. Only the person it mentions can open it.", ephemeral=True)
            return
        await self.cog.show_pending_result(interaction)


class ResultDelivery:
    """The part of the Verification cog that tells players their result."""

    async def notify(self, member: discord.Member, text: str, colour, *,
                     kind: str = "verification result", seen: bool = False) -> str:
        """Tell the player something privately. Returns how it reached them:
        "dm", "thread", "button" or "none".

        13 Oct 2026: when a player's DMs were closed, the message used to be
        posted in the verify channel with a ping, where everyone could read it
        for 10 minutes (on an approval, invite code and all). Now, in order:
          1. a DM, as before;
          2. a private thread only the player and staff can see, always in
             #verify (16 Dec 2026: never any other channel; a player who
             can't see #verify is let in to it until the thread is deleted),
             deleted after RESULT_THREAD_HOURS;
          3. a ping in the verify channel that says nothing about the result,
             with a "Show my result" button only that player can use.
        Whenever the DM fails, pressing Start verification shows the message
        too, for RESULT_KEEP_DAYS, and staff get a line in the verification
        log saying where it went. seen=True means the player has already had it
        on screen (the reply to their own form), so this is only a copy to
        keep and step 3 is skipped."""
        embed = discord.Embed(description=text, colour=colour)
        try:
            await member.send(embed=embed)
            return "dm"
        except discord.Forbidden:
            botlog.decision("verification", f"couldn't DM {botlog.who(member)} their {kind}: their DMs are closed")
        except discord.HTTPException as error:
            botlog.swallowed("verification.notify", error)

        uid = str(member.id)
        older = pending_results().pop(uid, None)
        if older:
            await self._delete_ping(older, member.guild)
        pending_results()[uid] = {"text": text, "colour": getattr(colour, "value", colour), "at": time.time()}
        save_data(data)

        thread = await self._result_thread(member, embed)
        if thread is not None:
            how = "thread"
            where = (f"so it went to a private thread only they and staff can see ({thread.mention}), "
                     f"deleted after {RESULT_THREAD_HOURS // 24} days.")
        elif not seen and await self._result_ping(member, kind):
            how = "button"
            where = ("so they were pinged in the verify channel with a button that shows it only to them. "
                     "The ping says nothing about the result.")
        else:
            how = "none"
            where = ("and I couldn't make a private thread for it. "
                     + ("They saw it on screen when they applied. " if seen else "")
                     + "It shows when they next press Start verification.")
        if how != "thread":
            where += self._thread_permission_hint(member.guild)
        botlog.decision("verification", f"{kind} for {botlog.who(member)} delivered: {how}")
        await self._log_line(
            member.guild,
            f"\U0001F4ED {self._who(member)} has their DMs closed, so their {kind} didn't reach them by DM, " + where,
        )
        return how

    @staticmethod
    def _result_channel(guild):
        """#verify: where result threads and result pings go. Never the
        do-not-type-here trap channel."""
        c = vconf()
        channel = (guild.get_channel(c.get("result_channel_id") or RESULT_CHANNEL_ID)
                   or guild.get_channel(c.get("panel_channel_id") or 0))
        if channel is None:
            return None
        trap = (data.get("honeypot", {}) or {}).get("channel_id")
        if trap and channel.id == trap:
            return None
        return channel

    @staticmethod
    def _can_hold_result_thread(channel, me) -> bool:
        """A text channel the bot can make a private thread in. Announcement
        channels can't hold private threads."""
        if channel is None or me is None or not hasattr(channel, "create_thread"):
            return False
        try:
            if channel.is_news():
                return False
            mine = channel.permissions_for(me)
        except Exception:  # noqa: BLE001
            return False
        return bool(mine.view_channel and mine.create_private_threads and mine.send_messages_in_threads)

    async def _let_in(self, channel, member, thread) -> bool:
        """Let a player who can't see #verify see it (read only) so they can
        open their thread. Returns False when that can't be done."""
        try:
            if channel.permissions_for(member).view_channel:
                return True
        except Exception:  # noqa: BLE001
            return False
        try:
            await channel.set_permissions(
                member,
                view_channel=True, read_message_history=True, send_messages=False, add_reactions=False,
                create_public_threads=False, create_private_threads=False, send_messages_in_threads=True,
                reason="Verification: their DMs are closed, so they can see #verify for their result thread",
            )
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("verification._let_in", error)
            return False
        result_access()[str(thread.id)] = {"channel_id": channel.id, "member_id": member.id}
        save_data(data)
        return True

    async def _take_access_away(self, tid: str) -> None:
        """Undo _let_in once the thread is gone. Never raises."""
        entry = result_access().pop(str(tid), None)
        if not entry:
            return
        save_data(data)
        channel = self.bot.get_channel(entry.get("channel_id") or 0) if self.bot is not None else None
        if channel is None:
            return
        member = getattr(channel, "guild", None) and channel.guild.get_member(entry.get("member_id") or 0)
        try:
            if member is not None:
                await channel.set_permissions(member, overwrite=None,
                                              reason="Verification: their result thread was deleted")
            else:
                await self.bot.http.delete_channel_permissions(
                    channel.id, entry.get("member_id"), reason="Verification: their result thread was deleted")
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("verification._take_access_away", error)

    async def _result_thread(self, member, embed):
        """Put the message in a private thread in #verify that only the player
        (and staff, who have Manage Threads) can see. Returns the thread, or
        None. Never uses any other channel."""
        guild = member.guild
        me = getattr(guild, "me", None)
        channel = self._result_channel(guild)
        if not self._can_hold_result_thread(channel, me):
            return None
        try:
            thread = await channel.create_thread(
                name=clip(f"Verification result for {member.display_name}", 100),
                type=discord.ChannelType.private_thread,
                invitable=False,
                auto_archive_duration=1440,
                reason="Verification: the player's DMs are closed",
            )
        except discord.HTTPException as error:
            botlog.swallowed("verification._result_thread", error)
            return None
        until = time.time() + RESULT_THREAD_HOURS * 3600
        try:
            if not await self._let_in(channel, member, thread):
                raise discord.ClientException("couldn't let them see #verify")
            await thread.add_user(member)
            await thread.send(
                content=(f"{member.mention} Your DMs are closed, so I've put this here instead. "
                         f"Only you and staff can see this thread. It will be deleted <t:{int(until)}:R>."),
                embed=embed,
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
        except (discord.HTTPException, discord.ClientException) as error:
            botlog.swallowed("verification._result_thread", error)
            try:
                await thread.delete()
            except discord.HTTPException:
                pass
            await self._take_access_away(str(thread.id))
            return None
        result_threads()[str(thread.id)] = until
        save_data(data)
        return thread

    async def _result_ping(self, member, kind: str) -> bool:
        """Ping the player in the verify channel with a button only they can
        use. The ping itself says nothing about the result."""
        channel = self._result_channel(member.guild)
        if channel is None:
            return False
        try:
            if not channel.permissions_for(member).view_channel:
                return False
            msg = await channel.send(
                content=(f"{member.mention} I have your **{kind}** for you, but your DMs are closed so I "
                         "can't message you. Press **Show my result** to see it. Only you can open it."),
                view=ResultView(self),
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("verification._result_ping", error)
            return False
        pending = pending_results().get(str(member.id))
        if pending is not None:
            pending.update(channel_id=channel.id, message_id=msg.id)
            save_data(data)
        return True

    def _thread_permission_hint(self, guild) -> str:
        """Tell staff what the bot is missing when it couldn't make a thread
        in the verify channel."""
        panel = self._result_channel(guild)
        me = getattr(guild, "me", None)
        try:
            mine = panel.permissions_for(me)
        except Exception:  # noqa: BLE001
            return ""
        missing = [label for label, ok in (
            ("Create Private Threads", mine.create_private_threads),
            ("Send Messages in Threads", mine.send_messages_in_threads),
            ("Manage Threads", mine.manage_threads),
        ) if not ok]
        if not mine.manage_roles:
            missing.append("Manage Permissions")
        if not missing:
            return ""
        return (f" (To send these to a private thread instead, give the bot {', '.join(missing)} "
                "in the verify channel.)")

    async def show_pending_result(self, interaction: discord.Interaction) -> bool:
        """Show the player a message that couldn't be DM'd to them, only to
        them. Returns False when there's nothing waiting."""
        uid = str(interaction.user.id)
        pending = pending_results().get(uid)
        if not pending:
            return False
        if time.time() - pending.get("at", 0) > RESULT_KEEP_DAYS * 86400:
            pending_results().pop(uid, None)
            save_data(data)
            await self._delete_ping(pending, interaction.guild)
            return False
        embed = discord.Embed(description=pending.get("text", ""), colour=pending.get("colour") or 0)
        await interaction.response.send_message(
            "This couldn't be sent to you by DM, so here it is. Only you can see this.",
            embed=embed, ephemeral=True,
        )
        pending_results().pop(uid, None)
        save_data(data)
        botlog.decision("verification", f"{botlog.who(interaction.user)} opened their waiting result")
        await self._delete_ping(pending, interaction.guild)
        return True

    async def _delete_ping(self, pending: dict, guild=None) -> None:
        """Delete the "your result is ready" ping, if there is one. Never raises."""
        if not pending or not pending.get("message_id"):
            return
        cid = pending.get("channel_id") or 0
        channel = (guild.get_channel(cid) if guild is not None else None) or (
            self.bot.get_channel(cid) if self.bot is not None else None)
        if channel is None:
            return
        try:
            msg = await channel.fetch_message(pending["message_id"])
            await msg.delete()
        except discord.NotFound:
            pass
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("verification._delete_ping", error)

    @tasks.loop(minutes=15)
    async def tidy_results(self):
        # 10 Nov 2026 sweep: an error that escapes a tasks.loop stops it for
        # good without a word. Logged, and the next pass runs as normal.
        try:
            await self.tidy_result_posts()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Verification: tidying old result posts failed this time", error)

    @tidy_results.before_loop
    async def _before_tidy_results(self):
        await self.bot.wait_until_ready()

    async def tidy_result_posts(self, now: float | None = None) -> None:
        """Delete private result threads and result pings once they're old,
        and forget results nobody came back for."""
        now = now or time.time()
        changed = False
        for tid, until in list(result_threads().items()):
            if until > now:
                continue
            thread = self.bot.get_channel(int(tid)) if self.bot is not None else None
            try:
                if thread is None and self.bot is not None:
                    thread = await self.bot.fetch_channel(int(tid))
                if thread is not None:
                    await thread.delete()
            except discord.NotFound:
                pass
            except Exception as error:  # noqa: BLE001
                botlog.swallowed("verification.tidy_result_posts", error)
                try:
                    await thread.edit(archived=True, locked=True)
                except Exception:  # noqa: BLE001
                    pass
            result_threads().pop(tid, None)
            await self._take_access_away(tid)
            changed = True
        for uid, pending in list(pending_results().items()):
            age = now - pending.get("at", 0)
            if pending.get("message_id") and age > RESULT_PING_HOURS * 3600:
                await self._delete_ping(pending)
                pending.pop("message_id", None)
                pending.pop("channel_id", None)
                changed = True
            if age > RESULT_KEEP_DAYS * 86400:
                pending_results().pop(uid, None)
                changed = True
        if changed:
            save_data(data)
