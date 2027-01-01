"""
Messages and tickets for players with no Discord (added 22 December 2026).

Players who got in through the website's join check may never have Discord
(it is blocked in Russia). They open a ticket on example.com/
messages.html and read staff's answers there. This cog carries the words to
and from staff, like cogs/ban_appeals.py does for appeals.

HOW IT WORKS
  1. Every minute it asks the website's internal database API (POST /bot/rpc,
     listPlayerMessages) for new tickets and new player messages.
  2. A new ticket becomes a "web-0042" channel in the ticket category that only
     staff can see (the player has no Discord to add). The player's words are
     posted in it. Later messages from the player are posted there too.
  3. Staff answer with the **Reply** button (a form), never by typing in the
     channel: only what goes through Reply reaches the player, shown as "Staff".
     The usual Close Ticket button closes it here and on the website.
  4. Unread counts: the number of staff messages each player has not seen goes
     to the host (POST /v1/bot/messages/unread), for the count on the
     launcher's Messages button. Never the words. A host that does not know the
     route yet is left alone quietly.

LIMITS (review 23 Dec 2026)
  At most MAX_OPEN website tickets open at once (the website refuses more too).
  The staff role is pinged at most once every PING_EVERY_SECONDS.
  A ticket whose channel was deleted by hand, or that was closed in Discord but
  the website was not told, is closed on the website: its messages never block
  anybody else's. A close that could not reach the website is tried again
  every minute ("closing" in data.json).

NEVER TWICE
  A ticket's channel is noted in data.json ("player_messages" -> "opened")
  before the website is told, and a copied message's id before it is marked,
  so a website that can't be reached at that moment is only told again later.
  Each copy carries a nonce made from the message id (Discord's enforce_nonce):
  when Discord took a message but its answer was lost, the next try gets the
  same message back instead of posting it a second time. Discord only remembers
  a nonce for a few minutes, so (23 Dec 2026 review) the bot also notes in
  data.json that it is sending a message ("sending") before it sends it. If a
  later try finds that note, it first looks in the channel for the copy: when it
  is there, it is not posted again. The ids of the copies already made are kept
  ("posted"), so an older message with the same words is never taken for it.
  The buttons and the form are read in on_interaction, so they work after a
  restart.

WHAT IT NEEDS
  DB_API_URL and SUPPORTER_API_TOKEN (as ban appeals), and
  sql/migrations/player_messages.sql run once on the database.
"""
from __future__ import annotations

import io
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import botlog
import host_api
from cogs import tickets
from cogs.ban_appeals import ApiError, appeal_guild, call_api
from storage import data, save_data, save_now, is_moderator, send_log

CHECK_EVERY_SECONDS = 60
PREFIX = "csmsg:"
FORM_PREFIX = "csmsg:form:"
PROBLEM_REPEAT_SECONDS = 6 * 3600
KEEP_RELAYED = 500
LOOK_BACK_SECONDS = 15 * 60   # how far before a send started the ticket is looked through
MAX_OPEN = 40                    # the website's MAX_OPEN_TICKETS is the same
PING_EVERY_SECONDS = 10 * 60
COPY_TRIES = 3                   # a player message Discord keeps refusing is given up after this many tries
SWEEP_EACH_CHECK = 10            # ticket channels asked about per check (deleted while the bot was off)
CONTENT_LIMIT = 2000             # Discord's limits
EMBED_DESCRIPTION_LIMIT = 4096
WROTE = "💬 **The player wrote:**\n"


def store() -> dict:
    section = data.setdefault("player_messages", {})
    section.setdefault("opened", {})        # thread id -> ticket channel id
    section.setdefault("relayed", [])       # player message ids already copied in
    section.setdefault("unread_since", 0)   # the last time unread counts were sent
    section.setdefault("closing", [])       # thread ids closed here, the website not told yet
    section.setdefault("last_ping", 0)      # when the staff role was last pinged
    section.setdefault("seen_working", False)  # Messages has answered properly once: only then are faults told
    section.setdefault("copy_tries", {})    # post id -> failed tries (round 3: never tried for ever)
    section.setdefault("closed_done", [])   # thread ids the website has heard are closed (never sent twice)
    section.setdefault("sending", {})       # post id -> when a send was started and not yet known to be done
    section.setdefault("posted", [])        # Discord message ids of copies made, newest last
    return section


