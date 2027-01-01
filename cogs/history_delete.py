"""
Delete everything one person has written in the server (added 12 October 2026).

Used by /cs mod deletehistory (cogs/moderation.py). This file holds the part
that does the work, so it can be tested without Discord:

  - places_to_check()  every channel that can hold messages: text channels,
                       the text chat inside voice and stage channels, and every
                       thread (open, archived and private) including forum posts.
  - DeleteJob          one run for one person. It reads each place's history,
                       keeps that person's messages, and deletes them.

How the deleting works, and why it can be slow:

  - Discord lets a bot delete up to 100 messages in one go, but only messages
    younger than 14 days. Those are deleted 100 at a time.
  - Anything older has to be deleted one message at a time, and Discord only
    allows roughly one of those a second. A person with thousands of old
    messages can take an hour or more. discord.py waits by itself when Discord
    says "slow down", so the job just keeps going.
  - Discord has no "find this person's messages" for bots, so every channel's
    history is read from the newest message back to the oldest (or back to the
    day limit). On a big server that reading is most of the time.
  - Archived threads are reopened only if Discord refuses a deletion because
    of it, and closed again afterwards.

A job lives in memory only: if the bot restarts while one is running, it stops
and staff simply run the command again (it carries on fine, the messages
already deleted are gone).
"""
import asyncio
from datetime import datetime, timezone, timedelta

import discord

import botlog
import shared

# Discord refuses bulk deletion of messages 14 days old or older. Ten minutes
# of margin so a message does not cross the line while the job is running.
BULK_AGE_LIMIT = timedelta(days=14) - timedelta(minutes=10)
BULK_SIZE = 100
# How often the progress message is refreshed.
PROGRESS_SECONDS = 10
# How many people can be cleaned up at the same time. Each job uses Discord's
# rate limits heavily, so more at once would only slow every one of them down.
MAX_RUNNING = 2
# Discord's error code for "this thread is archived".
THREAD_ARCHIVED = 50083

# (guild id, user id) -> DeleteJob, for jobs running now.
running: dict = {}


def _name(place) -> str:
    """'#general' or '#general > thread name', for the progress message."""
    parent = getattr(place, "parent", None)
    if isinstance(place, discord.Thread) and parent is not None:
        return f"#{parent.name} > {place.name}"
    return f"#{getattr(place, 'name', place)}"


def can_clean(place, me) -> bool:
    perms = place.permissions_for(me)
    return bool(perms.view_channel and perms.read_message_history and perms.manage_messages)


async def places_to_check(guild, only_channel=None) -> list:
    """Every place in the server that can hold messages, each one once.

    only_channel limits it to one channel (plus that channel's threads), or to
    one thread if a thread was picked."""
    if only_channel is not None:
        if isinstance(only_channel, discord.Thread):
            return [only_channel]
        base = [only_channel]
    else:
        base = (
            list(guild.text_channels)
            + list(guild.voice_channels)
            + list(guild.stage_channels)
            + list(getattr(guild, "forums", []))
        )

    places, seen = [], set()

    def add(place):
        if place.id not in seen:
            seen.add(place.id)
            places.append(place)

    for channel in base:
        # A forum has no messages of its own, only posts (threads).
        if not isinstance(channel, discord.ForumChannel):
            add(channel)
        if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            continue
        for thread in channel.threads:
            add(thread)
        # Archived threads are not in the bot's memory, so ask Discord. Private
        # archived threads need Manage Threads; without it they are skipped.
        kinds = [False, True] if isinstance(channel, discord.TextChannel) else [None]
        for private in kinds:
            try:
                if private is None:
                    found = channel.archived_threads(limit=None)
                else:
                    found = channel.archived_threads(limit=None, private=private)
                async for thread in found:
                    add(thread)
            except discord.Forbidden as error:
                botlog.swallowed(f"history delete: archived threads in {_name(channel)}", error)
            except discord.HTTPException as error:
                botlog.swallowed(f"history delete: archived threads in {_name(channel)}", error)
    return places


