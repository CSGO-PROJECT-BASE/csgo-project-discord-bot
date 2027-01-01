"""
Come-back messages: a short direct message to players who have stopped playing.

Two messages, each sent at most once per absence, and never more than one
message a week to anyone:

  * 3 days after a player's last finished match: a one-tap question, "what
    stopped you?" (crashed, could not find a match, got beaten badly, something
    else). Each answer is posted to the staff channel so the team can see
    patterns, and counted in /cs comeback status.
  * 14 days after it: one message saying what is new (the text staff set with
    /cs comeback news). Not sent while that text is empty.

Every message has a "Stop these messages" button, and any player can also use
/cs comeback optout.

Pressing "Something else" opens a small box asking what stopped them. What
they type is added to their line in the staff channel, so the reason is never
left sitting in the direct message.

A player who writes back in the direct message instead has their words posted
to the same staff channel too. Replies are passed on within 14 days of a
come-back message, a preview, or the player pressing one of the buttons, and
at most five a day from any one player. Only players who have linked their Steam account to
Discord are ever messaged, because only they can be matched to their games.

OFF until staff switch it on with /cs comeback enable. Messages go out once a
day, in the early evening UK time.

Since 20 Dec 2026:
  * `/cs comeback news text:auto` swaps the typed 14-day message for one that
    fills itself in from our newest News post (cogs/comeback_news.py). Off
    until staff type that.
  * Sent slowly: at most 25 a day, 45 to 90 seconds apart, never after 9pm.
    The round stops for the day when Discord refuses or ten can't be delivered.
  * Only to proven Steam links, only to people still in our own server, and
    never to anyone banned. The host says who is banned ("banned" in
    /v1/stats/last_played, timed bans too). An older host does not say, and
    then nobody is messaged.

A third message (added 27 Sep 2026) goes to linked players who made an account
3 to 21 days ago, never finished a match, and have not been seen for 3 days:
"what stopped you from playing your first match?", with its own answers.

Every answer, and every reason typed after "Something else", is also sent to
the host's numbers (POST /v1/stats/exit_reason), so it shows in the Numbers
dashboard next to how many matches the player had, and in the 28 day export.
Answers given before this was added are sent the next time the bot starts.

Needs STATS_TOKEN in .env (the same token the 9am summary uses): the bot asks
the backend when each linked player last finished a match.

Settings live in data.json under "comeback".
"""
from __future__ import annotations

import asyncio
import datetime
import os
import random
import time

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from cogs import comeback_news
from cogs.feedback_channels import is_our_server
from storage import data, is_proven_link, save_data
from shared import cs, staff_check

BACKEND_URL = os.getenv(
    "STATUS_BACKEND_URL",
    os.getenv("ELO_API_BASE", "http://127.0.0.1:3100"),
).rstrip("/")
STATS_TOKEN = os.getenv("STATS_TOKEN", "").strip()

SEND_HOUR_UK = 18            # the daily round starts at 6pm UK time
LAST_HOUR_UK = 21            # nothing is sent from 9pm on
MAX_PER_DAY = 25             # all kinds together
MAX_FAILED_PER_DAY = 10      # this many closed direct messages and the round stops
PAUSE_SECONDS = (45, 90)     # between two messages
CLOSED_DMS = 50007           # Discord's number for "this person takes no messages from you"
SURVEY_AFTER_DAYS = 3
NEWS_AFTER_DAYS = 14
MIN_DAYS_BETWEEN_MESSAGES = 7
DAY = 86400
REPLY_WINDOW_DAYS = 14       # a direct message this soon after a come-back message is passed on
MAX_REPLIES_PER_DAY = 5      # per player, so nobody can flood the staff channel
MAX_ANSWERS_PER_DAY = 5      # button answers passed on per player per day, for the same reason

ANSWERS = {
    "nogame": "Waiting too long for a match",
    "beaten": "Matched against much better players",
    "cheaters": "Cheaters",
    "crashed": "The game or launcher crashed",
    "lag": "Lag or high ping",
    "pc": "The game runs badly on my PC",
    "friends": "My friends stopped playing",
    "time": "Not enough time",
    "other": "Something else",
}
# The answers for players who signed up but never finished a match.
NEVER_PLAYED_ANSWERS = {
    "setup": "I could not get the game working",
    "nogame": "I could not find a match",
    "confusing": "I did not know what to do next",
    "pc": "The game runs badly on my PC",
    "time": "Not enough time",
    "other": "Something else",
}
ALL_ANSWERS = {**NEVER_PLAYED_ANSWERS, **ANSWERS}
NEVER_AFTER_DAYS = 3          # account at least this old and not seen for this long
NEVER_UNTIL_DAYS = 21         # accounts older than this are not asked

