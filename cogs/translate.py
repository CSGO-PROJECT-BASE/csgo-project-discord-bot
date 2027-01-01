"""
Auto translate (5 Dec 2026).

When a member writes in a language other than English, the bot replies to
their message with the English, so everyone can follow the chat:

    hello, how are you my friend
    -# Translated from Spanish

How it decides (translate_text.py has the details):
  1. A quick guess on the bot itself. English chat stops here and is never
     sent anywhere.
  2. Only then is the message sent to DeepL (key in .env: DEEPL_API_KEY).
     DeepL says which language it was. If that was English, nothing is posted.

Without DEEPL_API_KEY in .env the bot runs as normal and translates nothing.

Safety:
  - The reply can never ping anyone (not @everyone, not a role, not a member).
  - A translation that holds one of the auto-mod banned words, or an invite
    link while invites are blocked, is not posted.
  - When the original message is deleted, the translation is deleted too.
  - Each member gets at most MEMBER_LIMIT translations a minute and the whole
    server ALL_LIMIT a minute, so nobody can burn the month's characters.
  - The bot stops by itself at monthly_limit() characters in a month
    (480,000 unless TRANSLATE_MONTHLY_CHARS in .env says otherwise), just
    under the 500,000 the free DeepL plan allows.

One command, inside the automod group because /cs is full (25 of 25):
    /cs automod translate [on] [skip]
It is bound to this cog by callback name, the same way honeypot.py does it.

Tests: tests/test_translate.py.
"""
import os
import time
from collections import OrderedDict, defaultdict, deque
from datetime import datetime, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

import botlog
import translate_text as T
from cogs.automod import INVITE_RE, automod_group
from shared import staff_check
from storage import data, save_data

# Translations per minute: for one member, and for the whole server.
MEMBER_LIMIT = 6
ALL_LIMIT = 40
WINDOW_SECONDS = 60
# The same text is not sent to DeepL twice within this time.
CACHE_SECONDS = 600
CACHE_SIZE = 200
# How many of its own translations the bot remembers, to delete one when the
# message it translated is deleted.
REMEMBERED_REPLIES = 1000
DEFAULT_MONTHLY_CHARS = 950_000
# After DeepL is busy or unreachable, or refuses the key, wait this long.
BUSY_PAUSE_SECONDS = 60
BAD_KEY_PAUSE_SECONDS = 600
REPLY_LIMIT = 1900


def tconf() -> dict:
    c = data.setdefault("translate", {})
    c.setdefault("enabled", True)
    c.setdefault("skip_channel_ids", [])
    c.setdefault("month", "")
    c.setdefault("chars_this_month", 0)
    c.setdefault("quota_out_month", "")
    c.setdefault("posted_total", 0)
    return c


def this_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def monthly_limit() -> int:
    try:
        return max(0, int(os.getenv("TRANSLATE_MONTHLY_CHARS") or DEFAULT_MONTHLY_CHARS))
    except ValueError:
        return DEFAULT_MONTHLY_CHARS


def chars_this_month() -> int:
    c = tconf()
    if c.get("month") != this_month():
        return 0
    try:
        return int(c.get("chars_this_month") or 0)
    except (TypeError, ValueError):
        return 0


def _add_chars(count: int) -> None:
    c = tconf()
    if c.get("month") != this_month():
        c["month"] = this_month()
        c["chars_this_month"] = 0
    c["chars_this_month"] = int(c.get("chars_this_month") or 0) + count
    save_data(data)


def _channel_ids(channel) -> tuple:
    """The channel, the channel a thread sits in, and its category."""
    return tuple(i for i in (
        getattr(channel, "id", None), getattr(channel, "parent_id", None), getattr(channel, "category_id", None),
    ) if i)


