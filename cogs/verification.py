"""
Join verification: anyone can join the server, nobody sees it until the bot
has checked them.

WHY. The server used Discord's "Apply to Join", which means an admin reads
every application and checks every player's rank, hours and bans by hand. This
cog does that checking automatically, so the server can be open to everyone
(a public invite now, Discoverable once Discord allows it) while the channels
stay locked until a player passes.

THE FLOW
  1. A new member can only see the verify channel. It holds a panel with a
     "Start verification" button (posted with /cs verify panel).
  2. The button opens a short form: Steam profile link, FACEIT name, how they
     found us, and what they hope to see.
  3. The bot checks them (cogs/verify_sources.py): Steam, our rank helper
     (Valve), FACEIT, Leetify and CSTracker's suspected cheater score
     (through csst.at's official API, 22 Nov 2026), all at once.
  4. One of four things happens:
       approve  - verified role given, invite code DM'd from the launcher
                  backend (if INVITE_API_URL is set).
       fix      - something the player can fix themselves (private Steam
                  profile or hidden game details). No cooldown; they fix it
                  and press the button again.
       deny     - a rule is broken (low rank, under 100 hours, several bans,
                  a VAC live flag). They are told why and can re-apply after
                  the cooldown (default 24 hours).
       review   - an admin has to decide (trust rating 75% or below, one ban,
                  rank data missing, Steam account already used, and so on).
                  The player gets the "awaiting review" role and is told an
                  admin has been notified. The review channel gets a full
                  report with Approve, Deny and Recheck buttons, and the
                  reviewer role is pinged. The player gets a DM with the
                  decision.

THE LAUNCHER GATE. The Steam account a player applies with is stored with
their approval. The launcher backend asks the bot, when a player signs up with
Steam, whether that exact Steam account was approved:

    GET /v1/verify/status?steamId=7656119...
    Authorization: Bearer <VERIFY_API_TOKEN>
    -> 200 {"ok": true, "approved": true,  "status": "approved", "discordId": "123..."}
    -> 200 {"ok": true, "approved": false, "status": "review" | "denied" | "fix" | "not_applied"}

So applying with a borrowed high-rank account gets you into the Discord but
not into the game, because the launcher account must be the same Steam
account. The password is VERIFY_API_TOKEN from .env if set; otherwise the bot
makes one itself and keeps it in data.json (/cs verify apitoken shows it).

INVITE CODES. If INVITE_API_URL is set (the launcher backend's
/v1/invites/for-player), approval POSTs
    {"steamId": "...", "discordId": "...", "discordName": "..."}
with "Authorization: Bearer <INVITE_API_TOKEN>" and expects back
    {"code": "..."}  (or {"inviteCode": "..."})  -> DM'd to the player; the
        backend ties the code to that Steam account, so it works for nobody else
    {"alreadyPlayer": true}  -> they already have a launcher account; the
        player is told to just sign in and no code is made
Whenever the bot can't get a code (not set up, backend down, refused), staff
get a note in the review channel naming the player and their Steam account.
/cs verify codes lists everyone still waiting for one, and /cs verify sendcode
tries again for one member.

WHERE EACH PART IS (19 Dec 2026, one file per feature). This file is the main
flow: applying, the automatic decision, the review queue, approve, deny and
recheck. The Verification cog at the bottom is put together from these, and
the bot will not start if one of them is missing:
  verify_common.py    settings, records, wording and small helpers
  verify_sources.py   asking Steam, FACEIT and the others, and the rules
  verify_report.py    the report card staff see
  verify_forms.py     the join form and the panel and review buttons
  verify_results.py   DMs, private result threads, Show my result
  verify_invites.py   invite codes from the launcher backend
  verify_recheck.py   re-checking turned-down players, our own Steam account
  verify_commands.py  the everyday /cs verify commands
  verify_setup.py     autosetup, unlock, public, apitoken, grandfather
  verify_api.py       GET /v1/verify/status for the launcher backend
"""
from __future__ import annotations

import asyncio
import time

import aiohttp
import discord
from discord.ext import commands

import botlog
from storage import data, save_data, get_player
from webapp import get_app
from cogs.profiles import resolve_steam_input, steam64_for
from cogs import verify_sources as vs
from cogs.verify_common import (
    COLOUR, INVITE_WORD, OUTCOME_WORD, _in_background, bullet, clean_faceit, clip,
    find_other_user_with_steam, records, thresholds, vconf, verify_group,
)
from cogs.verify_report import evidence_embed
from cogs.verify_forms import PanelView, ReviewView
from cogs.verify_results import HOW_WORDS, ResultDelivery, ResultView
from cogs.verify_invites import InviteCodes, invite_lines, invite_state, needs_code_note
from cogs.verify_recheck import OWN_ACCOUNT_TEXT, OwedChecks, RecheckDenied, is_our_own_account
from cogs.verify_api import api_token, handle_status
from cogs import verify_web
# The order of these two sets the order of the /cs verify commands.
from cogs.verify_commands import StaffCommands
from cogs.verify_setup import ServerSetup