try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:
    UK = None


def uk_now() -> datetime.datetime:
    utc = datetime.datetime.now(datetime.timezone.utc)
    if UK is not None:
        return utc.astimezone(UK)
    def last_sunday(month):
        day = datetime.datetime(utc.year, month, 31, 1, tzinfo=datetime.timezone.utc)
        return day - datetime.timedelta(days=(day.weekday() + 1) % 7)
    summer = last_sunday(3) <= utc < last_sunday(10)
    return utc + datetime.timedelta(hours=1 if summer else 0)


SWITCH = "enabled_after_dec_2026_upload"   # see _settings()

comeback_group = app_commands.Group(
    name="comeback", description="Come-back messages", parent=cs
)


def _settings() -> dict:
    section = data.setdefault("comeback", {})
    # 22 Dec 2026: the switch has a new name. The old "enabled" may already be
    # on in the live bot's data.json from before, and this upload must never
    # start messaging players by itself: the new messages stay off until staff
    # run /cs comeback enable after the upload. "enabled" itself is left as it
    # was, so going back to the old bot finds the old setting unchanged.
    section.setdefault(SWITCH, False)
    section.setdefault("news_text", "")
    section.setdefault("news_best", {})        # {"id": News post, "text": its best bits}, typed by staff
    section.setdefault("news_auto", False)     # fill the news message in from our News page
    section.setdefault("today", ["", 0, 0])    # UK date, messages tried, not delivered
    section.setdefault("channel_id", None)     # where answers are posted
    section.setdefault("opted_out", [])        # discord ids, as strings
    section.setdefault("last_sent", {})        # discord id -> unix time of the last message
    section.setdefault("sent_for", {})         # discord id -> {"survey": lastMatchAt, "news": lastMatchAt}
    section.setdefault("answers", {})          # discord id -> {"answer": key, "at": unix time}
    section.setdefault("ran_for", "")          # UK date of the last daily round
    section.setdefault("preview_at", {})       # discord id -> unix time of their last /cs comeback preview
    return section


def plan_messages(links: dict, last_played: dict, settings: dict, now: float, accounts: dict | None = None) -> list:
    """Who gets which message today, as (discord_id, kind, lastMatchAt).

    links: discord id -> steam id. last_played: steam id -> unix time of the
    last finished match. accounts (optional): steam id -> (made at, last seen
    at), for the "never played" question; lastMatchAt is 0 for that one.
    Pure, so it can be tested without Discord."""
    plan = []
    opted_out = set(settings.get("opted_out", []))
    for discord_id, steam_id in links.items():
        if discord_id in opted_out:
            continue
        if now - settings.get("last_sent", {}).get(discord_id, 0) < MIN_DAYS_BETWEEN_MESSAGES * DAY:
            continue
        last_match = last_played.get(steam_id)
        if not last_match:
            # Never finished a match: asked once what stopped them, if the
            # account is 3 to 21 days old and they have not been seen for 3.
            made, seen = (accounts or {}).get(steam_id, (0, 0))
            sent_for = settings.get("sent_for", {}).get(discord_id, {})
            if made and NEVER_AFTER_DAYS * DAY <= now - made <= NEVER_UNTIL_DAYS * DAY \
                    and now - max(seen, made) >= NEVER_AFTER_DAYS * DAY and not sent_for.get("never"):
                plan.append((discord_id, "never", 0))
            continue
        away_days = (now - last_match) / DAY
        sent_for = settings.get("sent_for", {}).get(discord_id, {})
        if SURVEY_AFTER_DAYS <= away_days < NEWS_AFTER_DAYS and sent_for.get("survey") != last_match:
            plan.append((discord_id, "survey", last_match))
        elif NEWS_AFTER_DAYS <= away_days < NEWS_AFTER_DAYS + 7 and sent_for.get("news") != last_match \
                and settings.get("news_text"):
            plan.append((discord_id, "news", last_match))
    return plan