# The part that translates messages that are not in English.
class Translate(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session = None
        self._by_member = defaultdict(deque)
        self._all = deque()
        self._pause_until = 0.0
        self._cache = OrderedDict()     # tidied text -> (time, language, english)
        self._replies = OrderedDict()   # original message id -> (channel, reply id)
        self._said = set()              # problems already written to the log

    def cog_unload(self):
        if self._session is not None and not self._session.closed:
            self.bot.loop.create_task(self._session.close())

    def _http(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def _say_once(self, key: str, text: str, error=None) -> None:
        if key in self._said:
            return
        self._said.add(key)
        botlog.problem(text, error)

    # ------------------------------------------------------------
    # The checks before anything is sent to DeepL
    # ------------------------------------------------------------

    def _allowed_rate(self, member_id: int) -> bool:
        now = time.monotonic()
        mine = self._by_member[member_id]
        for bucket in (mine, self._all):
            while bucket and now - bucket[0] > WINDOW_SECONDS:
                bucket.popleft()
        if len(mine) >= MEMBER_LIMIT or len(self._all) >= ALL_LIMIT:
            return False
        mine.append(now)
        self._all.append(now)
        if len(self._by_member) > 500:
            for old_id in [i for i, b in self._by_member.items() if not b or now - b[-1] > WINDOW_SECONDS]:
                del self._by_member[old_id]
        return True

    @staticmethod
    def _can_reply(message) -> bool:
        guild, channel = message.guild, message.channel
        me = getattr(guild, "me", None)
        try:
            permissions = channel.permissions_for(me)
        except Exception:
            return True  # cannot tell: try, and let Discord say no
        if isinstance(channel, discord.Thread):
            return bool(getattr(permissions, "send_messages_in_threads", True))
        return bool(getattr(permissions, "send_messages", True))

    @staticmethod
    def _blocked_by_automod(text: str) -> bool:
        """The auto-mod word and invite filters, applied to text the bot is
        about to post itself."""
        auto = data.get("automod", {})
        if not auto.get("enabled"):
            return False
        lowered = (text or "").lower()
        if any(word and word.lower() in lowered for word in auto.get("banned_words", [])):
            return True
        return bool(auto.get("block_invites") and INVITE_RE.search(text or ""))

    async def _english(self, text: str):
        """(language code, English) for this text, or None when it could not
        be translated right now."""
        now = time.monotonic()
        cached = self._cache.get(text)
        if cached and now - cached[0] <= CACHE_SECONDS:
            return cached[1], cached[2]
        c = tconf()
        if c.get("quota_out_month") == this_month():
            return None
        if now < self._pause_until:
            return None
        if chars_this_month() + len(text) > monthly_limit():
            self._say_once(
                "limit " + this_month(),
                f"Auto translate has stopped for this month: it reached its own limit of {monthly_limit():,} "
                "characters (TRANSLATE_MONTHLY_CHARS in .env changes it). It starts again on the 1st.")
            return None
        try:
            language, english = await T.translate(self._http(), text)
        except T.QuotaOut:
            c["quota_out_month"] = this_month()
            save_data(data)
            self._say_once("quota " + this_month(),
                           "Auto translate has stopped for this month: DeepL says this month's characters are "
                           "used up. It starts again by itself when DeepL's month rolls over.")
            return None
        except T.BadKey as error:
            self._pause_until = now + BAD_KEY_PAUSE_SECONDS
            self._say_once("key", "Auto translate cannot work: DeepL refused the key in DEEPL_API_KEY "
                                  "(check the line in .env on the bot host)", error)
            return None
        except T.Busy as error:
            self._pause_until = now + BUSY_PAUSE_SECONDS
            botlog.swallowed("translate: asking DeepL (pausing for a minute)", error)
            return None
        except T.TranslateError as error:
            botlog.swallowed("translate: asking DeepL", error)
            return None
        # DeepL counts every character it was sent, whatever came back.
        _add_chars(len(text))
        self._cache[text] = (now, language, english)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return language, english

    # ------------------------------------------------------------
    # Every new message
    # ------------------------------------------------------------

    # Checks each message and answers with a translation when it needs one.
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None or getattr(message, "webhook_id", None):
            return
        c = tconf()
        if not c.get("enabled") or not T.api_key():
            return
        content = message.content or ""
        if not content or content.startswith("!"):
            return
        ids = _channel_ids(message.channel)
        if any(i in c.get("skip_channel_ids", []) for i in ids):
            return
        # The trap channel for hacked accounts: whoever types there is on
        # their way out, and their message is about to be deleted.
        trap = data.get("honeypot", {})
        if trap.get("enabled") and trap.get("channel_id") in ids:
            return
        if not T.looks_foreign(content):
            return
        # Auto-mod is about to delete this one.
        if self._blocked_by_automod(content):
            return
        text = T.tidy(getattr(message, "clean_content", None) or content)
        if not text or not self._can_reply(message):
            return
        if not self._allowed_rate(message.author.id):
            botlog.decision("translate", f"skipped a message from {botlog.who(message.author)}: "
                                         "too many translations in the last minute")
            return

        answer = await self._english(text)
        if answer is None:
            return
        language, english = answer
        english = (english or "").strip()
        if not language or language.startswith("EN"):
            return  # DeepL says it was English after all
        if not english or T.same_meaning(text, english):
            return  # a name, a laugh, something that is the same in English
        if self._blocked_by_automod(english):
            botlog.decision("translate", f"did not post a translation for {botlog.who(message.author)}: "
                                         "the English holds a banned word or an invite")
            return
        if len(english) > REPLY_LIMIT:
            english = english[:REPLY_LIMIT - 3] + "..."
        try:
            reply = await message.reply(
                f"{english}\n-# Translated from {T.language_name(language)}",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as error:
            # Most often the message was deleted (by auto-mod or its author)
            # while DeepL was answering.
            botlog.swallowed("translate: posting the translation", error)
            return
        c["posted_total"] = int(c.get("posted_total") or 0) + 1
        save_data(data)
        self._replies[message.id] = (message.channel, getattr(reply, "id", None))
        while len(self._replies) > REMEMBERED_REPLIES:
            self._replies.popitem(last=False)
        botlog.decision("translate", f"translated a message from {botlog.who(message.author)} "
                                     f"in #{getattr(message.channel, 'name', '?')} from {T.language_name(language)}")

    # ------------------------------------------------------------
    # The original was deleted: take the translation down too
    # ------------------------------------------------------------

    async def _take_down(self, message_ids) -> None:
        for message_id in message_ids:
            entry = self._replies.pop(message_id, None)
            if not entry or not entry[1]:
                continue
            channel, reply_id = entry
            try:
                await channel.get_partial_message(reply_id).delete()
            except discord.HTTPException as error:
                botlog.swallowed("translate: deleting the translation of a deleted message", error)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self._take_down([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self._take_down(list(payload.message_ids))

    # ------------------------------------------------------------
    # /cs automod translate
    # ------------------------------------------------------------

    # The option names and descriptions are kept very short on purpose: the
    # whole of /cs has to fit in Discord's 8,000 characters.
    @automod_group.command(name="translate", description="Translate chat to English")
    @staff_check()
    @app_commands.describe(
        on="False = off",
        skip="Skip or unskip a channel",
    )
    async def translate(
        self,
        interaction: discord.Interaction,
        on: bool = None,
        skip: discord.TextChannel = None,
    ):
        c = tconf()
        changed = []
        if on is not None:
            c["enabled"] = bool(on)
            changed.append(f"Auto translate is now **{'on' if on else 'off'}**.")
        if skip is not None:
            skipped = c.setdefault("skip_channel_ids", [])
            if skip.id in skipped:
                skipped.remove(skip.id)
                changed.append(f"{skip.mention} is translated again.")
            else:
                skipped.append(skip.id)
                changed.append(f"{skip.mention} is no longer translated.")
        if changed:
            save_data(data)
            botlog.decision("translate", f"{botlog.who(interaction.user)} changed auto translate: " + " ".join(changed))

        await interaction.response.defer(ephemeral=True)
        lines = changed + ([""] if changed else [])
        lines.append(f"**Auto translate:** {'on' if c.get('enabled') else 'off'}")
        if not T.api_key():
            lines.append("**Not working yet:** there is no `DEEPL_API_KEY` line in `.env` on the bot host, "
                         "so nothing is translated. See the README, section 4.22.")
        else:
            counted = await T.usage(self._http())
            if counted is None:
                lines.append("**DeepL:** could not be asked just now (the key may be wrong, or DeepL is busy).")
            else:
                lines.append(f"**DeepL this month:** {counted[0]:,} of {counted[1]:,} characters used")
            if c.get("quota_out_month") == this_month():
                lines.append("**Stopped until next month:** DeepL says this month's characters are used up.")
            elif chars_this_month() >= monthly_limit():
                lines.append(f"**Stopped until next month:** the bot reached its own limit of {monthly_limit():,} characters.")
        lines.append(f"**Sent by this bot this month:** {chars_this_month():,} characters "
                     f"(it stops itself at {monthly_limit():,})")
        lines.append(f"**Translations posted so far:** {int(c.get('posted_total') or 0):,}")
        skipped = [f"<#{i}>" for i in c.get("skip_channel_ids", [])]
        lines.append("**Channels left alone:** " + (", ".join(skipped) if skipped else "none"))
        await interaction.followup.send("\n".join(lines)[:1900], ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Translate(bot)
    await bot.add_cog(cog)
    # The command sits in automod_group, which is parented to /cs, so
    # discord.py never binds it to this cog by itself (see honeypot.py).
    for command in automod_group.walk_commands():
        if getattr(command.callback, "__qualname__", "").startswith("Translate."):
            command.binding = cog
    if T.api_key():
        botlog.event("Auto translate: ready (DeepL key found).")
    else:
        botlog.event("Auto translate: no DEEPL_API_KEY in .env, so nothing is translated.")
