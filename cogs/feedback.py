"""
The leave-feedback channel, player reviews and the review score channel
(added 2 November 2026).

WHAT IT DOES
  * A channel, #leave-feedback, that verified players can see but not type
    in. It is put in the same category as #updates, straight under it. It holds one message with two buttons:

      Leave a review   pick 1 to 5 stars, write a few words (optional) and the
                       name to show. The review goes on the website
                       (example.com/reviews.html) and counts towards
                       the star rating on the home page. One review per
                       person: leaving another one replaces the old one.
      Send feedback    pick Bug, Improvement, What I like or What I'd like to
                       see, then write it. It is posted in the staff
                       notifications channel. Never shown publicly.

  * Every review is also posted in the staff notifications channel with a
    "Hide from website" button, so staff can take a bad one down in one press
    (and "Show on website" to put it back). A review with a word from the
    automod banned word list (/cs automod addword) is held back and only
    goes up when staff press "Show on website".

  * A voice channel nobody can join, under the live numbers (the players
    online / searching / servers in use counters from cogs/live_info.py),
    whose name is our rating, for example "Reviews: 4.4 / 5 (14)". The rating
    is the same one the website shows: the reviews left here AND our
    Trustpilot reviews, each review counting once. Brought up to date every
    ten minutes, and a couple of minutes after someone leaves a review.

HOW A REVIEW GETS TO THE WEBSITE
  The bot sends it to the website's internal database API (POST /bot/rpc,
  method saveReview) with the same address and token the Supporter roles use
  (DB_API_URL and SUPPORTER_API_TOKEN in .env). If the API can't be reached,
  the review is kept in data.json and sent again every five minutes, so
  nothing is lost. The rating for the counter comes from the website's public
  address REVIEWS_SUMMARY_URL (default
  https://example.com/api/reviews/summary).

  The database needs sql/migrations/reviews.sql run on it once.

OUR SUPPORT RATING ON THE WEBSITE (17 Dec 2026)
  The star ratings players give when their support ticket closes
  (cogs/tickets.py, data.json "ticket_ratings") are also shown on the
  website, on the reviews page and under the review score on the home page.
  Every five minutes, when the totals have changed, this file sends them to
  the same database API (POST /bot/rpc, method saveSupportRating). Only the
  totals go: how many ratings, the stars added up, and how many of each star.
  No names, no ticket numbers, no reasons. The website keeps them apart from
  the review score.

Commands (staff), under /cs live:
  feedback   make the channel and post the buttons (or move them to the
             channel you pick), pick the staff notifications channel, and see
             what is set up
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from cogs import set_roles
from cogs.live_info import live_group
from storage import data, save_data, is_moderator
from shared import staff_check
# Each part has its own file (19 Dec 2026). Other cogs and the tests keep using
# them as feedback.<name>, so every name is still brought in here.
from cogs.feedback_channels import (  # noqa: F401
    DEFAULT_STAFF_CHANNEL_ID, ensure_counter, ensure_staff_channel, find_staff_channel,
    panel_overwrites, place_below_updates)
from cogs.feedback_common import (  # noqa: F401
    FEEDBACK_KINDS, REVIEWS_PAGE, conf, counter_name, feedback_embed, has_banned_word, name_for,
    panel_embed, review_embed, review_id_from, steam_for, wait_left)
from cogs.feedback_forms import (  # noqa: F401
    FeedbackModal, KindSelect, PanelView, ReviewModal, ReviewStaffView, StarSelect, _OneSelectView,
    _reply, _wait_text)
from cogs.feedback_support_rating import send_support_rating, support_status_line, support_totals  # noqa: F401
from cogs.feedback_website import (  # noqa: F401
    API_TOKEN, API_URL, ApiError, SUMMARY_URL, _http, api_ready, call_api, close_http, fetch_summary)

CHANNEL_NAME = "leave-feedback"
COUNTER_MINUTES = 10
RETRY_MINUTES = 5
REVIEW_GAP_SECONDS = 10 * 60     # one review (or change to a review) every ten minutes
FEEDBACK_GAP_SECONDS = 2 * 60    # one piece of feedback every two minutes
MAX_PENDING = 200


# ---------------------------------------------------------------------------
# The cog
# ---------------------------------------------------------------------------

# The part for reviews and feedback: the buttons, the counter and the staff
# channel.
class Feedback(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._soon: Optional[asyncio.Task] = None

    async def cog_load(self):
        self.bot.add_view(PanelView(self))
        self.bot.add_view(ReviewStaffView(self))
        self.counter.start()
        self.retry.start()

    async def cog_unload(self):
        self.counter.cancel()
        self.retry.cancel()
        if self._soon is not None:
            self._soon.cancel()
        await close_http()

    def _guild(self):
        c = conf()
        for guild in self.bot.guilds:
            if guild.get_channel(c.get("channel_id") or 0) is not None:
                return guild
        role_id = data["verification"]["config"].get("verified_role_id")
        for guild in self.bot.guilds:
            if role_id and guild.get_role(role_id) is not None:
                return guild
        return self.bot.guilds[0] if len(self.bot.guilds) == 1 else None

    # ---- setting up ---------------------------------------------------------

    async def post_panel(self, channel) -> None:
        c = conf()
        old_channel = channel.guild.get_channel(c.get("channel_id") or 0)
        if c.get("panel_message_id") and old_channel is not None:
            try:
                await old_channel.get_partial_message(c["panel_message_id"]).delete()
            except discord.HTTPException as error:
                botlog.swallowed("feedback: removing the old buttons", error)
        message = await channel.send(embed=panel_embed(), view=PanelView(self))
        c["channel_id"] = channel.id
        c["panel_message_id"] = message.id
        save_data(data)
        botlog.decision("feedback", f"posted the buttons in #{channel.name}")

    async def make_everything(self, guild, panel_channel=None) -> list:
        """Make whatever is missing. Returns plain lines saying what was done."""
        c = conf()
        done = []
        target = panel_channel or guild.get_channel(c.get("channel_id") or 0)
        if target is None:
            target = await guild.create_text_channel(
                CHANNEL_NAME, topic="Leave a review or send us feedback.", overwrites=panel_overwrites(guild),
                reason="Feedback channel")
            done.append(f"made {target.mention}")
        if panel_channel is not None or c.get("channel_id") != target.id or not c.get("panel_message_id"):
            await self.post_panel(target)
            done.append(f"posted the buttons in {target.mention}")
        if panel_channel is None and not c.get("placed_below_updates"):
            try:
                if await place_below_updates(target):
                    done.append(f"moved {target.mention} below the updates channel")
            except discord.HTTPException as error:
                botlog.swallowed("feedback: moving the channel below updates", error)
        had_staff = find_staff_channel(guild) is not None
        staff = await ensure_staff_channel(guild)
        if not had_staff:
            done.append(f"made {staff.mention} for staff notifications")
        had_counter = guild.get_channel(c.get("counter_id") or 0) is not None
        await ensure_counter(guild)
        if not had_counter:
            done.append("made the review score channel under the live numbers")
        c["auto_made"] = True
        save_data(data)
        await self.update_counter(guild)
        return done

    @commands.Cog.listener()
    async def on_ready(self):
        c = conf()
        if c.get("auto_made"):
            # Made before 2 Nov 2026 evening: put it below #updates once.
            if not c.get("placed_below_updates"):
                guild = self._guild()
                channel = guild.get_channel(c.get("channel_id") or 0) if guild is not None else None
                if channel is not None:
                    try:
                        await place_below_updates(channel)
                    except discord.HTTPException as error:
                        botlog.swallowed("feedback: moving the channel below updates", error)
            return
        guild = self._guild()
        if guild is None or not data["verification"]["config"].get("verified_role_id"):
            botlog.event("Feedback: the leave-feedback channel was not made yet because verification is not set up. "
                         "Run /cs live feedback once it is.")
            return
        c["auto_made"] = True  # marked first, so a failure is not repeated on every restart
        save_data(data)
        try:
            await self.make_everything(guild)
        except discord.HTTPException as error:
            botlog.problem("Feedback: could not make the channels (the bot needs Manage Channels). "
                           "Run /cs live feedback after fixing it", error)

    # ---- reviews -------------------------------------------------------------

    async def start_review(self, interaction: discord.Interaction):
        if interaction.guild is None:
            return
        if not set_roles.is_verified(interaction.user):
            await _reply(interaction, "You need to be verified first. Head to the verify channel.")
            return
        left = wait_left(conf()["last_review_at"], interaction.user.id, REVIEW_GAP_SECONDS)
        if left:
            await _reply(interaction, f"You've just left a review. You can change it again in {_wait_text(left)}.")
            return
        await interaction.response.send_message(
            "How many stars would you give CS:GO Project?", view=_OneSelectView(StarSelect(self)), ephemeral=True)

    # Saves a review and shows it.
    async def submit_review(self, interaction: discord.Interaction, stars: int, name: str, text: str):
        member = interaction.user
        name = " ".join(name.split())[:32] or name_for(member)
        review = {
            "discordId": str(member.id),
            "steamId": steam_for(member),
            "stars": int(stars),
            "name": name,
            "text": text.strip()[:1000],
            "held": has_banned_word(name, text),
        }
        c = conf()
        c["last_review_at"][str(member.id)] = time.time()
        save_data(data)
        botlog.decision("feedback", f"{botlog.who(member)} left a {stars} star review")
        try:
            result = await call_api("saveReview", review)
        except ApiError as error:
            botlog.problem(f"Feedback: a review could not be saved yet ({error}); kept to send again", None)
            self._queue(review)
            await _reply(interaction, "Thanks! Your review is saved and will be on the website within a few minutes.")
            return
        await self._after_saved(member, review, result, interaction)

    def _queue(self, review: dict):
        pending = conf()["pending_reviews"]
        # Only the newest review from each person is worth keeping.
        pending[:] = [p for p in pending if p.get("discordId") != review["discordId"]]
        pending.append(review)
        del pending[:-MAX_PENDING]
        save_data(data)

    # After a review is saved: thanks the member and says how to change it.
    async def _after_saved(self, member, review: dict, result, interaction=None):
        result = result if isinstance(result, dict) else {}
        review_id = result.get("id")
        state = int(result.get("hidden") or 0)
        c = conf()
        c["reviews_sent"] = int(c.get("reviews_sent") or 0) + 1
        if review_id is not None:
            c["review_state"][str(review_id)] = state
        save_data(data)
        if interaction is not None:
            if state == 0:
                text = (f"Thanks for the review! It's on the website now: {REVIEWS_PAGE}\n"
                        "Want to change it? Press Leave a review again.")
            elif state == 1:
                text = "Thanks, your review is saved. Staff have hidden your earlier review, so this one isn't shown."
            else:
                text = "Thanks, your review is saved. Staff will have a look before it goes on the website."
            await _reply(interaction, text)
        guild = getattr(member, "guild", None) or self._guild()
        staff = find_staff_channel(guild) if guild is not None else None
        if staff is not None:
            try:
                await staff.send(embed=review_embed(review, member, review_id, state),
                                 view=ReviewStaffView(self, hidden=state != 0),
                                 allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as error:
                botlog.swallowed("feedback: posting a review in the staff channel", error)
        self.update_soon()

    # Staff hide or show one review.
    async def toggle_review(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None or not (interaction.user.guild_permissions.administrator
                                 or is_moderator(guild, interaction.user)):
            await _reply(interaction, "Only staff can do that.")
            return
        review_id = review_id_from(interaction.message)
        if review_id is None:
            await _reply(interaction, "I can't tell which review this is (the review number is missing).")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        now_hidden = int(conf()["review_state"].get(str(review_id), 0)) == 0
        try:
            result = await call_api("setReviewHidden", review_id, now_hidden)
        except ApiError as error:
            await _reply(interaction, f"Couldn't change it: {error}. Try again in a minute.")
            return
        if result is None:
            await _reply(interaction, "That review is not in the database any more.")
            return
        state = int(result.get("hidden") or 0) if isinstance(result, dict) else (1 if now_hidden else 0)
        conf()["review_state"][str(review_id)] = state
        save_data(data)
        botlog.decision("feedback", f"{botlog.who(interaction.user)} {'hid' if state else 'showed'} review {review_id}")
        try:
            embed = interaction.message.embeds[0] if interaction.message.embeds else None
            if embed is not None:
                for index, field in enumerate(embed.fields):
                    if field.name == "Status":
                        embed.set_field_at(index, name="Status", inline=False,
                                           value=(f"Hidden by {interaction.user.mention}" if state
                                                  else f"On the website (shown by {interaction.user.mention})"))
                embed.colour = discord.Colour(0x838C9B if state else 0x3BCB73)
            await interaction.message.edit(embed=embed, view=ReviewStaffView(self, hidden=bool(state)))
        except discord.HTTPException as error:
            botlog.swallowed("feedback: updating the staff copy of a review", error)
        await _reply(interaction, "Done. It's hidden from the website." if state else "Done. It's on the website again.")
        self.update_soon()

    # ---- feedback ----------------------------------------------------------

    async def start_feedback(self, interaction: discord.Interaction):
        if interaction.guild is None:
            return
        if not set_roles.is_verified(interaction.user):
            await _reply(interaction, "You need to be verified first. Head to the verify channel.")
            return
        left = wait_left(conf()["last_feedback_at"], interaction.user.id, FEEDBACK_GAP_SECONDS)
        if left:
            await _reply(interaction, f"Thanks for the feedback! You can send more in {_wait_text(left)}.")
            return
        await interaction.response.send_message(
            "What kind of feedback is it?", view=_OneSelectView(KindSelect(self)), ephemeral=True)

    # Sends feedback to the staff channel.
    async def submit_feedback(self, interaction: discord.Interaction, kind: str, text: str, where: str = ""):
        member = interaction.user
        staff = find_staff_channel(interaction.guild)
        if staff is None:
            try:
                staff = await ensure_staff_channel(interaction.guild)
            except discord.HTTPException as error:
                botlog.problem("Feedback: there is no staff notifications channel and one could not be made", error)
                await _reply(interaction, "Sorry, that couldn't be sent right now. Please open a ticket instead.")
                return
        await staff.send(embed=feedback_embed(kind, member, text, where),
                         allowed_mentions=discord.AllowedMentions.none())
        c = conf()
        c["last_feedback_at"][str(member.id)] = time.time()
        c["feedback_sent"] = int(c.get("feedback_sent") or 0) + 1
        save_data(data)
        botlog.decision("feedback", f"{botlog.who(member)} sent feedback ({kind})")
        thanks = {
            "bug": "Thanks for reporting it! Staff have been sent the details.",
            "improvement": "Thanks for the idea! Staff have been sent it.",
            "like": "Thanks, that's great to hear! Staff have been sent it.",
            "wish": "Thanks! Staff have been sent your idea.",
        }
        await _reply(interaction, thanks.get(kind, "Thanks! Staff have been sent it."))

    # ---- the review score channel -------------------------------------------

    async def update_counter(self, guild) -> bool:
        channel = guild.get_channel(conf().get("counter_id") or 0)
        if channel is None:
            return False
        name = counter_name(await fetch_summary())
        if name is None or channel.name == name:
            return False
        try:
            await channel.edit(name=name, reason="Review score")
            return True
        except discord.HTTPException as error:
            botlog.swallowed("feedback: renaming the review score channel", error)
            return False

    def update_soon(self):
        """Refresh the counter a couple of minutes after a change (the website
        keeps its numbers for a minute)."""
        if self._soon is not None and not self._soon.done():
            return

        async def later():
            await asyncio.sleep(130)
            guild = self._guild()
            if guild is not None:
                await self.update_counter(guild)

        try:
            self._soon = asyncio.get_running_loop().create_task(later())
        except RuntimeError:
            self._soon = None

    @tasks.loop(minutes=COUNTER_MINUTES)
    async def counter(self):
        try:
            guild = self._guild()
            if guild is not None:
                await self.update_counter(guild)
        except Exception as error:  # noqa: BLE001
            botlog.problem("Feedback: the review score channel failed", error)

    @counter.before_loop
    async def before_counter(self):
        await self.bot.wait_until_ready()

    # ---- reviews that could not be sent yet ---------------------------------

    async def send_pending(self) -> int:
        pending = conf()["pending_reviews"]
        if not pending or not api_ready():
            return 0
        guild = self._guild()
        sent = 0
        for review in list(pending):
            try:
                result = await call_api("saveReview", review)
            except ApiError as error:
                botlog.event(f"Feedback: {len(pending)} reviews still waiting to be sent ({error})")
                break
            pending.remove(review)
            save_data(data)
            sent += 1
            member = guild.get_member(int(review["discordId"])) if guild is not None else None
            await self._after_saved(member or _Gone(review["discordId"], guild), review, result)
        return sent

    @tasks.loop(minutes=RETRY_MINUTES)
    async def retry(self):
        try:
            await self.send_pending()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Feedback: sending waiting reviews failed", error)
        try:
            await send_support_rating()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Feedback: sending the support rating failed", error)

    @retry.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()

    # ---- command ------------------------------------------------------------

    # Command: makes the channels and buttons.
    @live_group.command(name="feedback", description="Feedback and staff channels, score")
    @staff_check()
    @app_commands.describe(channel="Post the buttons here", staff_channel="Where feedback and reviews go")
    async def feedback_command(self, interaction: discord.Interaction,
                               channel: Optional[discord.TextChannel] = None,
                               staff_channel: Optional[discord.TextChannel] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        c = conf()
        if staff_channel is not None:
            c["staff_channel_id"] = staff_channel.id
            save_data(data)
        try:
            done = await self.make_everything(guild, panel_channel=channel)
        except discord.HTTPException as error:
            botlog.problem("Feedback: setup failed", error)
            await interaction.followup.send("Discord refused. The bot needs Manage Channels.", ephemeral=True)
            return
        lines = [("Done: " + "; ".join(done) + ".") if done else "Everything was already set up."]
        panel = guild.get_channel(c.get("channel_id") or 0)
        staff = find_staff_channel(guild)
        counter = guild.get_channel(c.get("counter_id") or 0)
        lines.append(f"Buttons: {panel.mention if panel else 'missing'}")
        lines.append(f"Feedback and new reviews go to: {staff.mention if staff else 'nowhere yet'}")
        lines.append(f"Review score channel: {counter.name if counter else 'missing'}")
        lines.append(f"Reviews sent so far: {c.get('reviews_sent', 0)}. Feedback sent so far: {c.get('feedback_sent', 0)}.")
        if c["pending_reviews"]:
            lines.append(f"⚠️ {len(c['pending_reviews'])} reviews are waiting to reach the website.")
        if not api_ready():
            lines.append("⚠️ DB_API_URL and SUPPORTER_API_TOKEN are missing from the bot's .env, so reviews "
                         "can't reach the website yet.")
        else:
            try:
                await call_api("reviewsReady")
                lines.append("\U0001F7E2 The website database takes reviews.")
            except ApiError as error:
                lines.append(f"\U0001F534 The website database: {error}.")
        summary = await fetch_summary()
        if summary is None:
            lines.append(f"\U0001F534 Could not read the score from {SUMMARY_URL}.")
        else:
            lines.append(f"Score right now: {counter_name(summary)}")
            lines.append(support_status_line(summary))
        await interaction.followup.send("\n".join(lines), ephemeral=True)


class _Gone:
    """Stands in for a member who left before their waiting review was sent."""

    def __init__(self, uid, guild):
        self.id = int(uid)
        self.guild = guild
        self.mention = f"<@{uid}>"


async def setup_cog(bot: commands.Bot):
    cog = Feedback(bot)
    await bot.add_cog(cog)
    for command in live_group.walk_commands():
        if command.callback.__qualname__.startswith("Feedback."):
            command.binding = cog