class ComebackView(discord.ui.View):
    """The buttons under a come-back message. Persistent: the custom ids carry
    everything, so a click still works after the bot restarts.

    asked: "survey" (players who have played), "never" (signed up, never
    finished a match) or "news" (the 14-day message: no question)."""

    def __init__(self, cog: "Comeback", with_survey: bool = True, asked: str = "survey"):
        super().__init__(timeout=None)
        self.cog = cog
        if with_survey:
            answers = NEVER_PLAYED_ANSWERS if asked == "never" else ANSWERS
            for key, label in answers.items():
                self.add_item(AnswerButton(key, label, asked))
        self.add_item(StopButton())


class AnswerButton(discord.ui.Button):
    def __init__(self, key: str, label: str, asked: str = "survey"):
        # The first question keeps its old ids, so buttons on messages sent
        # before 27 Sep 2026 still work.
        custom_id = f"cscomeback:{key}" if asked == "survey" else f"cscomeback:{asked}:{key}"
        super().__init__(label=label, style=discord.ButtonStyle.secondary, custom_id=custom_id)
        self.key = key
        self.asked = asked

    async def callback(self, interaction: discord.Interaction):
        cog: Comeback = interaction.client.get_cog("Comeback")
        if self.key == "other":
            # Ask for the reason straight away in a box. The box has to be the
            # very first reply to the click, so the answer is recorded after it.
            await interaction.response.send_modal(ReasonModal())
            if cog is not None:
                await cog.record_answer(interaction.user, self.key, self.asked)
            return
        # Reply first: Discord gives a button three seconds to answer, and
        # recording the answer waits on the host (up to 15 seconds when it is
        # slow), which used to turn the click into "This interaction failed".
        await interaction.response.send_message("Thank you, that helps.")
        if cog is not None:
            await cog.record_answer(interaction.user, self.key, self.asked)


class ReasonModal(discord.ui.Modal, title="What stopped you?"):
    """The box shown after "Something else". What the player types is added to
    their line in the staff channel."""

    reason = discord.ui.TextInput(
        label="Tell us in a few words",
        style=discord.TextStyle.paragraph,
        placeholder="For example: not enough time, my friends stopped playing, the maps...",
        max_length=1000,
        required=True,
    )

    def __init__(self):
        super().__init__(timeout=1800)

    async def on_submit(self, interaction: discord.Interaction):
        cog: Comeback = interaction.client.get_cog("Comeback")
        # Reply first, for the same three-second reason as the buttons.
        await interaction.response.send_message(
            "Thank you, that helps. The team will read it. If you would like to tell us more, "
            "just reply here or open a ticket in the server.")
        if cog is not None:
            await cog.record_reason(interaction.user, str(self.reason.value))


class StopButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Stop these messages", style=discord.ButtonStyle.danger, custom_id="cscomeback:stop")

    async def callback(self, interaction: discord.Interaction):
        settings = _settings()
        uid = str(interaction.user.id)
        if uid not in settings["opted_out"]:
            settings["opted_out"].append(uid)
            save_data(data)
        await interaction.response.send_message(
            "Done. You will not get these messages again. (/cs comeback optin turns them back on.)"
        )


