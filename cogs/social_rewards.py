"""
Social post reward (added 18 November 2026).

THE OWNER'S RULE
  A player who posts on social media with #csgoproject gets, once a day,
  24 hours of Supporter and 5 cases (1 expensive, 2 mid, 2 cheap). Paying
  Supporters and Supporter+ can post too and get the cases. The post has to
  show CS:GO Project (gameplay or a launcher screenshot), not a blank post.
  The project needs players, and daily posts spread the word.

HOW A PLAYER CLAIMS
  1. Once: link their TikTok, YouTube, X or Instagram account (the Link an
     account button in the claim channel). One player per account, and one
     account per site for each player.
  2. Post with #ad at the start of the caption and #csgoproject in it.
     (UK rules: a post made for a reward is an advert and must say so at the
     start.)
  3. Press Claim today's reward and paste the link. (My status shows their
     linked accounts and whether today's reward is ready.)

WHAT THE BOT CHECKS BY ITSELF (social_check.py)
  * the player has connected Discord in the launcher (so the bot knows whose
    launcher account to reward)
  * the post is from their linked account, has #csgoproject and the ad
    label, and is less than 24 hours old
  * nobody has used that post before, and the player hasn't claimed today
    (UK day)
  Passes are rewarded straight away. Posts the bot can't read (all Instagram
  posts, any post the site won't show, and since 21 Nov 2026 most TikTok
  posts, because TikTok stopped telling bots the caption) go to the staff
  notifications channel with Approve and Refuse buttons. For TikTok the bot
  still checks the age, and the account when TikTok's own link says it.
  Every claim's result is written to the bot's log (21 Nov 2026), so staff can
  see why someone's claim didn't go through.

THE REWARD
  * 5 cases from the host (POST /v1/bot/social-reward, see host_api.py). The
    host keeps its own once-a-day guard, so the same claim can't pay twice.
  * The day of Supporter from the website's database API (grantSocialDay).
    That is where the launcher, the game servers and the Discord role sync all
    ask who is a Supporter, so all of them follow it. The role is given
    straight away and taken away again by the normal role sync once the
    24 hours are up.
  * The post is reposted in the community posts channel, which is free
    advertising inside Discord and lets everyone see junk.

STAFF
  Every repost has a Remove button (staff only). It takes back the day of
  Supporter and any of the 5 cases the player hasn't opened or traded yet, and
  gives the player a strike. After 3 strikes they can't claim any more.
  If the day of Supporter still can't be given after an hour of tries, staff
  get a message saying why in plain words, with a Try again button (22 Nov
  2026). Claims like that from the last week are also tried again by
  themselves every time the bot starts.
  /cs social setup     post the buttons again (or pick other channels)

THE CHANNELS (19 Nov 2026)
  The bot makes #claim-rewards and #community-posts by itself when it starts,
  in the CONTENT category (SOCIAL_CATEGORY_ID in .env changes it), and posts
  the buttons. Verified players can read both and press the buttons; nobody
  can type. If they already exist it uses them (and moves them into the
  category). A deleted channel or panel is made again at the next start.
  /cs social unlink    free up a member's linked account
  /cs social strikes   see or set a member's strikes

WHAT IT NEEDS
  The new CsgoProjectHost.exe (18 Nov 2026) for the cases, and the
  website's database API with sql/migrations/social_post_reward.sql run for
  the day of Supporter. The addresses and passwords are the ones the bot
  already has (HOST_BOT_URL or HOST_BANS_URL, INVITE_API_TOKEN, DB_API_URL,
  SUPPORTER_API_TOKEN). Optional: YOUTUBE_API_KEY lets it read YouTube
  descriptions and upload times too.
"""
from __future__ import annotations

import os
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
import host_api
import social_check
from social_check import SITES, SITE_NAMES, show_handle
from storage import data, save_data
from shared import cs, staff_check
# The rules and the buttons are in their own files (19 Dec 2026).
from cogs.social_forms import ClaimPanel, RemoveView, RetryDayView, ReviewView, panel_embed
from cogs.social_rules import (  # noqa: F401
    CASES, RELINK_DAYS, STORE_KEY, STRIKES_TO_STOP, claim_by_message, claim_problem, link_account, linked_handle,
    linked_steam_id, log_claim, next_uk_midnight, plain_web_problem, prune_claims, retry_failed_days,
    status_text, store, strikes_of, success_text, uk_day, unlink_account)