class DeleteJob:
    """One run of /cs mod deletehistory for one person."""

    # What has to be known for one clean-up: who, how far back and why.
    def __init__(self, guild, target_id: int, target_label: str, moderator, days: int = 0,
                 only_channel=None, reason: str = "No reason provided"):
        self.guild = guild
        self.target_id = target_id
        self.target_label = target_label
        self.moderator = moderator
        self.days = days
        self.only_channel = only_channel
        self.reason = reason
        self.started = datetime.now(timezone.utc)
        self.cutoff = self.started - timedelta(days=days) if days else None

        self.places_total = 0
        self.places_done = 0
        self.current = None
        self.found = 0
        self.deleted = 0
        self.failed = 0
        self.skipped: list = []

        self.stop_requested = False
        self.finished = False
        self.crashed = False
        self.progress_message = None
        self.task = None

    @property
    def key(self):
        return (self.guild.id, self.target_id)

    # ------------------------------------------------------------
    # The work
    # ------------------------------------------------------------

    # Goes through every channel and deletes that member's messages.
    async def run(self):
        botlog.decision(
            "moderation",
            f"history delete started for {self.target_label} by {botlog.who(self.moderator)}; "
            f"days={self.days or 'all'}; channel={_name(self.only_channel) if self.only_channel else 'every channel'}; "
            f"reason: {self.reason}",
        )
        updater = asyncio.create_task(self._keep_progress_fresh())
        try:
            places = await places_to_check(self.guild, self.only_channel)
            self.places_total = len(places)
            me = self.guild.me
            for place in places:
                if self.stop_requested:
                    break
                self.current = _name(place)
                if not can_clean(place, me):
                    self.skipped.append(self.current)
                else:
                    try:
                        await self._clean(place)
                    except discord.Forbidden as error:
                        self.skipped.append(self.current)
                        botlog.swallowed(f"history delete: reading {self.current}", error)
                    except discord.HTTPException as error:
                        self.skipped.append(self.current)
                        botlog.swallowed(f"history delete: reading {self.current}", error)
                self.places_done += 1
        except Exception as error:  # noqa: BLE001 - must always finish and tell staff
            self.crashed = True
            botlog.problem(f"history delete for {self.target_label} stopped by an error", error)
        finally:
            self.finished = True
            self.current = None
            updater.cancel()
            running.pop(self.key, None)
            botlog.decision(
                "moderation",
                f"history delete {'stopped' if self.stop_requested else 'finished'} for {self.target_label}: "
                f"found {self.found}, deleted {self.deleted}, could not delete {self.failed}, "
                f"skipped {len(self.skipped)} channel(s)",
            )
            await self.show_progress()

    # Cleans one channel or thread.
    async def _clean(self, place):
        bulk_edge = datetime.now(timezone.utc) - BULK_AGE_LIMIT
        recent = []
        state = {"reopened": False}
        try:
            history = place.history(limit=None, after=self.cutoff, oldest_first=False)
            async for message in history:
                if self.stop_requested:
                    break
                if message.author.id != self.target_id:
                    continue
                self.found += 1
                if message.created_at > bulk_edge:
                    recent.append(message)
                    if len(recent) >= BULK_SIZE:
                        await self._delete_many(place, recent, state)
                        recent = []
                else:
                    await self._delete_one(place, message, state)
            if recent:
                await self._delete_many(place, recent, state)
        finally:
            if state["reopened"]:
                try:
                    await place.edit(archived=True)
                except discord.HTTPException as error:
                    botlog.swallowed(f"history delete: archiving {_name(place)} again", error)

    async def _reopen(self, place, state) -> bool:
        """Reopen an archived thread so its messages can be deleted."""
        if state["reopened"] or not isinstance(place, discord.Thread):
            return False
        try:
            await place.edit(archived=False)
            state["reopened"] = True
            return True
        except discord.HTTPException as error:
            botlog.swallowed(f"history delete: reopening {_name(place)}", error)
            return False

    async def _delete_one(self, place, message, state, retry=True):
        shared.mark_quiet_deletes([message.id])
        try:
            await message.delete()
            self.deleted += 1
        except discord.NotFound:
            self.deleted += 1  # already gone
        except discord.HTTPException as error:
            if retry and getattr(error, "code", None) == THREAD_ARCHIVED and await self._reopen(place, state):
                await self._delete_one(place, message, state, retry=False)
                return
            self.failed += 1
            botlog.swallowed(f"history delete: deleting a message in {_name(place)}", error)

    async def _delete_many(self, place, messages, state, retry=True):
        shared.mark_quiet_deletes([m.id for m in messages])
        try:
            await place.delete_messages(messages, reason=f"{self.moderator}: {self.reason}")
            self.deleted += len(messages)
        except discord.HTTPException as error:
            if retry and getattr(error, "code", None) == THREAD_ARCHIVED and await self._reopen(place, state):
                await self._delete_many(place, messages, state, retry=False)
                return
            # A bulk delete is all or nothing; try them one by one instead so
            # one awkward message does not save the other 99.
            botlog.swallowed(f"history delete: bulk delete in {_name(place)}, trying one by one", error)
            for message in messages:
                await self._delete_one(place, message, state)

    # ------------------------------------------------------------
    # Progress message
    # ------------------------------------------------------------

    # The card that shows how far it is.
    def embed(self) -> discord.Embed:
        if not self.finished:
            title, colour = "Deleting a member's messages", discord.Color.orange()
        elif self.crashed:
            title, colour = "Message delete stopped by an error", discord.Color.dark_red()
        elif self.stop_requested:
            title, colour = "Message delete stopped by staff", discord.Color.light_grey()
        else:
            title, colour = "Message delete finished", discord.Color.green()

        embed = discord.Embed(title=title, color=colour, timestamp=datetime.now(timezone.utc))
        embed.add_field(name="Member", value=self.target_label, inline=True)
        embed.add_field(name="Started by", value=getattr(self.moderator, "mention", str(self.moderator)), inline=True)
        embed.add_field(
            name="How far back",
            value=f"Last {self.days} day(s)" if self.days else "All of their history",
            inline=True,
        )
        embed.add_field(
            name="Where",
            value=_name(self.only_channel) if self.only_channel else "Every channel and thread",
            inline=True,
        )
        checked = f"{self.places_done} of {self.places_total}" if self.places_total else "Finding channels..."
        embed.add_field(name="Channels checked", value=checked, inline=True)
        embed.add_field(name="Messages deleted", value=f"{self.deleted} of {self.found} found", inline=True)
        if self.failed:
            embed.add_field(name="Could not delete", value=str(self.failed), inline=True)
        if self.current and not self.finished:
            embed.add_field(name="Looking in", value=self.current, inline=False)
        if self.skipped:
            shown = ", ".join(self.skipped[:15])
            if len(self.skipped) > 15:
                shown += f" and {len(self.skipped) - 15} more"
            embed.add_field(
                name=f"Skipped {len(self.skipped)} channel(s) the bot cannot read or clean",
                value=shown[:1024],
                inline=False,
            )
        embed.add_field(name="Reason", value=self.reason[:1024], inline=False)
        minutes = int((datetime.now(timezone.utc) - self.started).total_seconds() // 60)
        embed.set_footer(text=f"Running for {minutes} minute(s)" if not self.finished else f"Took {minutes} minute(s)")
        return embed

    async def show_progress(self):
        if self.progress_message is None:
            return
        try:
            view = None if self.finished else StopView(self)
            await self.progress_message.edit(embed=self.embed(), view=view)
        except discord.HTTPException as error:
            botlog.swallowed("history delete: updating the progress message", error)

    async def _keep_progress_fresh(self):
        try:
            while not self.finished:
                await asyncio.sleep(PROGRESS_SECONDS)
                if not self.finished:
                    await self.show_progress()
        except asyncio.CancelledError:
            pass


def _is_staff(interaction) -> bool:
    from storage import is_moderator
    if interaction.user.guild_permissions.administrator:
        return True
    return bool(is_moderator(interaction.guild, interaction.user))


class StopView(discord.ui.View):
    """The Stop button under the progress message. Any staff member can press it."""

    def __init__(self, job: DeleteJob):
        super().__init__(timeout=None)
        self.job = job

    async def interaction_check(self, interaction) -> bool:
        if _is_staff(interaction):
            return True
        await interaction.response.send_message("Only staff can stop this.", ephemeral=True)
        return False

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger)
    async def stop_button(self, interaction, button):
        self.job.stop_requested = True
        botlog.decision("moderation", f"history delete for {self.job.target_label} stopped by {botlog.who(interaction.user)}")
        await interaction.response.send_message(
            "Stopping. Messages already deleted stay deleted.", ephemeral=True
        )