# Stops one person spamming the form (each submission hits four websites).
SUBMIT_COOLDOWN_SECONDS = 120


# When CSTracker or CrossBan does not answer, it is asked again after these
# waits, about three and a half minutes in all (20 Dec 2026).
ASK_AGAIN_SECONDS = (20, 60, 120)


def application_state(uid: str) -> tuple:
    """Changes when anybody decides on, or starts, this application."""
    rec = records().get(uid) or {}
    return rec.get("status"), rec.get("decided_at"), rec.get("decided_by"), rec.get("submitted_at"), rec.get("steam_id")


# ---------------------------------------------------------------------------
# The cog
# ---------------------------------------------------------------------------

def friend_step(ev, lead: str) -> str:
    """29 Sep 2026: anyone who isn't approved straight away, and whose Premier
    rating our rank helper couldn't see, is told to add its Steam account. It
    lets the helper see their rating, so a re-check can pass without a mod."""
    if ev is None or ev.source_ok(vs.VALVE_SOURCE) or not vs.RANK_HELPER_URL or not thresholds().rank_on:
        return ""
    return (f"\n\n**{lead}:** add our Steam account as a friend: {vs.RANK_HELPER_PROFILE}\n"
            "Steam only shows your Premier rating to friends. It accepts straight away and "
            "removes you again after the check.")