def _clip(text, size: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= size else text[: size - 1] + "…"


def player_words(text, size: int) -> str:
    """A player's words as plain text in a quote: no hidden links, no bold
    "staff replied" lines, no headings, no pings. Round 3 (23 Dec 2026): the
    answer is never longer than `size`, counted AFTER the escapes and the
    quote marks (many short lines used to grow past Discord's limit)."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(str(text or "").strip()))
    text = text.replace("](", "]\u200b(")      # no masked link, in any form
    lines = []
    for line in text.split("\n"):
        if line.lstrip().startswith(("#", "-#")):
            line = "\\" + line.lstrip()
        lines.append("> " + line if line else ">")
    out = "\n".join(lines)
    if len(out) > size:
        out = out[: size - 1].rstrip("\\") + "…"
    return out


def _refused(error) -> bool:
    """Discord said no to this message itself (it will say no again), not "down" or "slow down"."""
    status = getattr(error, "status", None)
    return isinstance(error, discord.HTTPException) and isinstance(status, int) and 400 <= status < 500 \
        and status != 429


def words_file(text, name: str) -> discord.File:
    """The player's words exactly as written, as a text file, for when Discord refuses the message."""
    return discord.File(io.BytesIO(str(text or "").encode("utf-8")), filename=name)


def ticket_view(thread_id: int) -> discord.ui.View:
    """Reply and the usual Close Ticket (with its own callback, as on appeals)."""
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Reply", style=discord.ButtonStyle.primary,
                                    custom_id=f"{PREFIX}reply:{thread_id}"))
    close = discord.ui.Button(label="Close Ticket", style=discord.ButtonStyle.secondary, emoji="🔒",
                              custom_id="close_ticket_button")

    async def close_pressed(interaction: discord.Interaction):
        await tickets.ask_to_close(interaction)

    close.callback = close_pressed
    view.add_item(close)
    return view


def parse(custom_id: str, prefix: str):
    """'csmsg:reply:12' -> 12 for prefix 'csmsg:reply:'; anything else -> None."""
    if not custom_id or not custom_id.startswith(prefix):
        return None
    rest = custom_id[len(prefix):]
    return int(rest) if rest.isdigit() else None


class ReplyModal(discord.ui.Modal):
    def __init__(self, thread_id: int):
        super().__init__(title="Reply to the player", custom_id=f"{FORM_PREFIX}{thread_id}")
        self.add_item(discord.ui.TextInput(
            label="Your reply (shown on the website as Staff)", style=discord.TextStyle.paragraph,
            required=True, min_length=2, max_length=2000, custom_id="reply"))

    async def on_submit(self, interaction: discord.Interaction):
        return  # handled in PlayerMessages.on_interaction


def close_later(thread_id: int) -> None:
    """Remember to close this thread on the website; tried every minute until it works."""
    closing = store()["closing"]
    if int(thread_id) not in closing and int(thread_id) not in store()["closed_done"]:
        closing.append(int(thread_id))
        save_data(data)


_sending_closes = False


async def send_closes() -> list:
    """Tell the website about every close it has not heard of yet. Returns the ones that went.
    One at a time: a second call while one runs does nothing (round 3)."""
    global _sending_closes
    if _sending_closes:
        return []
    _sending_closes = True
    try:
        closing = store()["closing"]
        done = []
        for thread_id in list(closing):
            try:
                await call_api("closePlayerThread", int(thread_id))
            except ApiError as error:
                botlog.event(f"Player messages: could not mark thread {thread_id} closed on the website yet: {error}")
                break
            if thread_id in closing:
                closing.remove(thread_id)
            done.append(thread_id)
            finished = store()["closed_done"]
            finished.append(int(thread_id))
            del finished[:-KEEP_RELAYED]
        if done:
            save_data(data)
        return done
    finally:
        _sending_closes = False


def thread_closed(ticket: dict) -> None:
    """Called by cogs/ticket_close.py when a web ticket is closed in Discord, and by
    cogs/tickets.py when its channel is deleted by hand (round 3)."""
    thread_id = ticket.get("thread_id")
    if not thread_id:
        return
    close_later(int(thread_id))
    import asyncio
    try:
        asyncio.get_running_loop().create_task(send_closes())
    except RuntimeError:
        pass