# The part that writes to members who stopped playing, at most now and then.
class Comeback(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._replies_today: dict = {}   # discord id -> (UK date, count)

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    async def cog_load(self):
        self.bot.add_view(ComebackView(self, with_survey=True))
        self.bot.add_view(ComebackView(self, with_survey=True, asked="never"))
        self.daily.start()
        # Answers given before they were sent to the host (or while it could
        # not be reached) go now, in the background.
        self._backfill = asyncio.create_task(self.send_unsent_answers())

    async def cog_unload(self):
        self.daily.cancel()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    @staticmethod
    def linked_players() -> dict:
        """discord id -> steam id, for everyone who proved the Steam account is
        theirs. A typed-in Steam id could be anybody's."""
        return {uid: str(p["steam_id"]) for uid, p in data.get("players", {}).items()
                if p.get("steam_id") and is_proven_link(p)}

    def in_our_server(self, discord_id: str) -> bool:
        """Still in our own server and not on a timeout there."""
        for guild in self.bot.guilds:
            member = guild.get_member(int(discord_id)) if discord_id.isdigit() and is_our_server(guild) else None
            if member is not None:
                return not member.bot and not member.is_timed_out()
        return False

    async def fetch_news(self) -> dict | None:
        """Our newest News post, or None when the website can't be read."""
        try:
            async with self._http().get(comeback_news.NEWS_URL) as response:
                if response.status != 200:
                    return None
                return comeback_news.newest_item(await response.json(content_type=None))
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError):
            return None

    async def fetch_last_played(self, steam_ids: list, accounts: dict | None = None,
                                not_banned: set | None = None, any_match: dict | None = None) -> dict | None:
        """steam id -> last finished match. When `accounts` is given it is
        filled with steam id -> (made at, last seen at) for every account the
        host knows (hosts from 27 Sep 2026 send them). `not_banned` is filled
        with the Steam ids the host clearly says are not banned, `any_match`
        with the last match of players who have finished one, also counting
        matches they left: the welcome back reward counts from that one."""
        if not STATS_TOKEN:
            return None
        result = {}
        for start in range(0, len(steam_ids), 50):
            chunk = steam_ids[start:start + 50]
            try:
                async with self._http().get(BACKEND_URL + "/v1/stats/last_played",
                                            params={"token": STATS_TOKEN, "ids": ",".join(chunk)}) as response:
                    if response.status != 200:
                        return None
                    body = await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError):
                return None
            if not isinstance(body, dict) or body.get("ok") is not True:
                return None
            for row in body.get("players", []):
                if not_banned is not None and row.get("steamId") and row.get("banned") is False:
                    not_banned.add(str(row["steamId"]))
                if any_match is not None and row.get("steamId") and row.get("lastMatchAt") and row.get("lastAnyMatchAt"):
                    any_match[str(row["steamId"])] = int(row["lastAnyMatchAt"])
                if row.get("steamId") and row.get("lastMatchAt"):
                    result[str(row["steamId"])] = int(row["lastMatchAt"])
                if accounts is not None and row.get("steamId") and row.get("createdAt"):
                    accounts[str(row["steamId"])] = (int(row.get("createdAt") or 0), int(row.get("lastSeenAt") or 0))
        return result

    def survey_text(self, name: str) -> str:
        return (f"Hi {name}, we have not seen you in a CS:GO Project match for a few days. "
                "What stopped you? One tap is enough, and it tells us what to fix first.")

    def never_text(self, name: str) -> str:
        return (f"Hi {name}, you made a CS:GO Project account a few days ago but have not played a match yet. "
                "What stopped you? One tap is enough, and it tells us what to fix first.")

    def news_text(self, name: str) -> str:
        return (f"Hi {name}, it has been two weeks since your last CS:GO Project match. Here is what is new:\n\n"
                f"{_settings()['news_text']}\n\n"
                "You will never get more than one of these a week.")

    def update_text(self, name: str, item: dict, last_match: float) -> str:
        now = time.time()
        return comeback_news.text(name, item, comeback_news.best_line(_settings(), item),
                                  (now - last_match) / DAY, comeback_news.busy_times(now, uk_now()))

    async def send(self, discord_id: str, kind: str, item: dict | None = None, last_match: float = 0) -> bool:
        """True when delivered. An error other than closed direct messages is
        passed on, so the round can stop."""
        try:
            user = self.bot.get_user(int(discord_id)) or await self.bot.fetch_user(int(discord_id))
        except (discord.NotFound, ValueError):
            return False
        name = data.get("players", {}).get(discord_id, {}).get("steam_name") or user.display_name
        try:
            if kind == "survey":
                await user.send(self.survey_text(name), view=ComebackView(self, with_survey=True))
            elif kind == "never":
                await user.send(self.never_text(name), view=ComebackView(self, with_survey=True, asked="never"))
            elif kind == "update":
                await user.send(self.update_text(name, item, last_match), view=ComebackView(self, with_survey=False),
                                allowed_mentions=discord.AllowedMentions.none())
            else:
                await user.send(self.news_text(name), view=ComebackView(self, with_survey=False))
            return True
        except discord.HTTPException as error:
            if error.code != CLOSED_DMS:
                raise
            return False  # direct messages closed: counted as sent, so it is not retried daily

    async def pause(self):
        """Between two messages. Many at once looks like spam to Discord."""
        await asyncio.sleep(random.uniform(*PAUSE_SECONDS))

    async def todays_plan(self) -> tuple[list, dict | None] | None:
        """Everyone due a message now, and the News post for the automatic one.
        None when the host could not be asked."""
        settings = _settings()
        links = {uid: sid for uid, sid in self.linked_players().items() if self.in_our_server(uid)}
        accounts: dict = {}
        not_banned: set = set()
        any_match: dict = {}
        last_played = await self.fetch_last_played(sorted(set(links.values())), accounts, not_banned, any_match)
        if last_played is None:
            return None
        links = {uid: sid for uid, sid in links.items() if sid in not_banned}
        now = time.time()
        plan = plan_messages(links, last_played, settings, now, accounts)
        item = None
        if settings["news_auto"]:
            plan = [row for row in plan if row[1] != "news"]  # the typed one is replaced
            item = await self.fetch_news()
            if item is not None:
                first_seen = comeback_news.remember(settings, item, now)
                save_data(data)
                if comeback_news.is_current(first_seen, now):
                    plan += comeback_news.plan_news(links, any_match, settings, now, item["id"], first_seen["out"])
        return plan, item

    async def run_round(self) -> tuple[int, int] | None:
        """One daily round. None when the backend could not be asked, so the
        round is tried again half an hour later instead of skipped for the day."""
        settings = _settings()
        today = uk_now().date().isoformat()
        if settings["today"][0] != today:
            settings["today"] = [today, 0, 0]
        counts = settings["today"]
        planned = await self.todays_plan()
        if planned is None:
            return None
        plan, item = planned
        sent = failed = 0
        for discord_id, kind, last_match in plan:
            if counts[1] >= MAX_PER_DAY or counts[2] >= MAX_FAILED_PER_DAY:
                break
            if sent or failed:
                await self.pause()
            # The round takes a while: look again at what may have changed.
            if not settings[SWITCH] or uk_now().hour >= LAST_HOUR_UK:
                break
            if kind == "update" and not settings["news_auto"]:
                continue
            if discord_id in settings["opted_out"] or not self.in_our_server(discord_id):
                continue
            # Written down first, so a restart in the middle never sends twice.
            now = time.time()
            settings["last_sent"][discord_id] = now
            settings["sent_for"].setdefault(discord_id, {})[kind] = (
                item["id"] if kind == "update" else int(now) if kind == "never" else last_match)
            counts[1] += 1
            save_data(data)
            try:
                ok = await self.send(discord_id, kind, item, last_match)
            except discord.HTTPException as error:
                botlog.problem("Come-back messages stopped for today: Discord refused one", error)
                counts[1] = MAX_PER_DAY
                failed += 1
                break
            sent += ok
            failed += not ok
            counts[2] += not ok
        save_data(data)
        return (sent, failed)

    @tasks.loop(minutes=30)
    async def daily(self):
        try:
            # Answers the host could not take yet (not updated, or offline).
            await self.send_unsent_answers()
            settings = _settings()
            if not settings[SWITCH]:
                return
            now = uk_now()
            today = now.date().isoformat()
            if not SEND_HOUR_UK <= now.hour < LAST_HOUR_UK or settings.get("ran_for") == today:
                return
            outcome = await self.run_round()
            if outcome is None:
                return  # backend not answering: try again on the next pass
            settings["ran_for"] = today
            save_data(data)
            sent, failed = outcome
            if sent or failed:
                print(f"Come-back messages: {sent} sent, {failed} could not be delivered.")
        except Exception as error:  # noqa: BLE001
            print(f"Come-back round failed: {error!r}")

    @daily.before_loop
    async def before_daily(self):
        await self.bot.wait_until_ready()

    def _answers_channel(self):
        channel_id = _settings().get("channel_id")
        return self.bot.get_channel(int(channel_id)) if channel_id else None

    @staticmethod
    def _answer_line(who: str, mention: str, key: str, reason: str = "", asked: str = "survey") -> str:
        what = "never played a match because" if asked == "never" else "stopped playing because"
        line = f"🗳️ **{who}** ({mention}) {what}: **{ALL_ANSWERS.get(key, key)}**"
        if reason:
            line += "\n" + "\n".join("> " + part for part in reason.splitlines() or [""])
        if len(line) > 1990:
            line = line[:1985] + "\n..."
        return line

    async def push_answer(self, uid: str, entry: dict) -> bool:
        """Send one answer to the host's numbers. True when the host has it."""
        steam_id = str(data.get("players", {}).get(uid, {}).get("steam_id") or "")
        if not STATS_TOKEN or not steam_id:
            return False
        body = {"steamId": steam_id, "answer": entry.get("answer", "other"), "reason": entry.get("reason", ""),
                "at": int(entry.get("at", time.time())), "asked": entry.get("asked", "survey")}
        try:
            async with self._http().post(BACKEND_URL + "/v1/stats/exit_reason", params={"token": STATS_TOKEN},
                                         json=body) as response:
                if response.status != 200:
                    return False
                reply = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError):
            return False
        ok = isinstance(reply, dict) and reply.get("ok") is True
        if ok:
            entry["pushed"] = True
            save_data(data)
        return ok

    async def send_unsent_answers(self):
        await self.bot.wait_until_ready()
        for uid, entry in list(_settings().get("answers", {}).items()):
            if not entry.get("pushed"):
                await self.push_answer(uid, entry)

    # Notes the button a member pressed, once for each member.
    async def record_answer(self, user: discord.abc.User, key: str, asked: str = "survey"):
        settings = _settings()
        entry = {"answer": key, "at": int(time.time()), "asked": asked}
        settings["answers"][str(user.id)] = entry
        save_data(data)
        # 7 Oct 2026: every press of an answer button posted a new line in the
        # staff channel and sent one more request to the host, with no limit,
        # so one player pressing the buttons over and over could flood both.
        # Their newest answer is always kept; only the first few presses in a
        # day are passed on straight away (the rest reach the host with the
        # half-hourly catch-up).
        counts = self.__dict__.setdefault("_answers_today", {})
        today = uk_now().date().isoformat()
        day, count = counts.get(str(user.id), ("", 0))
        count = count + 1 if day == today else 1
        counts[str(user.id)] = (today, count)
        if count > MAX_ANSWERS_PER_DAY:
            return
        await self.push_answer(str(user.id), entry)
        channel = self._answers_channel()
        if channel is not None:
            steam = data.get("players", {}).get(str(user.id), {})
            who = steam.get("steam_name") or user.display_name
            try:
                posted = await channel.send(self._answer_line(who, user.mention, key, asked=asked),
                                            allowed_mentions=discord.AllowedMentions.none())
                # Remembered so a reason typed in the box is added to this line.
                entry["channel_id"] = channel.id
                entry["message_id"] = posted.id
                save_data(data)
            except discord.HTTPException as error:
                botlog.swallowed("comeback.record_answer", error)

    async def record_reason(self, user: discord.abc.User, reason: str):
        """Add what the player typed after "Something else" to their line in the
        staff channel, or post it as a new line if that one cannot be edited."""
        reason = reason.strip()
        if not reason:
            return
        settings = _settings()
        uid = str(user.id)
        entry = settings["answers"].setdefault(uid, {"answer": "other", "at": int(time.time())})
        entry["reason"] = reason[:1000]
        entry["pushed"] = False
        save_data(data)
        await self.push_answer(uid, entry)
        channel = self._answers_channel()
        if channel is None:
            return
        steam = data.get("players", {}).get(uid, {})
        who = steam.get("steam_name") or user.display_name
        line = self._answer_line(who, user.mention, entry.get("answer", "other"), reason, entry.get("asked", "survey"))
        quiet = discord.AllowedMentions.none()
        if entry.get("message_id") and entry.get("channel_id") == channel.id:
            try:
                await channel.get_partial_message(int(entry["message_id"])).edit(content=line, allowed_mentions=quiet)
                return
            except discord.HTTPException as error:
                botlog.swallowed("comeback.record_reason", error)  # deleted or too old to edit: post it fresh below
        try:
            await channel.send(line, allowed_mentions=quiet)
        except discord.HTTPException as error:
            botlog.swallowed("comeback.record_reason", error)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Pass a player's written reply to a come-back message on to staff."""
        if message.author.bot or message.guild is not None:
            return
        settings = _settings()
        uid = str(message.author.id)
        last_sent = max(settings.get("last_sent", {}).get(uid, 0),
                        settings.get("preview_at", {}).get(uid, 0),
                        # Pressing a button counts too, so a reply to a message
                        # sent before this rule existed is still passed on.
                        settings.get("answers", {}).get(uid, {}).get("at", 0))
        if not last_sent or time.time() - last_sent > REPLY_WINDOW_DAYS * DAY:
            return  # not a reply to one of ours
        channel_id = settings.get("channel_id")
        channel = self.bot.get_channel(int(channel_id)) if channel_id else None
        if channel is None:
            return
        today = uk_now().date().isoformat()
        day, count = self._replies_today.get(uid, ("", 0))
        count = count + 1 if day == today else 1
        self._replies_today[uid] = (today, count)
        if count > MAX_REPLIES_PER_DAY:
            return
        text = (message.content or "").strip()
        if len(text) > 1500:
            text = text[:1500] + "..."
        attachments = [a.url for a in message.attachments][:4]
        if not text and not attachments:
            return
        steam = data.get("players", {}).get(uid, {})
        who = steam.get("steam_name") or message.author.display_name
        answer = settings.get("answers", {}).get(uid, {}).get("answer")
        lines = [f"💬 **{who}** ({message.author.mention}) replied to the come-back message"
                 + (f" (they picked: **{ALL_ANSWERS.get(answer, answer)}**)" if answer else "") + ":"]
        if text:
            lines.extend("> " + line for line in text.splitlines() or [""])
        lines.extend(attachments)
        body = "\n".join(lines)
        if len(body) > 1990:
            # Discord refuses a message over 2000 characters, and a refused
            # message would mean staff never see the reply at all.
            body = body[:1985] + "\n..."
        try:
            # No pings from the player's own words (an @everyone in a reply
            # must not reach the whole staff channel).
            await channel.send(body, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return
        if count == 1:
            try:
                await message.channel.send("Thank you. The team has your message.")
            except discord.HTTPException as error:
                botlog.swallowed("comeback.on_message", error)

    # ------------------------------------------------------------------
    # Commands

    @comeback_group.command(name="enable", description="Come-back messages on or off")
    @staff_check()
    async def enable(self, interaction: discord.Interaction, on: bool):
        _settings()[SWITCH] = on
        save_data(data)
        note = "" if STATS_TOKEN else " Note: STATS_TOKEN is not in the bot's .env, so nothing can be sent yet."
        await interaction.response.send_message(
            ("Come-back messages are on. They go out once a day after 6pm UK time.\n"
             f"This also starts the two older messages that ask **what stopped you?**: to players who last played "
             f"{SURVEY_AFTER_DAYS} to {NEWS_AFTER_DAYS} days ago, and to players who made an account "
             f"{NEVER_AFTER_DAYS} to {NEVER_UNTIL_DAYS} days ago and never finished a match. "
             "`/cs comeback preview` shows you all of them." if on
             else "Come-back messages are off.") + note, ephemeral=True)

    # Command: sets what is new, which goes in the message.
    @comeback_group.command(name="news", description="14-day text, or auto = News post")
    @staff_check()
    async def news(self, interaction: discord.Interaction, text: str = ""):
        settings = _settings()
        first, _, best = text.strip().partition(" ")
        settings["news_auto"] = first.lower() == "auto"
        if settings["news_auto"]:
            await interaction.response.defer(ephemeral=True, thinking=True)
            best = comeback_news.clean_best(best)
            item = await self.fetch_news()
            kept = settings["news_best"].get("text")
            if best.lower() == "none":
                settings["news_best"] = {}
                said = "Best bits cleared, so the message leaves them out. "
            elif best and item:
                settings["news_best"] = {"id": item["id"], "text": best}
                said = f"Best bits of {item['title']}: {best}. "
            elif best:
                said = "I couldn't read our News page, so your line was not saved. Try again in a few minutes. "
            elif not kept:
                said = "No best bits typed, so the message leaves them out. Add them with `auto your line`. "
            elif item and not comeback_news.best_line(settings, item):
                said = (f"The saved best bits were for an older post, so the message about {item['title']} leaves "
                        "them out. Add new ones with `auto your line`. ")
            else:
                said = f"Saved best bits kept: {kept}. Clear them with `auto none`. "
            save_data(data)
            await interaction.followup.send(
                said
                + "Automatic. Players away for 21 days or more hear about our newest News post, at most once in four weeks. "
                + ("Come-back messages are on, so the first ones can go out from tomorrow evening."
                   if settings[SWITCH] else "Nothing is sent until you run `/cs comeback enable`.")
                + " `/cs comeback preview` shows you the text.", ephemeral=True)
            return
        settings["news_text"] = text.strip()[:1500]
        save_data(data)
        await interaction.response.send_message(
            "Saved. The 14-day message will say:\n\n" + text if text.strip()
            else "Cleared. No 14-day message will be sent.", ephemeral=True)

    @comeback_group.command(name="channel", description="Where players' answers are posted")
    @staff_check()
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        _settings()["channel_id"] = channel.id
        save_data(data)
        await interaction.response.send_message(f"Answers will be posted in {channel.mention}.", ephemeral=True)

    # Command: how many got a message and what they answered.
    @comeback_group.command(name="status", description="Is it on, and the answers")
    @staff_check()
    async def status(self, interaction: discord.Interaction):
        settings = _settings()
        tally = {}
        for answer in settings["answers"].values():
            tally[answer.get("answer")] = tally.get(answer.get("answer"), 0) + 1
        lines = [
            f"Come-back messages are **{'on' if settings[SWITCH] else 'off'}**."
            + (" They were on in the bot before the December 2026 upload; they stay off until someone runs "
               "`/cs comeback enable` again." if settings.get("enabled") and not settings[SWITCH] else ""),
            f"Linked players who can be messaged: **{len(self.linked_players())}**, opted out: **{len(settings['opted_out'])}**.",
            ("News message: **automatic**. Best bits typed: "
             + (settings["news_best"].get("text") or "none") + "." if settings["news_auto"] else
             f"14-day message: {'set' if settings['news_text'] else 'not set (so none are sent)'}. "
             "The automatic news message is off."),
            f"At most {MAX_PER_DAY} a day are sent, slowly, and never to banned players.",
            "Answers so far:" if tally else "No answers yet.",
        ]
        for key, label in ALL_ANSWERS.items():
            if tally.get(key):
                lines.append(f"  {label}: **{tally[key]}**")
        if not STATS_TOKEN:
            lines.append("STATS_TOKEN is missing from the bot's .env, so no messages can be sent.")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    # Command: sends the message to yourself first.
    @comeback_group.command(name="preview", description="Send yourself a preview")
    @staff_check()
    async def preview(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = interaction.user.display_name
        try:
            await interaction.user.send("(Preview) " + self.survey_text(name), view=ComebackView(self, with_survey=True))
            # So a reply to the preview is passed on too, and staff can see
            # exactly what the moderators would get. Kept apart from last_sent
            # so a preview never delays a real message.
            _settings()["preview_at"][str(interaction.user.id)] = int(time.time())
            save_data(data)
            await interaction.user.send("(Preview) " + self.never_text(name),
                                        view=ComebackView(self, with_survey=True, asked="never"))
            if _settings()["news_text"]:
                await interaction.user.send("(Preview) " + self.news_text(name), view=ComebackView(self, with_survey=False))
            item = await self.fetch_news()  # shown even while it is off, so it can be read first
            if item is not None:
                for days in (comeback_news.AWAY_FROM_DAYS, comeback_news.LONG_AWAY_DAYS + 1):
                    await interaction.user.send(
                        f"(Preview, away {days} days) " + self.update_text(name, item, time.time() - days * DAY),
                        view=ComebackView(self, with_survey=False), allowed_mentions=discord.AllowedMentions.none())
            await interaction.followup.send("Sent to your direct messages.", ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("Could not message you. Are your direct messages open?", ephemeral=True)

    @comeback_group.command(name="optout", description="Stop come-back messages to you")
    async def optout(self, interaction: discord.Interaction):
        settings = _settings()
        uid = str(interaction.user.id)
        if uid not in settings["opted_out"]:
            settings["opted_out"].append(uid)
            save_data(data)
        await interaction.response.send_message("Done. You will not get these messages.", ephemeral=True)

    @comeback_group.command(name="optin", description="Allow come-back messages again")
    async def optin(self, interaction: discord.Interaction):
        settings = _settings()
        uid = str(interaction.user.id)
        if uid in settings["opted_out"]:
            settings["opted_out"].remove(uid)
            save_data(data)
        await interaction.response.send_message("Done. You may get a message if you are away for a while.",
                                                ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Comeback(bot)
    await bot.add_cog(cog)
    for command in comeback_group.walk_commands():
        command.binding = cog