# The part that checks new members before they get in. Its pieces are in the
# verify_ files.
class Verification(StaffCommands, ServerSetup, ResultDelivery, InviteCodes, RecheckDenied, OwedChecks, commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._http: aiohttp.ClientSession | None = None

    async def cog_load(self):
        self.bot.add_view(PanelView(self))
        self.bot.add_view(ReviewView(self))
        self.bot.add_view(verify_web.WebReviewView(self))
        self.bot.add_view(ResultView(self))
        self.tidy_results.start()
        self.owed_checks.start()
        # 28 Sep 2026: the trust rating became a hint. A server that still has
        # the old "no trust rating -> manual review" setting is switched over
        # once; /cs verify settings can turn it back on.
        c = vconf()
        if not c.get("trust_hint_since"):
            c["review_unknown_trust"] = False
            c["trust_hint_since"] = "2026-09-28"
            save_data(data)

    async def cog_unload(self):
        self.tidy_results.cancel()
        self.owed_checks.cancel()
        if self._http and not self._http.closed:
            await self._http.close()

    # ---- gatekeeping for the button ----------------------------------------

    # Says why a member can't apply now, or nothing when they can.
    def why_cannot_apply(self, member) -> str | None:
        c = vconf()
        if not c.get("verified_role_id") or not c.get("review_channel_id"):
            return "Verification isn't set up yet. Please ask a staff member."
        if any(r.id == c["verified_role_id"] for r in getattr(member, "roles", [])):
            return "You're already verified."
        rec = records().get(str(member.id))
        if not rec:
            return None
        now = time.time()
        if rec.get("status") == "checking" and now - rec.get("submitted_at", 0) < 300:
            return "Your application is being checked right now. Please wait a moment."
        if rec.get("status") == "review":
            return "Your application is waiting for an admin. You'll get a DM as soon as it's decided."
        if rec.get("status") == "denied" and rec.get("reapply_after", 0) > now:
            return f"You can apply again <t:{int(rec['reapply_after'])}:R>. If you think we got it wrong, open a ticket."
        # 29 Sep 2026: after a "fix" (such as adding our Steam account as a
        # friend) the player only waits 30 seconds, not two minutes.
        wait = 30 if rec.get("status") == "fix" else SUBMIT_COOLDOWN_SECONDS
        if now - rec.get("submitted_at", 0) < wait:
            return f"Please wait <t:{int(rec['submitted_at'] + wait)}:R> before trying again."
        return None

    # ---- the automatic check ---------------------------------------------------

    # Starts one application. Only one at a time for each member.
    async def process_application(self, interaction: discord.Interaction, answers: dict):
        member = interaction.user
        uid = str(member.id)
        await interaction.response.defer(ephemeral=True, thinking=True)

        # 7 Oct 2026: ONE CHECK AT A TIME PER MEMBER. The rules for who may
        # apply (already verified, waiting on a review, denied and still
        # waiting, applied a moment ago) were only looked at when the button
        # was pressed, not when the form came back. Pressing the button twice
        # gave two forms, and sending both ran two checks side by side: two
        # reports and two pings in the review channel, and in the worst case
        # two approvals. The form is now checked against the same rules, and
        # a member whose check is running cannot start another.
        busy = self.__dict__.setdefault("_applying", set())
        blocked = ("Your application is being checked right now. Please wait a moment."
                   if uid in busy else self.why_cannot_apply(member))
        if blocked:
            botlog.decision("verification", f"did not start a check for {botlog.who(member)}: {blocked}")
            await interaction.followup.send(blocked, ephemeral=True)
            return
        busy.add(uid)
        try:
            await self._process_application_now(interaction, answers, member, uid)
        finally:
            busy.discard(uid)

    # Checks one application: asks every source, then says yes, no, or a person
    # has to look.
    async def _process_application_now(self, interaction: discord.Interaction, answers: dict, member, uid: str):
        steam_id, _ = await resolve_steam_input(answers["steam"])
        if not steam_id:
            await interaction.followup.send(
                "I couldn't read that Steam link. Open your Steam profile in a browser and "
                "paste the full address, for example `https://steamcommunity.com/id/yourname` "
                "or `https://steamcommunity.com/profiles/7656119...`.",
                ephemeral=True,
            )
            return

        if await is_our_own_account(steam_id, answers["steam"]):
            # If they already applied with their own account (and were then
            # told to add ours as a friend), that account is the one checked.
            earlier = (records().get(uid) or {}).get("steam_id")
            if earlier and not await is_our_own_account(earlier):
                botlog.decision(
                    "verification",
                    f"{botlog.who(member)} pasted our own Steam account into the form; "
                    f"checking the account they applied with before ({earlier})",
                )
                steam_id = earlier
                answers["steam"] = f"https://steamcommunity.com/profiles/{earlier}"
            else:
                # Nothing is saved and there is no wait: they can go again at once.
                botlog.decision(
                    "verification",
                    f"{botlog.who(member)} pasted our own Steam account into the form; asked for their own link",
                )
                await interaction.followup.send(OWN_ACCOUNT_TEXT, ephemeral=True)
                return

        rec = records().setdefault(uid, {})
        rec.update({
            "status": "checking",
            "steam_id": steam_id,
            "answers": answers,
            "submitted_at": time.time(),
        })
        save_data(data)
        _in_background(self.tell_host_state(steam_id, member, "checking"))

        state = application_state(uid)

        async def still_asking():
            await interaction.followup.send(
                "One of the websites I check isn't answering, so I'm asking it again for a few minutes. "
                "You don't need to do anything.", ephemeral=True)

        try:
            ev, decision = await self.run_checks(uid, steam_id, answers, tell=still_asking)
            if application_state(uid) != state:
                # Staff decided (or cleared it) while the checks ran: theirs stands.
                await interaction.followup.send(
                    "A staff member dealt with your application while I was checking it.", ephemeral=True)
                return
            rec["steam_name"] = ev.steam_name
            text = await self.apply_outcome(interaction.guild, member, rec, ev, decision, player_watching=True)
            if ev.unanswered() and (records().get(uid) or {}).get("status") == "approved":
                _in_background(self.let_in_unchecked(interaction.guild, uid, ev.unanswered()))
        except Exception as error:
            botlog.problem(f"Verification broke for {botlog.who(member)}, Steam {steam_id}", error)
            # 1 Oct 2026: a check that broke part-way used to tell only the
            # player. Staff are told too, with what the record says now, so
            # nobody is left holding a role and no code without anyone knowing.
            await self._staff_note(
                interaction.guild,
                f"\u26A0\uFE0F **Verification broke** for {member.mention} (`{member.id}`, Steam `{steam_id}`): "
                f"`{error!r}`. Their application now says **{rec.get('status')}**. "
                "Run `/cs verify recheck` for them, and `/cs verify sendcode` if they were approved.",
            )
            raise
        await interaction.followup.send(text, ephemeral=True)

    async def run_checks(self, uid: str, steam_id: str, answers: dict, *, tell=None):
        """CSTracker and CrossBan are asked again for a few minutes when they
        don't answer. tell: called once before the first wait."""
        th = thresholds()
        # 17 Oct 2026: CrossBan is looked up at the same time as the rest, by
        # their Discord account and the Steam account they applied with.
        # 13 Dec 2026: FastCup is only asked when they gave a profile link.
        fastcup_id = vs.fastcup_profile_id(answers.get("fastcup"))
        extra = {"fastcup_id": fastcup_id} if fastcup_id else {}
        # 22 Dec 2026: a website applicant (uid "web:<steam id>") has no Discord account to look up.
        discord_id = None if verify_web.is_web(uid) else uid
        ev, crossban = await asyncio.gather(
            vs.gather_evidence(steam_id, th, **extra), vs.crossban_part(steam_id, discord_id))
        vs._merge_part(ev, crossban)
        unreadable = vs.fastcup_link_unreadable(answers.get("fastcup"))
        if unreadable and not ev.sources.get(vs.FASTCUP_SOURCE):
            # 22 Dec 2026 review: a FastCup link we can't read goes to a mod.
            ev.sources[vs.FASTCUP_SOURCE] = f"error (the bot could not read what they typed: {unreadable})"
        linked = (data["players"].get(uid) or {}).get("steam_id")
        # Review 23 Dec 2026: a website applicant proved the Steam account through
        # Steam itself, so a Discord application that only typed the link can't
        # hold them up. The other way round still counts.
        other = None if verify_web.is_web(uid) else find_other_user_with_steam(steam_id, uid)

        def decide():
            return vs.decide(
                ev,
                th,
                duplicate_of=(None if not other else
                              "an application on the website" if verify_web.is_web(other) else f"<@{other}>"),
                launcher_steam_mismatch=linked if linked and linked != steam_id else None,
                typed_faceit=clean_faceit(answers.get("faceit", "")),
            )

        decision = decide()
        for wait in ASK_AGAIN_SECONDS:
            # A denial or something to fix stands whatever the site would say.
            if decision.outcome in ("deny", "fix") or not vs.worth_asking_again(ev):
                break
            if tell is not None:
                await tell()
                tell = None
            await asyncio.sleep(wait)
            await vs.ask_again(ev, discord_id)
            decision = decide()
        return ev, decision

    async def apply_outcome(self, guild, member, rec, ev, decision, player_watching: bool = False) -> str:
        """Act on an automatic decision. Returns the text shown to the player.
        player_watching: the player is looking at the reply (their own form),
        rather than a staff recheck."""
        rec["evidence"] = ev.to_dict()
        rec["reasons"] = decision.reasons()
        rec["passed"] = decision.passed
        botlog.decision(
            "verification",
            f"automatic result for {botlog.who(member)}, Steam {getattr(ev, 'steam_id', '?')}: "
            f"{OUTCOME_WORD.get(decision.outcome, decision.outcome)}. Reasons: "
            + clip("; ".join(str(r) for r in decision.reasons()) or "none given", 800),
        )
        # The staff log goes out alongside; the player's answer does not wait.
        _in_background(self.log(guild, member, ev, decision, rec.get("answers")))

        if decision.outcome == "approve":
            return await self.approve(guild, str(member.id), "automatic", player_watching=player_watching)

        if decision.outcome == "deny":
            await self.deny(guild, str(member.id), decision.deny, "automatic", notify=False)
            rec = records()[str(member.id)]
            _in_background(self.tell_host_state(ev.steam_id, member, "denied", rec.get("reapply_after") or 0))
            return (
                "Sorry, your application wasn't accepted:\n"
                f"{bullet(decision.deny)}\n\n"
                f"You can apply again <t:{int(rec['reapply_after'])}:R>. "
                "If you think we got something wrong, open a ticket."
                + friend_step(ev, "Before you apply again")
            )

        if decision.outcome == "fix":
            rec.update({"status": "fix", "decided_at": time.time(), "decided_by": "automatic"})
            save_data(data)
            _in_background(self.tell_host_state(ev.steam_id, member, "fix"))
            return (
                "Nearly there. One thing to sort out first:\n"
                f"{bullet(decision.fix)}\n\n"
                "Steam can take a few minutes to update. Once it has, press **Start verification** again."
            )

        # Manual review
        rec.update({"status": "review", "decided_at": None, "decided_by": None})
        save_data(data)
        _in_background(self.tell_host_state(ev.steam_id, member, "staff"))
        await self._set_role(member, vconf().get("awaiting_role_id"), add=True)
        await self.post_review(guild, member, ev, decision, rec)
        return (
            "Thanks! Your application needs a quick check by an admin, and they've been "
            "notified. You'll get a DM from me as soon as it's decided, so please allow "
            "DMs from server members for now."
            + friend_step(ev, "While you wait")
        )

    # ---- manual review queue -----------------------------------------------

    # Sends the report to the staff channel.
    async def post_review(self, guild, member, ev, decision, rec):
        channel = guild.get_channel(vconf().get("review_channel_id") or 0)
        if channel is None:
            return
        embed = evidence_embed(ev, decision, rec.get("answers"), f"Manual review: {member}")
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Discord ID {member.id}")
        rid = vconf().get("reviewer_role_id") or data["config"].get("staff_role_id")
        ping = f"<@&{rid}> " if rid else ""
        try:
            msg = await channel.send(
                content=f"{ping}{member.mention} is waiting for a manual review.",
                embed=embed,
                view=ReviewView(self),
                allowed_mentions=discord.AllowedMentions(roles=True, users=False),
            )
        except discord.HTTPException as error:
            # 10 Nov 2026 sweep: when Discord refused the full report (it
            # allows 6,000 characters in one card, and a CrossBan applicant's
            # report can pass that) the review used to vanish without a word:
            # the player waited for a review no member of staff ever saw. Now
            # it is logged and a short card with the same buttons goes up.
            botlog.problem(f"Verification: the full review report for {botlog.who(member)} was refused; "
                           "posting a short one instead", error)
            short = discord.Embed(title=clip(f"Manual review: {member}", 256), colour=COLOUR["review"])
            short.description = (f"**Automatic result: {OUTCOME_WORD[decision.outcome]}**\n"
                                 "The full report was too long for Discord. Use the links or Recheck.")
            short.add_field(name="Why", value=clip(bullet(decision.deny + decision.fix + decision.review)),
                            inline=False)
            short.add_field(name="Links", inline=False,
                            value=" | ".join(f"[{k}]({v})" for k, v in vs.links_for(ev.steam_id).items()))
            short.set_footer(text=f"Discord ID {member.id}")
            try:
                msg = await channel.send(
                    content=f"{ping}{member.mention} is waiting for a manual review.",
                    embed=short,
                    view=ReviewView(self),
                    allowed_mentions=discord.AllowedMentions(roles=True, users=False),
                )
            except discord.HTTPException as error2:
                botlog.problem(f"Verification: the review for {botlog.who(member)} could not be posted at all", error2)
                return
        old = rec.get("review_message_id")
        if old:
            data["verification"]["review_messages"].pop(str(old), None)
        rec["review_message_id"] = msg.id
        data["verification"]["review_messages"][str(msg.id)] = str(member.id)
        save_data(data)

    async def close_review(self, guild, rec, outcome: str, by) -> None:
        """Grey out the buttons on the review message and say who decided."""
        mid = rec.get("review_message_id")
        channel = guild.get_channel(vconf().get("review_channel_id") or 0)
        if not mid or channel is None:
            return
        data["verification"]["review_messages"].pop(str(mid), None)
        try:
            msg = await channel.fetch_message(mid)
        except discord.HTTPException:
            return
        embed = msg.embeds[0] if msg.embeds else discord.Embed()
        embed.colour = COLOUR["approve"] if outcome == "approved" else COLOUR["deny"]
        who = by if isinstance(by, str) else by.display_name
        embed.set_footer(text=f"{outcome.capitalize()} by {who}")
        try:
            await msg.edit(content=msg.content.replace("is waiting for", "had"), embed=embed, view=None)
        except discord.HTTPException as error:
            botlog.swallowed("verification.close_review", error)

    # ---- decisions --------------------------------------------------------------

    async def approve(self, guild, uid: str, by, player_watching: bool = False) -> str:
        # 7 Oct 2026: two reviewers pressing Approve together (or Approve on
        # someone already approved) used to run the whole approval twice: two
        # invite codes asked for and two DMs. One approval at a time per
        # member, and a member who is already approved and holds Verified is
        # left as they are (/cs verify sendcode re-sends a code).
        if verify_web.is_web(uid):
            return await verify_web.approve(self, guild, verify_web.steam_of(uid), by)
        busy = self.__dict__.setdefault("_approving", set())
        if uid in busy:
            return "Someone else is approving them right now."
        busy.add(uid)
        try:
            return await self._approve_now(guild, uid, by, player_watching)
        finally:
            busy.discard(uid)

    # Lets a member in: saves the Steam link, gives the role and sends the code.
    async def _approve_now(self, guild, uid: str, by, player_watching: bool = False) -> str:
        rec = records().setdefault(uid, {})
        member = guild.get_member(int(uid))
        if member is None:
            botlog.decision("verification", f"could not approve {uid}: they have left the server")
            return "They've left the server, so there's nobody to approve."
        verified_id = vconf().get("verified_role_id")
        if (not isinstance(by, str) and rec.get("status") == "approved" and verified_id
                and any(r.id == verified_id for r in getattr(member, "roles", []))):
            await self.close_review(guild, rec, "approved", by)
            rec["review_message_id"] = None
            save_data(data)
            return (f"{member.mention} is already approved and has Verified, so nothing was changed. "
                    "Use `/cs verify sendcode` if they still need their invite code.")
        botlog.decision(
            "verification",
            f"approving {botlog.who(member)} ({'automatic' if isinstance(by, str) else 'by hand, by ' + botlog.who(by)})",
        )
        await self._set_role(member, vconf().get("verified_role_id"), add=True)
        await self._set_role(member, vconf().get("awaiting_role_id"), add=False)

        steam_id = rec.get("steam_id")
        if steam_id:
            player = get_player(member.id)
            if not player.get("steam_id"):
                # 11 Nov 2026 (the owner): the link is saved as their Steam64
                # id, which never changes, never as a profile link or custom
                # name. If it cannot be worked out, no link is saved and the
                # verification log says so.
                link_id = await steam64_for(steam_id)
                if link_id:
                    player["steam_id"] = link_id
                    player["steam_name"] = rec.get("steam_name")
                    # Typed into the join form, not proven: no supporter role
                    # and no nickname from this link (cogs/supporter_roles.py,
                    # cogs/profiles.py). Only Connect Discord in the launcher
                    # proves it.
                    player["steam_link_verified"] = False
                else:
                    botlog.decision("verification", f"approved {botlog.who(member)} but their Steam account "
                                    f"{steam_id!r} could not be turned into a Steam64 id, so no Steam link was saved")
                    await self._log_line(guild, f"Note: {member.mention} was approved, but the Steam account they "
                                         f"gave (`{steam_id}`) could not be turned into a Steam64 id, so no Steam "
                                         "link was saved for them. They can link with Connect Discord in the launcher.")

        rec.update({
            "status": "approved",
            "decided_at": time.time(),
            "decided_by": by if isinstance(by, str) else str(by.id),
            "reapply_after": None,
        })
        save_data(data)
        if not isinstance(by, str):
            await self.close_review(guild, rec, "approved", by)

        invite = await self.fetch_invite(member, rec) if steam_id else {"error": "no Steam account on file"}
        lines = ["You're verified. Welcome to **CS:GO Project**!"]
        lines += invite_lines(invite, rec, steam_id)
        rec["invite"] = invite_state(invite)
        save_data(data)
        if rec["invite"] == "needed":
            await self._staff_note(guild, needs_code_note(member, rec, invite.get("error", "")))
        text = "\n".join(lines)

        if by == "automatic" and player_watching:
            # They're looking at the private reply, and a copy to keep goes
            # out alongside it (a DM, or a private thread if DMs are closed).
            _in_background(self.notify(member, text, COLOUR["approve"], seen=True))
            return text + "\n\nI'm also sending you a copy to keep, so you don't lose your code."
        if by == "automatic":
            # A staff recheck that now passes: the player isn't watching.
            _in_background(self.notify(member, text, COLOUR["approve"]))
            return text
        how = await self.notify(member, text, COLOUR["approve"])
        await self._log_line(
            guild,
            f"\u2705 {self._who(member)} was **approved by hand** by {by.mention}. "
            f"Steam: {rec.get('steam_name') or '?'} (`{steam_id or 'none on file'}`). "
            f"Invite code: {INVITE_WORD[rec['invite']]}.",
        )
        return f"Approved {member.mention}." + (f" They were told {HOW_WORDS[how]}." if how != "dm" else "")

    # Refuses a member and tells them why.
    async def deny(self, guild, uid: str, reasons: list, by, notify: bool = True) -> str:
        if verify_web.is_web(uid):
            return await verify_web.deny(self, guild, verify_web.steam_of(uid), reasons, by)
        rec = records().setdefault(uid, {})
        hours = int(vconf().get("reapply_hours", 24))
        rec.update({
            "status": "denied",
            "decided_at": time.time(),
            "decided_by": by if isinstance(by, str) else str(by.id),
            "reasons": reasons,
            "reapply_after": time.time() + hours * 3600,
        })
        save_data(data)
        botlog.decision(
            "verification",
            f"denied {uid} ({'automatic' if isinstance(by, str) else 'by hand, by ' + botlog.who(by)}): "
            + clip("; ".join(str(r) for r in reasons), 800),
        )
        member = guild.get_member(int(uid))
        took_verified = False
        if member is not None:
            await self._set_role(member, vconf().get("awaiting_role_id"), add=False)
            # 7 Oct 2026: denying someone who was already verified (by hand,
            # or a recheck that now fails) set their application to denied, so
            # the launcher refused them, but left the Verified role on, so
            # they kept every channel while staff thought they were out.
            took_verified = await self._set_role(member, vconf().get("verified_role_id"), add=False)
        if not isinstance(by, str):
            await self.close_review(guild, rec, "denied", by)
            await self._log_line(
                guild,
                f"\u274C {self._who(member) if member else f'<@{uid}>'} was **denied by hand** by {by.mention}: "
                + clip("; ".join(str(r) for r in reasons), 600)
                + (" Their Verified role was taken away." if took_verified else ""),
            )
        how = "dm"
        if notify and member is not None:
            how = await self.notify(
                member,
                "Sorry, your CS:GO Project application wasn't accepted:\n"
                f"{bullet(reasons)}\n\nYou can apply again <t:{int(rec['reapply_after'])}:R>.",
                COLOUR["deny"],
            )
        told = f" They were told {HOW_WORDS[how]}." if how != "dm" else ""
        if member and took_verified:
            return f"Denied <@{uid}>. They were verified before, so their Verified role has been taken away.{told}"
        return f"Denied <@{uid}>.{told}" if member else f"Denied {uid} (they're no longer in the server)."

    async def recheck(self, guild, uid: str) -> str:
        if verify_web.is_web(uid):
            return await verify_web.recheck(self, guild, verify_web.steam_of(uid))
        # 20 Dec 2026: a check can now take some minutes, so only one at a time.
        busy = self.__dict__.setdefault("_applying", set())
        if uid in busy:
            return "They're being checked right now. Try again in a few minutes."
        busy.add(uid)
        try:
            return await self._recheck_now(guild, uid)
        finally:
            busy.discard(uid)

    # Checks a member again with fresh answers.
    async def _recheck_now(self, guild, uid: str) -> str:
        rec = records().get(uid)
        if not rec or not rec.get("steam_id"):
            return "There's no application on file for them."
        member = guild.get_member(int(uid))
        if member is None:
            return "They've left the server."
        if await is_our_own_account(rec["steam_id"], (rec.get("answers") or {}).get("steam", "")):
            await self.reopen_wrong_account(guild, member, rec)
            return ("Their application had our bot's Steam account in it instead of their own. "
                    "I've cleared it and asked them to apply again with their own Steam link.")
        state = application_state(uid)
        ev, decision = await self.run_checks(uid, rec["steam_id"], rec.get("answers") or {})
        if application_state(uid) != state:
            return "Somebody dealt with their application while I was checking it, so I changed nothing."
        silent = vs.cannot_tell(ev, rec)
        if decision.outcome != "deny" and silent:
            # Whatever held them up before may be what this site knows.
            return (f"{silent} did not answer, so I changed nothing: "
                    f"their application still says **{rec.get('status')}**. Try again later.")
        rec.pop("owed_found", None)
        if rec.pop("owed_checks", None):
            _in_background(self.note_result(guild, uid, "checked again by staff"))
        rec["steam_name"] = ev.steam_name
        old_review = rec.get("review_message_id")
        if decision.outcome == "review" and old_review:
            # Still needs a person: refresh the existing report instead of
            # posting a second one and pinging reviewers again.
            rec["evidence"] = ev.to_dict()
            rec["reasons"] = decision.reasons()
            save_data(data)
            channel = guild.get_channel(vconf().get("review_channel_id") or 0)
            if channel:
                try:
                    msg = await channel.fetch_message(old_review)
                    embed = evidence_embed(ev, decision, rec.get("answers"), f"Manual review: {member}")
                    embed.set_footer(text=f"Discord ID {member.id} - rechecked")
                    await msg.edit(embed=embed)
                except discord.HTTPException as error:
                    botlog.swallowed("verification.recheck", error)
            return "Rechecked. It still needs a manual decision, and the report has been updated."
        if old_review:
            await self.close_review(guild, rec, "rechecked", "automatic recheck")
            rec["review_message_id"] = None
        # 7 Oct 2026: a recheck of someone who is already verified. If it no
        # longer passes, their application stops being "approved" (so the
        # launcher refuses them) but they used to keep the Verified role.
        verified_id = vconf().get("verified_role_id")
        was_verified = bool(verified_id) and any(r.id == verified_id for r in getattr(member, "roles", []))
        text = await self.apply_outcome(guild, member, rec, ev, decision)
        if decision.outcome in ("deny", "fix"):
            await self.notify(member, text, COLOUR[decision.outcome])
        note = ""
        if was_verified and decision.outcome == "fix":
            # deny() has already taken the role in the "deny" case.
            await self._set_role(member, verified_id, add=False)
        if was_verified and decision.outcome in ("deny", "fix"):
            note = " They were verified before, so their Verified role has been taken away."
        elif was_verified and decision.outcome == "review":
            note = (" They keep Verified in Discord for now, but the launcher will not let them in until "
                    "you approve or deny them on the report.")
        return f"Rechecked. Result: {OUTCOME_WORD[decision.outcome]}.{note}"

    @staticmethod
    def trim_old_records(now: float | None = None) -> int:
        """7 Oct 2026: every application kept its whole report (everything
        each website said, and the list of checks passed) for ever, and
        data.json is written out in full on every save. Staff read the report
        in the review and log channels, and nothing in the bot reads the
        stored copy back, so it is dropped once a decision is 30 days old.
        What staff commands use stays: the status, the Steam account, the
        answers typed in the form, the reasons, who decided and the invite
        state. Returns how many records were trimmed."""
        now = now or time.time()
        trimmed = 0
        for rec in records().values():
            decided = rec.get("decided_at") or 0
            if rec.get("status") in ("approved", "denied") and decided and now - decided > 30 * 86400:
                if rec.pop("evidence", None) is not None or rec.pop("passed", None) is not None:
                    rec.pop("passed", None)
                    trimmed += 1
        if trimmed:
            save_data(data)
            botlog.event(f"Verification: dropped the stored report of {trimmed} application(s) decided over 30 days ago.")
        return trimmed

    @commands.Cog.listener()
    async def on_ready(self):
        """Runs once, the first time the bot starts with this change."""
        self.trim_old_records()
        _in_background(self.tell_interrupted())
        c = vconf()
        if c.get("denied_recheck_20261004"):
            return
        c["denied_recheck_20261004"] = time.time()
        save_data(data)
        for guild in self.bot.guilds:
            if guild.get_channel(c.get("review_channel_id") or 0):
                _in_background(self._recheck_denied_and_report(guild))

    async def tell_interrupted(self) -> None:
        """20 Dec 2026: an application that was being checked when the bot
        stopped. Its check is gone, so the player is told to press again, and
        can do so at once. Runs once per start: Discord calls on_ready again
        after every lost connection."""
        if self.__dict__.get("_told_interrupted"):
            return
        self._told_interrupted = True
        for uid, rec in list(records().items()):
            if rec.get("status") != "checking" or uid in self.__dict__.get("_applying", ()):
                continue
            recent = time.time() - rec.get("submitted_at", 0) < 3600
            rec.update(status="fix", submitted_at=0, reasons=["The bot restarted while it was checking them"])
            save_data(data)
            member = next((m for m in (g.get_member(int(uid)) for g in self.bot.guilds) if m), None)
            if member is None or not recent:
                continue
            try:
                await self.notify(member, "Sorry, I restarted while I was checking your CS:GO Project application, "
                                          "so it didn't finish. Please press **Start verification** again.",
                                  COLOUR["fix"], kind="note about the restart")
            except Exception as error:  # noqa: BLE001 - the next player must still be told
                botlog.swallowed("verification.tell_interrupted", error)

    async def log(self, guild, member, ev, decision, answers) -> None:
        channel = guild.get_channel(vconf().get("log_channel_id") or 0)
        if channel is None or decision.outcome == "review":  # reviews get the full report instead
            return
        # 1 Oct 2026: the title carries the name staff see in the server as
        # well as the username, and a report Discord refuses (or that fails
        # to build) is replaced by a one-line entry instead of nothing.
        shown = getattr(member, "display_name", None)
        name = f"{shown} ({member})" if shown and shown != str(member) else str(member)
        try:
            embed = evidence_embed(ev, decision, answers, clip(f"Verification: {name}", 256))
            embed.set_footer(text=f"Discord ID {member.id}")
            await channel.send(embed=embed)
        except Exception as error:  # noqa: BLE001
            print(f"Verification log entry failed for {member.id}: {error!r}")
            await self._log_line(
                guild,
                f"Verification: {self._who(member)}. **Automatic result: {OUTCOME_WORD[decision.outcome]}**. "
                f"Steam `{ev.steam_id}`. The full report couldn't be posted ({error.__class__.__name__}).",
            )

    @staticmethod
    def _who(member) -> str:
        return f"{member.mention} ({member}, `{member.id}`)"

    async def _log_line(self, guild, text: str) -> None:
        """One plain line in the verification log. Never raises."""
        channel = guild.get_channel(vconf().get("log_channel_id") or 0)
        if channel is None:
            return
        try:
            await channel.send(clip(text, 1900), allowed_mentions=discord.AllowedMentions.none())
        except Exception as error:  # noqa: BLE001
            print(f"Verification log line failed: {error!r}")

    async def _staff_note(self, guild, text: str) -> bool:
        """True when Discord has taken it."""
        channel = guild.get_channel(vconf().get("review_channel_id") or 0)
        if channel:
            try:
                await channel.send(text)
                return True
            except (discord.HTTPException, aiohttp.ClientError, OSError) as error:
                botlog.swallowed("verification._staff_note", error)
        return False

    @staticmethod
    async def _set_role(member, role_id, add: bool) -> bool:
        """Returns True when the role was actually given or taken (7 Oct 2026)."""
        if not role_id or member is None:
            return False
        role = member.guild.get_role(role_id)
        if role is None:
            return False
        role_name = getattr(role, "name", role_id)
        try:
            if add and role not in member.roles:
                await member.add_roles(role, reason="CS:GO Project verification")
                botlog.decision("verification", f"gave the {role_name} role to {botlog.who(member)}")
                return True
            elif not add and role in member.roles:
                await member.remove_roles(role, reason="CS:GO Project verification")
                botlog.decision("verification", f"took the {role_name} role from {botlog.who(member)}")
                return True
        except (discord.Forbidden, discord.HTTPException) as error:
            botlog.problem(
                f"Could not {'give' if add else 'take'} the {role_name} role {'to' if add else 'from'} "
                f"{botlog.who(member)} (is the bot's role above it, with Manage Roles?)",
                error,
            )
        return False

    # ---- events -------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        """Someone who was approved before, left, and came back gets straight
        back in rather than being checked again."""
        rec = records().get(str(member.id))
        if rec and rec.get("status") == "approved":
            await self._set_role(member, vconf().get("verified_role_id"), add=True)
            await self._log_line(
                member.guild,
                f"\u21A9\uFE0F {self._who(member)} came back and was approved before, so they have Verified again "
                f"without a new check. Invite code: {INVITE_WORD.get(rec.get('invite'), 'not recorded')}.",
            )


async def setup_cog(bot: commands.Bot):
    cog = Verification(bot)
    await bot.add_cog(cog)
    for command in verify_group.walk_commands():
        command.binding = cog
    api_token()  # make sure one exists
    get_app().router.add_get("/v1/verify/status", handle_status)
    print("Verification status route registered: GET /v1/verify/status")
    verify_web.web_token()  # make sure one exists
    for method, path, handler in verify_web.routes(cog):
        get_app().router.add_route(method, path, handler)
    print("Website verification routes registered: /v1/verify/web/apply, state, answer")