# Kept short on purpose: Discord refuses the whole /cs command once its names
# and descriptions pass 8,000 characters (tests/test_botlog.py). Players use
# the buttons in the claim channel, so only staff have commands here.
social_group = app_commands.Group(name="social", description="Post rewards", parent=cs)
WEB_TRIES = 30           # tries at the day of Supporter, two minutes apart

# 19 Nov 2026: the bot makes the two channels itself, in the CONTENT category.
CLAIM_CHANNEL_NAME = "claim-rewards"
POSTS_CHANNEL_NAME = "community-posts"
DEFAULT_CATEGORY_ID = 100000000000000007


def category_id() -> int:
    try:
        return int((os.getenv("SOCIAL_CATEGORY_ID") or "").strip() or DEFAULT_CATEGORY_ID)
    except ValueError:
        return DEFAULT_CATEGORY_ID


# ----------------------------------------------------------------------------
# The cog
# ----------------------------------------------------------------------------

# The part that gives players something for posting about the project.
class SocialRewards(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._busy: set = set()
        self._warned: set = set()

    async def cog_load(self):
        self.bot.add_view(ClaimPanel(self))
        self.bot.add_view(RemoveView(self))
        self.bot.add_view(ReviewView(self))
        self.bot.add_view(RetryDayView(self))
        if retry_failed_days():
            save_data(data)
        self.retry_loop.start()

    def cog_unload(self):
        self.retry_loop.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        """Make the claim and posts channels by itself (19 Nov 2026), once per
        start. on_ready can fire again after a reconnect; once is enough."""
        if getattr(self, "_channels_checked", False):
            return
        self._channels_checked = True
        guild = self._home_guild()
        if guild is None:
            return
        try:
            done = await self.ensure_channels(guild)
        except discord.HTTPException as error:
            botlog.problem("Social rewards: could not make the claim-rewards and community-posts channels "
                           "(the bot needs Manage Channels and Manage Roles). Run /cs social setup after "
                           "fixing it", error)
            return
        if done:
            botlog.decision("social", "set up the post reward channels: " + ", ".join(done))

    def _home_guild(self):
        """The server with the CONTENT category, else the bot's only server."""
        for guild in self.bot.guilds:
            if isinstance(guild.get_channel(category_id()), discord.CategoryChannel):
                return guild
        return self.bot.guilds[0] if self.bot.guilds else None

    async def _find_or_make(self, guild, category, key: str, name: str, topic: str):
        """The channel saved under key, else one with this name, else a new one.
        Returns (channel, what was done or None)."""
        from cogs import set_roles
        config = store()["config"]
        channel = guild.get_channel(int(config.get(key) or 0))
        if not isinstance(channel, discord.TextChannel):
            pool = category.text_channels if category is not None else []
            channel = discord.utils.get(pool, name=name) or discord.utils.get(guild.text_channels, name=name)
        if channel is None:
            channel = await guild.create_text_channel(
                name, category=category, topic=topic,
                overwrites=set_roles.channel_overwrites(guild), reason="Social post rewards")
            config[key] = channel.id
            return channel, f"made #{name}"
        did = None
        if category is not None and channel.category_id != category.id:
            await channel.edit(category=category, reason="Social post rewards")
            did = f"moved #{channel.name} into {category.name}"
        config[key] = channel.id
        return channel, did

    async def _panel_missing(self, channel) -> bool:
        message_id = store()["config"].get("panel_message_id")
        if not message_id:
            return True
        try:
            await channel.fetch_message(int(message_id))
            return False
        except discord.NotFound:
            return True
        except discord.HTTPException as error:
            botlog.swallowed("social: checking the claim panel is still there", error)
            return False

    async def post_panel(self, channel):
        """Post the buttons in channel, taking the old panel away first."""
        config = store()["config"]
        old_id = config.get("panel_message_id")
        old_channel = channel.guild.get_channel(int(config.get("claim_channel_id") or 0))
        if old_id and old_channel is not None:
            try:
                await old_channel.get_partial_message(int(old_id)).delete()
            except discord.HTTPException as error:
                botlog.swallowed("social: removing the old claim panel", error)
        message = await channel.send(embed=panel_embed(), view=ClaimPanel(self))
        config["claim_channel_id"] = channel.id
        config["panel_message_id"] = message.id
        save_data(data)
        return message

    async def ensure_channels(self, guild) -> list:
        """Both channels in the CONTENT category and the buttons posted.
        Returns what it had to do (empty when everything was already there)."""
        category = guild.get_channel(category_id())
        if not isinstance(category, discord.CategoryChannel):
            botlog.warning(f"Social rewards: category {category_id()} was not found, so the channels "
                           "go at the top of the channel list")
            category = None
        config = store()["config"]
        old_claim = config.get("claim_channel_id")
        done = []
        claim, did = await self._find_or_make(
            guild, category, "claim_channel_id", CLAIM_CHANNEL_NAME,
            "Post about CS:GO Project once a day and claim 5 cases and a day of Supporter.")
        if did:
            done.append(did)
        posts, did = await self._find_or_make(
            guild, category, "posts_channel_id", POSTS_CHANNEL_NAME,
            "Posts about CS:GO Project from the community.")
        if did:
            done.append(did)
        save_data(data)
        if old_claim != claim.id or await self._panel_missing(claim):
            config["claim_channel_id"] = old_claim if old_claim != claim.id else claim.id
            await self.post_panel(claim)
            done.append(f"posted the buttons in #{claim.name}")
        return done

    # ---- telling people ----------------------------------------------------

    async def _tell_staff(self, guild, text: str, view=None, embed=None):
        try:
            from cogs.feedback import find_staff_channel
            channel = find_staff_channel(guild) if guild is not None else None
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("social: finding the staff notifications channel", error)
            channel = None
        if channel is None:
            botlog.warning("Social rewards: no staff notifications channel, so this was only logged: " + text)
            return None
        try:
            return await channel.send(text[:1900], view=view, embed=embed,
                                      allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("social: posting in the staff notifications channel", error)
            return None

    async def _dm(self, user_id: int, text: str):
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(text)
        except Exception as error:  # noqa: BLE001  (DMs closed is normal)
            botlog.swallowed("social: messaging a player", error)

    def _posts_channel(self, guild):
        channel_id = store()["config"].get("posts_channel_id")
        return guild.get_channel(int(channel_id)) if guild is not None and channel_id else None

    # ---- claiming ----------------------------------------------------------

    async def process_claim(self, guild, member, link: str) -> str:
        """Everything from a pasted link to the reward. Returns words for the
        player."""
        uid = str(member.id)
        if uid in self._busy:
            return "Still checking your last link. Give it a few seconds."
        self._busy.add(uid)
        try:
            text = await self._process_claim(guild, member, link)
        except Exception as error:  # noqa: BLE001
            botlog.problem("social: a claim failed", error)
            text = "Something went wrong checking that. Nothing was used up, so try again in a minute."
        finally:
            self._busy.discard(uid)
        log_claim(member, link, text)
        return text

    async def _process_claim(self, guild, member, link: str) -> str:
        uid = str(member.id)
        parsed = social_check.parse_post_url(link)
        short = parsed is None and social_check.is_short_tiktok(link.strip())
        # The account in the link counts as proof only when TikTok itself
        # gave the link (following a share link); a pasted link can say anything.
        account_from_tiktok = ""
        if short:
            full = await social_check.resolve_short_link(link.strip())
            parsed = social_check.parse_post_url(full) if full else None
            account_from_tiktok = social_check.tiktok_link_account(full) if parsed else ""
        steam_id = linked_steam_id(member.id)
        today = uk_day()
        problem = claim_problem(uid, steam_id, parsed, today)
        if problem:
            if short and parsed is None and steam_id:
                return ("Couldn't open that TikTok share link just now. Try again in a minute, or paste the full "
                        "link instead (it looks like tiktok.com/@you/video/...).")
            return problem
        site, post_id, url = parsed
        ref = social_check.post_ref(site, post_id)
        handle = linked_handle(uid, site)
        if account_from_tiktok and account_from_tiktok != handle:
            return (f"That post is on the TikTok account @{account_from_tiktok}, not your linked account "
                    f"{show_handle(site, handle)}. Post from your linked account, or press **Link an account** "
                    "to change it.")

        info = await social_check.read_post(site, post_id, url)
        claim = {
            "user_id": uid, "steam_id": steam_id, "site": site, "url": link.strip()[:400], "ref": ref,
            "at": int(time.time()), "posted_at": int(info.posted_at or 0), "handle": handle,
        }
        if site == "tiktok":
            if account_from_tiktok:
                claim["link_account"] = account_from_tiktok
                claim["link_account_checked"] = True
            else:
                claim["link_account"] = social_check.tiktok_link_account(url)
        if not info.read:
            # Instagram, or a site that wouldn't show the post: staff decide.
            if info.posted_at and time.time() - info.posted_at > social_check.MAX_POST_AGE_SECONDS:
                return "That post is more than 24 hours old. Only new posts count."
            claim["state"] = "pending"
            claim["why_review"] = info.problem
            store()["claims"][ref] = claim
            store()["days"][uid] = today
            save_data(data)
            message = await self._post_for_review(guild, claim)
            if message is None:
                # Nobody would ever see it: give the day back.
                store()["claims"].pop(ref, None)
                store()["days"].pop(uid, None)
                save_data(data)
                return "The bot couldn't send your post to staff just now. Try again later."
            return ("Got it. The bot can't read this post itself, so staff will check it by eye. You'll get a "
                    "message when it's approved.")

        wrong = social_check.check_post(info, handle)
        if wrong:
            return "That post can't be used yet:\n- " + "\n- ".join(wrong) + "\nFix it (or make a new post) and claim again."
        claim["checked"] = "bot"
        claim["date_checked"] = bool(info.posted_at)
        ok, text = await self.give_reward(guild, claim)
        return text

    async def give_reward(self, guild, claim: dict) -> tuple[bool, str]:
        """The cases, the day of Supporter, the role and the repost."""
        box = store()
        uid = claim["user_id"]
        ok, answer, problem = await host_api.call("POST", "social-reward", {
            "discordId": uid, "steamId": claim["steam_id"], "ref": claim["ref"]})
        if not ok:
            if problem == "already_today":
                box["days"][uid] = uk_day()
                save_data(data)
                return False, ("You've already claimed today's reward. The next one opens at midnight UK time "
                               f"(<t:{next_uk_midnight()}:R>).")
            botlog.decision("social", f"host refused the cases for {uid}: {problem}")
            return False, (f"The cases couldn't be given just now ({problem}). Nothing was used up, so try again "
                           "in a few minutes.")
        claim["state"] = "rewarded"
        claim["cases"] = int(answer.get("given") or 0)
        claim["case_names"] = list(answer.get("cases") or [])[:CASES]
        claim["rewarded_at"] = int(time.time())
        box["claims"][claim["ref"]] = claim
        box["days"][uid] = uk_day()
        save_data(data)
        if int(answer.get("missing") or 0) > 0:
            await self._tell_staff(guild, f"Social reward for <@{uid}>: {answer.get('missing')} of {CASES} cases "
                                          "couldn't be made. Check the season reward price bands in the admin launcher.")

        await self._grant_day(guild, claim)
        try:
            from cogs import supporter_roles
            supporter_roles.request_refresh(int(uid))
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("social: asking for a role refresh", error)
        await self._repost(guild, claim)
        save_data(data)
        botlog.decision("social", f"rewarded {uid} for {claim['ref']} ({claim['cases']} cases, "
                                  f"Supporter {claim.get('web_state')})")
        return True, success_text(claim)

    # Gives the day of Supporter for an approved post.
    async def _grant_day(self, guild, claim: dict) -> bool:
        from cogs import supporter_roles
        cog = supporter_roles._cog
        if cog is None or not (supporter_roles.API_URL and supporter_roles.API_TOKEN):
            claim["web_state"] = "not_set_up"
            if "web" not in self._warned:
                self._warned.add("web")
                await self._tell_staff(guild, "Social rewards: the day of Supporter can't be given because the "
                                              "bot has no DB_API_URL / SUPPORTER_API_TOKEN. The cases still work.")
            return False
        claim["web_tries"] = int(claim.get("web_tries") or 0) + 1
        try:
            result = await cog.call("grantSocialDay", claim["steam_id"], claim["ref"])
        except supporter_roles.ApiError as error:
            claim["web_state"] = "retry"
            claim["web_problem"] = str(error).replace("supporter_roles.sql", "social_post_reward.sql")
            return False
        if isinstance(result, dict) and result.get("ok"):
            claim["web_state"] = "done"
            claim["supporter_until"] = int(result.get("expiresAt") or 0)
            return True
        if isinstance(result, dict) and result.get("error") == "already_today":
            claim["web_state"] = "already_today"
            return False
        claim["web_state"] = "retry"
        claim["web_problem"] = f"unexpected answer {result!r}"[:200]
        return False

    # Puts an approved post in the posts channel.
    async def _repost(self, guild, claim: dict):
        channel = self._posts_channel(guild)
        if channel is None:
            return None
        notes = []
        if claim.get("checked") == "staff":
            notes.append("checked by staff")
        elif not claim.get("date_checked"):
            notes.append("upload time not checked")
        note = f" ({', '.join(notes)})" if notes else ""
        text = (f"<@{claim['user_id']}> posted about CS:GO Project on {SITE_NAMES[claim['site']]}{note}:\n"
                f"{claim['url']}")
        try:
            message = await channel.send(text, view=RemoveView(self),
                                         allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("social: reposting a post", error)
            return None
        claim["message_id"] = message.id
        claim["channel_id"] = channel.id
        return message

    # Sends a post to staff when the bot could not check it by itself.
    async def _post_for_review(self, guild, claim: dict):
        embed = discord.Embed(title="Social post to check", colour=discord.Colour.blue(),
                              description=claim["url"])
        embed.add_field(name="Player", value=f"<@{claim['user_id']}>", inline=True)
        embed.add_field(name="Linked account",
                        value=f"{SITE_NAMES[claim['site']]} {show_handle(claim['site'], claim['handle'])}", inline=True)
        if claim.get("posted_at"):
            embed.add_field(name="Posted", value=f"<t:{claim['posted_at']}:R>", inline=True)
        if claim.get("link_account"):
            if claim.get("link_account_checked"):
                seen = f"@{claim['link_account']} (TikTok's own link, matches their linked account)"
            else:
                seen = f"@{claim['link_account']} (from the link they pasted, so check it)"
            embed.add_field(name="Account in the link", value=seen, inline=False)
        embed.add_field(name="Why it needs you", value=claim.get("why_review") or "The bot couldn't read it.",
                        inline=False)
        embed.add_field(name="Check", value="Posted by their linked account, starts with #ad, has #csgoproject, "
                                            "and shows CS:GO Project (gameplay or the launcher).", inline=False)
        message = await self._tell_staff(guild, f"<@{claim['user_id']}> claimed a social post reward.",
                                         view=ReviewView(self), embed=embed)
        if message is not None:
            claim["review_message_id"] = message.id
            save_data(data)
        return message

    # ---- staff ---------------------------------------------------------------

    # Staff press yes: gives the reward.
    async def review_claim(self, guild, message, moderator, approve: bool) -> str:
        ref, claim = claim_by_message(message.id)
        if claim is None:
            return "This claim isn't in the bot's records any more."
        if claim.get("state") != "pending":
            return f"Already dealt with ({claim.get('state')})."
        uid = int(claim["user_id"])
        if approve:
            claim["checked"] = "staff"
            claim["date_checked"] = True
            ok, _text = await self.give_reward(guild, claim)
            if not ok:
                return f"The reward couldn't be given: {_text}"
            outcome = f"Approved by {moderator.mention}."
            await self._dm(uid, "Your CS:GO Project social post was approved. " + success_text(claim))
        else:
            claim["state"] = "refused"
            claim["refused_by"] = str(moderator.id)
            if store()["days"].get(str(uid)) == uk_day():
                store()["days"].pop(str(uid), None)  # they can try again today with a proper post
            save_data(data)
            outcome = f"Refused by {moderator.mention}."
            await self._dm(uid, "Staff couldn't accept your CS:GO Project social post. It has to be from your "
                                "linked account, start with #ad, have #csgoproject and show CS:GO Project "
                                "(gameplay or the launcher). You can claim again with a new post.")
        try:
            await message.edit(content=f"{message.content}\n**{outcome}**", view=None)
        except discord.HTTPException as error:
            botlog.swallowed("social: updating a review message", error)
        botlog.decision("social", f"{moderator.id} {'approved' if approve else 'refused'} {ref}")
        return outcome

    async def _late_day_given(self, guild, claim: dict, moderator) -> None:
        """A day of Supporter that failed earlier has now been given."""
        uid = int(claim["user_id"])
        until = int(claim.get("supporter_until") or 0)
        until_text = f" It runs until <t:{until}:f>." if until else ""
        await self._dm(uid, "Sorry for the wait: your day of **Supporter** for your CS:GO Project post is on "
                            f"now.{until_text}")
        who = f" after {moderator.mention} pressed Try again" if moderator is not None else ""
        await self._tell_staff(guild, f"Social reward for <@{uid}>: the day of Supporter has now been "
                                      f"given{who}.")
        botlog.decision("social", f"late day of Supporter given for {claim.get('ref')}")

    # Staff try again to give the day.
    async def retry_day(self, guild, message, moderator) -> str:
        ref, claim = claim_by_message(message.id)
        if claim is None:
            return "This claim isn't in the bot's records any more."
        if claim.get("state") != "rewarded":
            return f"This claim was {claim.get('state')}, so there's no day of Supporter to give."
        if claim.get("web_state") == "done":
            return "The day of Supporter was already given."
        claim["web_tries"] = 0
        given = await self._grant_day(guild, claim)
        state = claim.get("web_state")
        if not given:
            if state == "retry":
                claim["web_state"] = "failed"
            save_data(data)
            if state == "already_today":
                return "They already got a day of Supporter today from another post, so nothing more was given."
            if state == "not_set_up":
                return "The bot has no DB_API_URL or SUPPORTER_API_TOKEN in its .env, so it can't give it."
            return "Still couldn't give it: " + plain_web_problem(claim.get("web_problem")) + "."
        claim.pop("was_failed", None)
        save_data(data)
        try:
            from cogs import supporter_roles
            supporter_roles.request_refresh(int(claim["user_id"]))
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("social: asking for a role refresh", error)
        uid = int(claim["user_id"])
        until = int(claim.get("supporter_until") or 0)
        until_text = f" It runs until <t:{until}:f>." if until else ""
        await self._dm(uid, "Sorry for the wait: your day of **Supporter** for your CS:GO Project post is on "
                            f"now.{until_text}")
        try:
            await message.edit(content=f"{message.content}\n**Given after Try again by {moderator.mention}.**",
                               view=None)
        except discord.HTTPException as error:
            botlog.swallowed("social: updating a failed day message", error)
        botlog.decision("social", f"{moderator.id} gave the late day of Supporter for {ref}")
        return "Given." + until_text

    # Staff take a claim back.
    async def remove_claim(self, guild, message, moderator) -> str:
        ref, claim = claim_by_message(message.id)
        if claim is None:
            return "This post isn't in the bot's records any more."
        if claim.get("state") == "removed":
            return "This post's reward was already removed."
        uid = claim["user_id"]
        ok, answer, problem = await host_api.call("POST", "social-reward/take-back", {
            "discordId": uid, "steamId": claim.get("steam_id", ""), "ref": ref})
        removed_cases = int(answer.get("removed") or 0) if ok else 0
        web_text = "the day of Supporter ended"
        try:
            from cogs import supporter_roles
            if supporter_roles._cog is not None and supporter_roles.API_URL:
                await supporter_roles._cog.call("revokeSocialDay", claim.get("steam_id", ""), ref)
                supporter_roles.request_refresh(int(uid))
            else:
                web_text = "the day of Supporter could NOT be ended (the bot has no DB_API_URL)"
        except Exception as error:  # noqa: BLE001
            web_text = f"the day of Supporter could NOT be ended ({error})"
        box = store()
        strikes = strikes_of(uid) + 1
        box["strikes"][uid] = strikes
        claim["state"] = "removed"
        claim["removed_by"] = str(moderator.id)
        claim["removed_at"] = int(time.time())
        save_data(data)
        case_text = (f"{removed_cases} of {claim.get('cases', 0)} cases taken back" if ok
                     else f"the cases could NOT be taken back ({problem})")
        stopped = " They can't claim any more." if strikes >= STRIKES_TO_STOP else ""
        try:
            await message.edit(content=f"~~{message.content}~~\n**Removed by {moderator.mention}.** "
                                       f"Strike {strikes} of {STRIKES_TO_STOP}.", view=None,
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.swallowed("social: updating a removed repost", error)
        await self._dm(int(uid), f"Staff removed the reward for your CS:GO Project post. Posts have to show "
                                 f"CS:GO Project (gameplay or the launcher). That's strike {strikes} of "
                                 f"{STRIKES_TO_STOP}.{stopped}")
        botlog.decision("social", f"{moderator.id} removed {ref} from {uid}: {case_text}; {web_text}; strike {strikes}")
        return f"Removed: {case_text}, {web_text}. Strike {strikes} of {STRIKES_TO_STOP}.{stopped}"

    # ---- background ----------------------------------------------------------

    # Runs every few minutes: tries again what could not be given.
    @tasks.loop(minutes=2)
    async def retry_loop(self):
        guild = self.bot.guilds[0] if self.bot.guilds else None
        changed = False
        for ref, claim in list(store()["claims"].items()):
            if claim.get("state") != "rewarded" or claim.get("web_state") != "retry":
                continue
            if int(claim.get("web_tries") or 0) >= WEB_TRIES:
                claim["web_state"] = "failed"
                claim.pop("was_failed", None)
                changed = True
                message = await self._tell_staff(
                    guild, f"Social reward for <@{claim['user_id']}>: the day of Supporter still couldn't be "
                           f"given ({plain_web_problem(claim.get('web_problem'))}). The cases were given.",
                    view=RetryDayView(self))
                if message is not None:
                    claim["fail_message_id"] = message.id
                continue
            if await self._grant_day(guild, claim):
                from cogs import supporter_roles
                supporter_roles.request_refresh(int(claim["user_id"]))
                if claim.pop("was_failed", False):
                    await self._late_day_given(guild, claim, None)
            changed = True
        if prune_claims():
            changed = True
        if changed:
            save_data(data)

    @retry_loop.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()

    # ---- commands ------------------------------------------------------------

    # Command: makes the channels and buttons.
    @social_group.command(name="setup", description="Staff: set up post rewards")
    @app_commands.describe(claim="Claim channel", posts="Reposts channel")
    @staff_check()
    async def setup_cmd(self, interaction: discord.Interaction, claim: discord.TextChannel = None,
                        posts: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        config = store()["config"]
        try:
            if claim is None and posts is None:
                await self.ensure_channels(interaction.guild)
                claim = interaction.guild.get_channel(int(config.get("claim_channel_id") or 0))
                posts = interaction.guild.get_channel(int(config.get("posts_channel_id") or 0))
                await self.post_panel(claim)
            else:
                if posts is not None:
                    config["posts_channel_id"] = posts.id
                if claim is not None:
                    await self.post_panel(claim)
                claim = claim or interaction.guild.get_channel(int(config.get("claim_channel_id") or 0))
                posts = posts or interaction.guild.get_channel(int(config.get("posts_channel_id") or 0))
                save_data(data)
        except discord.HTTPException as error:
            await interaction.followup.send(
                "I couldn't do that. I need Manage Channels, Manage Roles and to be able to post there. "
                f"Discord said: `{error}`", ephemeral=True)
            return
        where = claim.mention if claim is not None else "the claim channel"
        to = posts.mention if posts is not None else "the posts channel"
        await interaction.followup.send(f"Done. The buttons are in {where} and claimed posts go to {to}.",
                                        ephemeral=True)

    @social_group.command(name="unlink", description="Staff: free a linked account")
    @app_commands.describe(member="Member", site="tiktok, youtube, x or instagram")
    @staff_check()
    async def unlink_cmd(self, interaction: discord.Interaction, member: discord.Member, site: str):
        site = site.strip().lower()
        if site not in SITES:
            text = "Site must be tiktok, youtube, x or instagram."
        elif unlink_account(member.id, site):
            text = f"Unlinked {member.mention}'s {SITE_NAMES[site]} account."
        else:
            text = f"{member.mention} has no {SITE_NAMES[site]} account linked."
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @social_group.command(name="strikes", description="Staff: see/set strikes")
    @app_commands.describe(member="Member", number="New count")
    @staff_check()
    async def strikes_cmd(self, interaction: discord.Interaction, member: discord.Member,
                          number: app_commands.Range[int, 0, 10] = None):
        if number is not None:
            store()["strikes"][str(member.id)] = number
            save_data(data)
        await interaction.response.send_message(
            f"{member.mention}: {strikes_of(member.id)} of {STRIKES_TO_STOP} strikes.\n" + status_text(member.id),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup_cog(bot: commands.Bot):
    store()
    cog = SocialRewards(bot)
    await bot.add_cog(cog)
    for command in social_group.walk_commands():
        command.binding = cog