class ConfirmView(discord.ui.View):
    """'Are you sure?' shown only to the moderator who ran the command."""

    def __init__(self, job: DeleteJob, log_channel):
        super().__init__(timeout=120)
        self.job = job
        self.log_channel = log_channel

    async def interaction_check(self, interaction) -> bool:
        return interaction.user.id == self.job.moderator.id

    # Staff press yes: starts it.
    @discord.ui.button(label="Yes, delete their messages", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        job = self.job
        if job.key in running:
            await interaction.response.edit_message(
                content="A delete for this member is already running.", view=None
            )
            return
        if len(running) >= MAX_RUNNING:
            await interaction.response.edit_message(
                content=f"{MAX_RUNNING} deletes are already running. Try again when one has finished.", view=None
            )
            return

        target = self.log_channel or interaction.channel
        try:
            job.progress_message = await target.send(embed=job.embed(), view=StopView(job))
        except discord.HTTPException as error:
            botlog.swallowed("history delete: posting the progress message", error)
            job.progress_message = None

        running[job.key] = job
        job.task = asyncio.create_task(job.run())

        where = getattr(job.progress_message, "jump_url", None)
        await interaction.response.edit_message(
            content=(
                f"Started. Progress is shown here: {where}" if where
                else "Started. The bot could not post a progress message, so check the bot log when it is done."
            ),
            view=None,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing was deleted.", view=None)