# The part that lets staff talk to website players who have no Discord.
class PlayerMessages(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.last_problem = ""
        self.last_problem_said = 0.0
        self.waiting = ""   # set while the website has no Messages yet
        self.said = {}      # what was last written in the log, per kind: a line only when it changes

    async def cog_load(self):
        from cogs import feedback
        if feedback.api_ready():
            self.poll.start()
        else:
            botlog.event("Player messages: DB_API_URL and SUPPORTER_API_TOKEN are not in .env, so they are off.")

    async def cog_unload(self):
        self.poll.cancel()

    def _log_once(self, kind: str, text: str) -> None:
        """One log line when something changes, never one a minute."""
        if self.said.get(kind) != text:
            self.said[kind] = text
            if text:
                botlog.event(f"Player messages: {text}")

    async def _problem(self, guild, problem: str) -> None:
        self._log_once("api", problem)
        now = time.time()
        if problem == self.last_problem and now - self.last_problem_said < PROBLEM_REPEAT_SECONDS:
            return
        self.last_problem, self.last_problem_said = problem, now
        from cogs import feedback
        channel = feedback.find_staff_channel(guild) if guild is not None else None
        if channel is not None:
            try:
                await channel.send(f"⚠️ Website messages from players can't come through: {problem}.",
                                   allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as error:
                botlog.swallowed("player messages: telling staff about a problem", error)

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def poll(self):
        try:
            await self.check_once()
        except Exception as error:  # noqa: BLE001 - an error escaping a loop stops it for good
            botlog.problem("Player messages: one check failed; trying again next time", error)

    @poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    async def check_once(self) -> dict:
        """Open new tickets, copy new messages, send unread counts.
        Returns what was done (for tests)."""
        done = {"opened": [], "copied": [], "unread": 0}
        guild = appeal_guild(self.bot)
        if guild is None:
            return done
        try:
            found = await call_api("listPlayerMessages", 10)
        except ApiError as error:
            text = str(error)
            if not store()["seen_working"]:
                # Review 23 Dec 2026: until Messages has worked once, nobody needs to hear
                # anything about it, not staff and not the log.
                return done
            if "older than the bot" in text or "needs sql/migrations" in text:
                # Not switched on yet (today's website has no Messages): wait quietly, one log line per change.
                if self.waiting != text:
                    botlog.event(f"Player messages: waiting, {text}")
                    self.waiting = text
                return done
            await self._problem(guild, text)
            return done
        if not isinstance(found, dict) or not isinstance(found.get("tickets"), list):
            # A 200 that is not Messages' answer (a web page, nothing): it has not worked yet.
            if store()["seen_working"]:
                self._log_once("api", "the database API gave an answer that is not Messages'")
            return done
        self.waiting = ""
        if not store()["seen_working"]:
            store()["seen_working"] = True
            save_data(data)
            botlog.event("Player messages: the website's Messages answered for the first time")
        if self.last_problem:
            botlog.event("Player messages: the database API answers again")
            self.last_problem = ""
            self.said.pop("api", None)
        await self.sweep_deleted(guild)
        await send_closes()
        await self._tell_if_full(guild, found)
        for ticket in found.get("tickets") or []:
            if isinstance(ticket, dict) and str(ticket.get("id", "")).isdigit():
                if await self.open_one(guild, ticket):
                    done["opened"].append(int(ticket["id"]))
        done["copied"] = await self.copy_posts(guild, found.get("posts") or [])
        done["unread"] = await self.send_unread()
        return done

    async def sweep_deleted(self, guild) -> list:
        """Round 3: a website ticket whose channel was deleted while the bot was off
        (so tickets.py never heard) is closed on the website too."""
        closed = []
        asked = 0
        for channel_id, ticket in list(data.get("open_tickets", {}).items()):
            if not isinstance(ticket, dict) or ticket.get("kind") != "web" or guild.get_channel(int(channel_id)):
                continue
            if asked >= SWEEP_EACH_CHECK:
                break
            asked += 1
            if not await self._gone(None, str(channel_id)):
                continue
            data["open_tickets"].pop(channel_id, None)
            save_data(data)
            if ticket.get("thread_id"):
                close_later(int(ticket["thread_id"]))
                closed.append(int(ticket["thread_id"]))
            botlog.decision("player messages", f"web ticket #{ticket.get('number', 0):04d}'s channel is gone, "
                                               "so it is closed on the website too")
        return closed

    async def _tell_if_full(self, guild, found: dict) -> None:
        """Round 3: staff hear when players are being turned away (at most every 6 hours)."""
        try:
            open_now, top = int(found.get("openTickets")), int(found.get("maxOpen"))
            newcomers = int(found.get("newcomerPlaces", top))
        except (TypeError, ValueError):
            return
        if open_now >= top:
            text = (f"{open_now} website tickets are open, the most there can be, so no player can open a new one. "
                    "Close the ones that are finished.")
        elif open_now >= newcomers:
            text = (f"{open_now} website tickets are open, so players without a game account can't open new ones "
                    f"(the last {top - newcomers} places are kept for players who have one). "
                    "Close the ones that are finished.")
        else:
            self._log_once("full_site", "")
            return
        self._log_once("full_site", text)
        now = time.time()
        if now - float(store().get("full_told_at") or 0) < PROBLEM_REPEAT_SECONDS:
            return
        store()["full_told_at"] = now
        save_data(data)
        from cogs import feedback
        channel = feedback.find_staff_channel(guild) if guild is not None else None
        if channel is not None:
            try:
                await channel.send(f"⚠️ {text}", allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as error:
                botlog.swallowed("player messages: telling staff the tickets are full", error)

    @staticmethod
    def open_web_tickets() -> int:
        return sum(1 for t in data.get("open_tickets", {}).values() if isinstance(t, dict) and t.get("kind") == "web")

    # Opens a channel for one website ticket.
    async def open_one(self, guild, ticket: dict) -> bool:
        thread_id = int(ticket["id"])
        opened = store()["opened"]
        channel_id = opened.get(str(thread_id))
        if channel_id is None:
            if self.open_web_tickets() >= MAX_OPEN:
                self._log_once("full", f"{MAX_OPEN} website tickets are open, so new ones wait")
                return False
            self._log_once("full", "")
            channel = await self._make_channel(guild, ticket)
            if channel is None:
                return False
            channel_id = channel.id
            opened[str(thread_id)] = channel_id
            save_data(data)
        try:
            await call_api("markPlayerTicketOpen", thread_id, str(channel_id))
        except ApiError as error:
            botlog.event(f"Player messages: ticket for thread {thread_id} is open but the website was not told: {error}")
            return False
        return True

    # Makes that channel, with the player's words and a Reply button.
    async def _make_channel(self, guild, ticket: dict):
        steam_id = str(ticket.get("steamId") or "")
        staff_role_id = data["config"].get("staff_role_id")
        staff_role = guild.get_role(staff_role_id) if staff_role_id else None
        allow = dict(view_channel=True, send_messages=True, read_message_history=True,
                     attach_files=True, embed_links=True)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(manage_channels=True, **allow),
        }
        if staff_role is not None:
            overwrites[staff_role] = discord.PermissionOverwrite(**allow)
        data["ticket_count"] = data.get("ticket_count", 0) + 1
        number = data["ticket_count"]
        name = f"web-{number:04d}"
        category = await tickets._category_with_room(guild)
        channel = None
        for place in ([category, None] if category is not None else [None]):
            try:
                channel = await guild.create_text_channel(
                    name=name, category=place, overwrites=overwrites,
                    reason=f"Website ticket from a player with no Discord (Steam {steam_id})")
                break
            except discord.Forbidden as error:
                botlog.problem(f"Player messages: not allowed to make {name}", error)
                break
            except discord.HTTPException as error:
                botlog.problem(f"Player messages: Discord refused to make {name}", error)
        if channel is None:
            data["ticket_count"] -= 1
            save_data(data)
            return None
        data["open_tickets"][str(channel.id)] = {
            "number": number,
            "user_id": guild.me.id,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "kind": "web",
            "staff_ticket": True,
            "topic_name": _clip(ticket.get("topic") or "Website ticket", 80),
            "summary": _clip(ticket.get("text"), 1024),
            "thread_id": int(ticket["id"]),
            "steam_id": steam_id,
        }
        save_data(data)
        first_words = player_words(ticket.get("text"), 3800)
        first_cut = first_words != player_words(ticket.get("text"), 10 ** 9)
        embed = discord.Embed(title=f"Website ticket #{number:04d}: {_clip(ticket.get('topic'), 80)}",
                              description=first_words, color=discord.Color.blue(),
                              timestamp=datetime.now(timezone.utc))
        name_line = await self._launcher_name(steam_id)
        embed.add_field(name="Player", value=f"{name_line}Steam `{steam_id}`\nhttps://steamcommunity.com/profiles/{steam_id}",
                        inline=False)
        embed.add_field(name="How to answer", inline=False, value=(
            "This player has **no Discord**. Press **Reply**: only that reaches them, on the website and as a count "
            "in their launcher. Anything typed in this channel stays here."))
        section = store()
        ping = staff_role is not None and time.time() - float(section.get("last_ping") or 0) >= PING_EVERY_SECONDS
        if ping:
            section["last_ping"] = time.time()
            save_data(data)
        mentions = discord.AllowedMentions(roles=[staff_role] if ping else False, users=False, everyone=False)
        try:
            await channel.send(content=staff_role.mention if ping else None, embed=embed,
                               view=ticket_view(int(ticket["id"])), allowed_mentions=mentions,
                               **({"file": words_file(ticket.get("text"), f"ticket-{number:04d}.txt")}
                                  if first_cut else {}))
        except discord.HTTPException as error:
            # Round 3: never a channel with no words and no Reply button. The words go as a file.
            botlog.problem(f"Player messages: {name}'s first message was refused, so the words go as a file", error)
            try:
                await channel.send(
                    content=((staff_role.mention + " ") if ping else "")
                    + f"Website ticket #{number:04d} from Steam `{steam_id}`. Discord refused to show the words here, "
                      "so they are in the file. Press **Reply** to answer; only that reaches the player.",
                    file=words_file(ticket.get("text"), f"ticket-{number:04d}.txt"),
                    view=ticket_view(int(ticket["id"])), allowed_mentions=mentions)
            except discord.HTTPException as error2:
                botlog.problem(f"Player messages: {name} has no first message at all", error2)
        log = discord.Embed(title="Website Ticket Opened", color=discord.Color.blue(), timestamp=datetime.now(timezone.utc))
        log.add_field(name="Ticket", value=f"#{number:04d}", inline=True)
        log.add_field(name="Channel", value=channel.mention, inline=True)
        log.add_field(name="Steam", value=steam_id or "-", inline=True)
        await send_log(data["config"].get("ticket_log_channel_id"), guild, log)
        botlog.decision("player messages", f"opened {name} for website thread {ticket['id']} (Steam {steam_id})")
        return channel

    # Copies new messages between the channel and the website.
    async def copy_posts(self, guild, posts: list) -> list:
        relayed = store()["relayed"]
        copied = []
        for post in posts:
            if not isinstance(post, dict) or not str(post.get("id", "")).isdigit():
                continue
            post_id = int(post["id"])
            if post_id in relayed:
                copied.append(post_id)      # sent before; the website just wasn't told
                continue
            channel_id = str(post.get("channelId") or "")
            thread_id = int(post["threadId"]) if str(post.get("threadId", "")).isdigit() else None
            channel = guild.get_channel(int(channel_id)) if channel_id.isdigit() else None
            if channel is None or channel_id not in data.get("open_tickets", {}):
                # The channel was deleted by hand, or the ticket was closed here and the website
                # never heard: close it there, so its messages stop coming and block nobody.
                if thread_id is not None and await self._gone(channel, channel_id):
                    close_later(thread_id)
                continue
            if not await self._copy_one(channel, post_id, post.get("text")):
                continue
            relayed.append(post_id)
            del relayed[:-KEEP_RELAYED]
            save_data(data)
            copied.append(post_id)
        if store()["closing"]:
            await send_closes()
        if copied:
            try:
                await call_api("markPlayerMessagesRelayed", copied)
            except ApiError as error:
                botlog.event(f"Player messages: copied {len(copied)} message(s) but the website was not told: {error}")
        return copied

    async def _copy_one(self, channel, post_id: int, text) -> bool:
        """Post one player message. True when it is done with (posted or given up).

        Round 4 (23 Dec 2026): a message cut to fit carries the whole text as a file
        too. Only Discord REFUSING it (a 4xx answer that is not "slow down") counts
        towards COPY_TRIES; then the words go as a file, and after COPY_TRIES refusals
        it is given up and staff are told in the channel. Discord being down or slow
        (5xx, 429, no answer) never counts: it is tried again next minute, for as long
        as it takes, and the other messages are still tried each time."""
        tries = store()["copy_tries"]
        sending = store()["sending"]
        key = str(post_id)
        shown = player_words(text, CONTENT_LIMIT - len(WROTE))
        cut = shown != player_words(text, 10 ** 9)
        if key in sending:
            # A send was started before and never known to be done: look first.
            found = await self._already_posted(channel, post_id, WROTE + shown, sending[key])
            if found is None:
                return False            # could not look just now: try again later, never post blind
            if found:
                botlog.event(f"Player messages: message {post_id} was already in its ticket, not posted again")
                self._done_sending(key, None)
                return True
        sending[key] = int(time.time())
        try:
            await save_now(data)        # on disk BEFORE Discord is asked (review 23 Dec: waited for)
        except Exception as error:  # noqa: BLE001 - not posted, tried again next minute
            botlog.swallowed("player messages: could not save the sending note, so the message waits", error)
            return False
        try:
            sent = await channel.send(WROTE + shown, allowed_mentions=discord.AllowedMentions.none(),
                                      nonce=f"pm{post_id}",
                                      **({"file": words_file(text, f"message-{post_id}.txt")} if cut else {}))
            self._done_sending(key, sent)
            return True
        except Exception as error:  # noqa: BLE001 - one message never stops the rest
            if not _refused(error):
                botlog.swallowed("player messages: Discord did not take a player's message; trying again", error)
                return False
            botlog.swallowed("player messages: Discord refused a player's message; trying it as a file", error)
        try:
            sent = await channel.send("💬 **The player wrote** a message Discord would not show here, so it is in the file.",
                                      file=words_file(text, f"message-{post_id}.txt"), nonce=f"pf{post_id}",
                                      allowed_mentions=discord.AllowedMentions.none())
            self._done_sending(key, sent)
            return True
        except Exception as error:  # noqa: BLE001
            if not _refused(error):
                return False
            tries[str(post_id)] = int(tries.get(str(post_id)) or 0) + 1
            save_data(data)
            if tries[str(post_id)] < COPY_TRIES:
                return False
            tries.pop(str(post_id), None)
            sending.pop(key, None)      # Discord refused it every time: it is not in the channel
            botlog.problem(f"Player messages: gave up copying player message {post_id} after {COPY_TRIES} refusals", error)
            try:
                await channel.send("⚠️ The player sent a message here that Discord refused to show, even as a file. "
                                   "Press **Reply** and ask them to send it again in other words.",
                                   allowed_mentions=discord.AllowedMentions.none())
            except Exception as error2:  # noqa: BLE001
                botlog.swallowed("player messages: telling staff a message was lost", error2)
            return True

    def _done_sending(self, key: str, sent) -> None:
        """A copy is in the channel: forget the note, keep its Discord id."""
        section = store()
        section["sending"].pop(key, None)
        section["copy_tries"].pop(key, None)
        message_id = getattr(sent, "id", None)
        if message_id is not None:
            section["posted"].append(int(message_id))
            del section["posted"][:-KEEP_RELAYED]
        save_data(data)

    async def _already_posted(self, channel, post_id: int, content: str, started: int):
        """Is the bot's copy of this message in the channel already? True, False,
        or None when the channel could not be read just now. Only messages from
        the bot, from a little before the send started, that are not a copy it
        already knows of, with the same words or this message's file."""
        me = getattr(getattr(channel, "guild", None), "me", None)
        known = set(store()["posted"])
        # 15 minutes of room, in case the bot host's clock is off (review 23 Dec).
        after = datetime.fromtimestamp(max(0, int(started) - LOOK_BACK_SECONDS), tz=timezone.utc)
        file_name = f"message-{post_id}.txt"
        try:
            async for message in channel.history(limit=100, after=after):
                if me is not None and getattr(message.author, "id", None) != me.id:
                    continue
                if message.id in known:
                    continue
                if message.content == content or any(
                        getattr(a, "filename", "") == file_name for a in (message.attachments or [])):
                    store()["posted"].append(int(message.id))
                    return True
        except discord.Forbidden as error:
            # Not allowed to read it (someone changed the channel): it can never
            # be checked, and a message posted twice is better than one lost.
            botlog.swallowed("player messages: not allowed to read the ticket, so the message is posted again", error)
            return False
        except Exception as error:  # noqa: BLE001 - looked again next minute
            botlog.swallowed("player messages: reading the ticket to see if a message was already posted", error)
            return None
        return False

    async def _launcher_name(self, steam_id: str) -> str:
        """The player's launcher name for the ticket, from a host that knows them (round 3). Never required."""
        if not steam_id or await host_api.has("player_names") is not True:
            return ""
        ok, answer, _problem = await host_api.call("POST", "messages/names", {"steamIds": [steam_id]}, quiet=True)
        names = answer.get("names") if ok and isinstance(answer, dict) else None
        name = names.get(steam_id) if isinstance(names, dict) else None
        if not isinstance(name, str) or not name.strip():
            return ""
        clean = discord.utils.escape_mentions(discord.utils.escape_markdown(_clip(name, 40)))
        return f"Launcher name: **{clean}**\n"

    async def _gone(self, channel, channel_id: str) -> bool:
        """True when the ticket is really over: closed here, or its channel no longer exists."""
        if channel is not None:
            return True       # the channel is there but it is not an open ticket: closed here
        if not channel_id.isdigit():
            return True
        try:
            await self.bot.fetch_channel(int(channel_id))
        except discord.NotFound:
            return True
        except discord.HTTPException as error:
            botlog.swallowed("player messages: asking Discord about a ticket channel", error)
            return False
        return False

    async def send_unread(self) -> int:
        """Unread counts for the launcher's Messages button. Words never go."""
        section = store()
        since = int(section.get("unread_since") or 0)
        started = int(time.time())
        try:
            counts = await call_api("playerUnread", max(since - 120, 0)) or []
        except ApiError as error:
            self._log_once("unread", f"could not read unread counts: {error}")
            return 0
        players = [{"steamId": str(c.get("steamId")), "unread": int(c.get("unread") or 0)}
                   for c in counts if isinstance(c, dict) and str(c.get("steamId", "")).isdigit()]
        if not players:
            section["unread_since"] = started
            return 0
        if await host_api.has("messages_unread") is False:
            return 0        # an older host: nothing to tell it
        ok, _answer, problem = await host_api.call("POST", "messages/unread", {"players": players}, quiet=True)
        if ok:
            section["unread_since"] = started
            save_data(data)
            self._log_once("host", "")
        elif problem != host_api.NOT_ON_HOST_YET:
            self._log_once("host", f"the host did not take the unread counts: {problem}")
        return len(players) if ok else 0

    # ------------------------------------------------------------------
    # Reply
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        custom_id = (interaction.data or {}).get("custom_id", "")
        if interaction.type == discord.InteractionType.component:
            thread_id = parse(custom_id, f"{PREFIX}reply:")
            if thread_id is None:
                return
            if not is_moderator(interaction.guild, interaction.user):
                await interaction.response.send_message("Only staff can reply to players.", ephemeral=True)
                return
            await interaction.response.send_modal(ReplyModal(thread_id))
        elif interaction.type == discord.InteractionType.modal_submit:
            thread_id = parse(custom_id, FORM_PREFIX)
            if thread_id is None:
                return
            await self.reply(interaction, thread_id)

    # Staff press Reply: sends the answer to the website.
    async def reply(self, interaction: discord.Interaction, thread_id: int) -> None:
        if not is_moderator(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can reply to players.", ephemeral=True)
            return
        text = str(tickets.form_answers(interaction.data or {}).get("reply") or "").strip()
        if len(text) < 2:
            await interaction.response.send_message("Please write a reply.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await call_api("staffReplyToPlayer", thread_id,
                           {"text": text, "staffName": str(interaction.user), "close": False})
        except ApiError as error:
            if "could not reach" in str(error):
                # A timeout can come after the website saved it.
                await interaction.followup.send(
                    "The website did not answer in time, so the reply **may or may not** have reached the player. "
                    "If you send it again, they may see it twice.", ephemeral=True)
            else:
                await interaction.followup.send(f"The reply did not reach the website: {error}. Nothing was sent.",
                                                ephemeral=True)
            return
        botlog.decision("player messages", f"{botlog.who(interaction.user)} replied to website thread {thread_id}")
        try:
            await interaction.channel.send(f"✅ **{interaction.user.display_name} replied** (the player sees \"Staff\"):\n"
                                           f"{_clip(text, 1800)}", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("player messages: noting the reply in the channel", error)
        await interaction.followup.send("Sent. The player sees it on the website, and a count in their launcher.",
                                        ephemeral=True)


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(PlayerMessages(bot))
