"""
The everyday /cs verify commands: setup, panel, settings, check, approve,
deny, recheck, recheckall, status, codes, sendcode, unchecked, pending, reset.
(autosetup, unlock, public, apitoken and grandfather are in verify_setup.py.)
NOT a cog: StaffCommands is part of the Verification cog in
cogs/verification.py. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import asyncio
from typing import Optional

import discord
from discord import app_commands

import botlog
from shared import staff_check
from storage import data, save_data
from cogs.profiles import resolve_steam_input
from cogs import verify_sources as vs
from cogs.verify_common import (
    COLOUR, INVITE_WORD, _in_background, bullet, records, thresholds, vconf, verify_group,
)
from cogs.verify_forms import PanelView
from cogs.verify_report import evidence_embed


class StaffCommands:
    """The part of the Verification cog with the everyday /cs verify commands."""

    # ---- commands -----------------------------------------------------------------

    @verify_group.command(name="setup", description="Set verification channels and roles")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        panel_channel="Where new members start verification",
        review_channel="Staff channel for reviews",
        verified_role="Role that unlocks the server",
        awaiting_role="Role for people awaiting review",
        reviewer_role="Role pinged for reviews",
        log_channel="Staff log of automatic results",
    )
    async def setup(
        self,
        interaction: discord.Interaction,
        panel_channel: discord.TextChannel,
        review_channel: discord.TextChannel,
        verified_role: discord.Role,
        awaiting_role: Optional[discord.Role] = None,
        reviewer_role: Optional[discord.Role] = None,
        log_channel: Optional[discord.TextChannel] = None,
    ):
        c = vconf()
        c["panel_channel_id"] = panel_channel.id
        c["review_channel_id"] = review_channel.id
        c["verified_role_id"] = verified_role.id
        c["awaiting_role_id"] = awaiting_role.id if awaiting_role else None
        c["reviewer_role_id"] = reviewer_role.id if reviewer_role else None
        c["log_channel_id"] = log_channel.id if log_channel else None
        save_data(data)

        warnings = []
        top = interaction.guild.me.top_role
        for role in filter(None, (verified_role, awaiting_role)):
            if role >= top:
                warnings.append(f"My highest role must be above {role.mention}, or I can't give it out.")
        if not interaction.guild.me.guild_permissions.manage_roles:
            warnings.append("I need the Manage Roles permission.")
        text = (
            "Verification is set up. Next: run `/cs verify panel` to post the button, then "
            "`/cs verify grandfather` so existing members keep their access."
        )
        if warnings:
            text += "\n\n**Fix these first:**\n" + bullet(warnings)
        await interaction.response.send_message(text, ephemeral=True)

    @staticmethod
    def requirement_lines() -> str:
        """What the panel says a player needs. A rule set to 0 is off and is
        not mentioned (20 Dec 2026)."""
        th = thresholds()
        out = ""
        if th.rank_on:
            out += (f"- Premier **{th.premier_min:,}+** or FACEIT level **{th.faceit_min_level}+** "
                    f"(any past season counts), or a FastCup CS2 rating of **{th.fastcup_min:,}+** "
                    "(put your FastCup profile link in the form), "
                    + ("or **any Esplay rating**" if th.esplay_min <= 1
                       else f"or an Esplay rating of **{th.esplay_min:,}+**")
                    + " (connect Esplay on Leetify so we can see it)\n")
        if th.hours_on:
            out += f"- **{th.min_hours:.0f}+ hours** in CS2 and CS:GO combined\n"
        return out + "- A **public** Steam profile" + (" with **public** game details\n" if th.hours_on else "\n")

    async def post_panel(self, guild: discord.Guild):
        """Post the Start verification panel, replacing the old one. Returns
        the channel, or None if no panel channel is set."""
        c = vconf()
        channel = guild.get_channel(c.get("panel_channel_id") or 0)
        if channel is None:
            return None
        embed = discord.Embed(
            title="Welcome to CS:GO Project",
            colour=discord.Color.blurple(),
            description=(
                "To keep cheaters out, every new member is checked before they can see the rest "
                "of the server. It's automatic and takes under a minute.\n\n"
                "**You need:**\n"
                + self.requirement_lines() +
                "- No Counter-Strike VAC or game bans, and no VAC live flags\n\n"
                "Press **Start verification** and fill in the short form. By applying you agree "
                "to the server rules.\n\n"
                "Apply with the Steam account you'll use in the launcher. The launcher checks "
                "that it's the same one."
            ),
        )
        old = c.get("panel_message_id")
        if old:
            try:
                await (await channel.fetch_message(old)).delete()
            except discord.HTTPException as error:
                botlog.swallowed("verification.post_panel", error)
        msg = await channel.send(embed=embed, view=PanelView(self))
        c["panel_message_id"] = msg.id
        save_data(data)
        return channel

    @verify_group.command(name="panel", description="Post the verification panel")
    @app_commands.checks.has_permissions(administrator=True)
    async def panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        channel = await self.post_panel(interaction.guild)
        if channel is None:
            await interaction.followup.send("Run `/cs verify autosetup` first.", ephemeral=True)
            return
        await interaction.followup.send(f"Panel posted in {channel.mention}.", ephemeral=True)

    @verify_group.command(name="settings", description="View or change the requirements")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        premier_min="Premier min (0 = off)",
        faceit_min_level="FACEIT min",
        fastcup_min="FastCup min",
        esplay_min="Esplay min (1 = any)",
        min_hours="Minimum hours (0 = off)",
        trust_review_at="Cheater check: 75 is normal",
        review_unknown_trust="No trust rating to review",
        review_unknown_vaclive="Unknown VAC live to review",
        review_no_answer="No site answer to review",
        reapply_hours="Hours before a retry",
    )
    async def settings(
        self,
        interaction: discord.Interaction,
        premier_min: Optional[app_commands.Range[int, 0, 40000]] = None,
        faceit_min_level: Optional[app_commands.Range[int, 1, 10]] = None,
        min_hours: Optional[app_commands.Range[int, 0, 20000]] = None,
        trust_review_at: Optional[app_commands.Range[float, 1, 100]] = None,
        review_unknown_trust: Optional[bool] = None,
        reapply_hours: Optional[app_commands.Range[int, 0, 2160]] = None,
        review_unknown_vaclive: Optional[bool] = None,
        review_no_answer: Optional[bool] = None,
        fastcup_min: Optional[app_commands.Range[int, 0, 5000]] = None,
        esplay_min: Optional[app_commands.Range[int, 1, 5000]] = None,
    ):
        c = vconf()
        before = self.requirement_lines()
        for key, value in (
            ("premier_min", premier_min),
            ("faceit_min_level", faceit_min_level),
            ("min_hours", min_hours),
            ("trust_review_at", trust_review_at),
            ("review_unknown_trust", review_unknown_trust),
            ("reapply_hours", reapply_hours),
            ("review_unknown_vaclive", review_unknown_vaclive),
            ("review_no_answer", review_no_answer),
            ("fastcup_min", fastcup_min),
            ("esplay_min", esplay_min),
        ):
            if value is not None:
                c[key] = value
        save_data(data)
        await interaction.response.send_message(
            "**Current requirements**\n"
            + ("- Rank: **off**\n" if not thresholds().rank_on else
            f"- Premier {int(c['premier_min']):,}+ or FACEIT level {c['faceit_min_level']}+ "
            f"or FastCup {int(c.get('fastcup_min', 750)):,}+ or Esplay "
            + ("any rating" if int(c.get("esplay_min", 1)) <= 1 else f"{int(c.get('esplay_min', 1)):,}+")
            + (" (Esplay is read from Leetify)\n" if vs.LEETIFY_API_KEY else
               " (NOT being checked: LEETIFY_API_KEY is missing from the bot's .env)\n"))
            + (f"- {c['min_hours']}+ hours\n" if thresholds().hours_on else "- Hours: **off**\n")
            + (
                f"- CSTracker trust rating (suspected cheater score) of {thresholds().trust_review_at:.0f}% "
                "or below goes to a mod\n"
                "- Any VAC live flag is a denial\n"
                f"- Player not on CSTracker goes to a mod: {'yes' if c['review_unknown_trust'] else 'no'}\n"
                if vs.CSST_API_KEY else
                "- Trust rating and VAC live flags are NOT being checked: CSST_API_KEY is "
                "missing from the bot's .env\n"
            ) +
            "- CSTracker or CrossBan does not answer: "
            "asked again for a few minutes, then "
            + ("goes to a mod\n" if thresholds().review_no_answer else "let in, with a notice for the mods\n") +
            f"- Denied players can re-apply after {c['reapply_hours']} hours\n\n"
            "The panel is updated by itself. If you made a rule easier, run `/cs verify recheckall` for everyone "
            "already turned down, and press Recheck on the reports still waiting.",
            ephemeral=True,
        )
        if self.requirement_lines() != before and c.get("panel_message_id"):
            await self.post_panel(interaction.guild)

    @verify_group.command(name="check", description="Dry run check of a Steam account")
    @staff_check()
    @app_commands.describe(steam="Steam profile link or SteamID64")
    async def check(self, interaction: discord.Interaction, steam: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        steam_id, _ = await resolve_steam_input(steam)
        if not steam_id:
            from cogs import profiles as _profiles
            why = _profiles.LAST_RESOLVE_ERROR
            await interaction.followup.send(
                "I couldn't read that Steam link" + (f": {why}." if why else "."), ephemeral=True)
            return
        th = thresholds()
        ev, crossban = await asyncio.gather(vs.gather_evidence(steam_id, th), vs.crossban_part(steam_id))
        vs._merge_part(ev, crossban)
        decision = vs.decide(ev, th)
        await interaction.followup.send(
            embed=evidence_embed(ev, decision, None, f"Dry run: {ev.steam_name or steam_id}"),
            ephemeral=True,
        )

    # Round 3 (23 Dec 2026): approve, deny and recheck also take the Steam id of a website
    # applicant (no Discord). The same checks run as for the review buttons.
    @staticmethod
    def _who_for(member, steam_id):
        """(uid, None) for a member or a website applicant, or (None, words for staff)."""
        if member is not None and (steam_id or "").strip():
            return None, "Give a member or a Steam id, not both."
        if member is not None:
            return str(member.id), None
        from cogs import verify_web
        steam = (steam_id or "").strip()
        if not steam:
            return None, "Give a member, or the Steam id of a website applicant."
        if not verify_web.STEAM_ID.fullmatch(steam) or steam not in verify_web.store():
            return None, "There's no website application for that Steam id."
        return verify_web.PREFIX + steam, None

    @verify_group.command(name="approve", description="Approve a member by hand")
    @staff_check()
    async def approve_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None,
                          steam_id: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        uid, problem = self._who_for(member, steam_id)
        await interaction.followup.send(problem or await self.approve(interaction.guild, uid, interaction.user),
                                        ephemeral=True)

    @verify_group.command(name="deny", description="Deny a member by hand")
    @staff_check()
    @app_commands.describe(reason="The player will see this")
    async def deny_cmd(self, interaction: discord.Interaction, reason: str, member: Optional[discord.Member] = None,
                       steam_id: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        uid, problem = self._who_for(member, steam_id)
        await interaction.followup.send(problem or await self.deny(interaction.guild, uid, [reason], interaction.user),
                                        ephemeral=True)

    @verify_group.command(name="recheck", description="Check a member again")
    @staff_check()
    async def recheck_cmd(self, interaction: discord.Interaction, member: Optional[discord.Member] = None,
                          steam_id: Optional[str] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid, problem = self._who_for(member, steam_id)
        await interaction.followup.send(problem or await self.recheck(interaction.guild, uid), ephemeral=True)

    @verify_group.command(name="recheckall", description="Recheck everyone the bot turned down")
    @staff_check()
    async def recheckall_cmd(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "Double-checking everyone the bot turned down. This takes 15 seconds or more per player; "
            "the result will be posted in the review channel.", ephemeral=True)
        _in_background(self._recheck_denied_and_report(interaction.guild))

    # Command: how a member's check stands.
    @verify_group.command(name="status", description="Show a member's application")
    @staff_check()
    async def status(self, interaction: discord.Interaction, member: discord.Member):
        rec = records().get(str(member.id))
        if not rec:
            await interaction.response.send_message(f"{member.mention} hasn't applied.", ephemeral=True)
            return
        lines = [
            f"**Status:** {rec.get('status')}",
            f"**Steam:** {rec.get('steam_name') or '?'} (`{rec.get('steam_id')}`)",
        ]
        if rec.get("submitted_at"):
            lines.append(f"**Applied:** <t:{int(rec['submitted_at'])}:R>")
        if rec.get("decided_by"):
            by = rec["decided_by"]
            lines.append(f"**Decided by:** {by if not str(by).isdigit() else f'<@{by}>'}")
        if rec.get("reasons"):
            lines.append("**Reasons:**\n" + bullet(rec["reasons"]))
        if rec.get("status") == "denied" and rec.get("reapply_after"):
            lines.append(f"**Can re-apply:** <t:{int(rec['reapply_after'])}:R>")
        if rec.get("status") == "approved" and rec.get("invite"):
            lines.append("**Invite code:** " + INVITE_WORD.get(rec["invite"], rec["invite"]))
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @verify_group.command(name="codes", description="Approved players waiting for a code")
    @staff_check()
    async def codes(self, interaction: discord.Interaction):
        from cogs import verify_web
        waiting = [(uid, r) for uid, r in records().items()
                   if r.get("status") == "approved" and r.get("invite") == "needed"]
        waiting += [(verify_web.PREFIX + steam, r) for steam, r in verify_web.store().items()
                    if r.get("status") == "approved" and r.get("invite") == "needed"]
        if not waiting:
            await interaction.response.send_message("Nobody is waiting for an invite code.", ephemeral=True)
            return
        waiting.sort(key=lambda x: x[1].get("decided_at", 0))
        lines = [(f"- website, no Discord: {verify_web._WebApplicant(uid[len(verify_web.PREFIX):], r.get('steam_name')).name} (`{uid[len(verify_web.PREFIX):]}`)"
                  if verify_web.is_web(uid) else
                  f"- <@{uid}>: {r.get('steam_name') or '?'} (`{r.get('steam_id') or 'no Steam account'}`)")
                 for uid, r in waiting[:30]]
        await interaction.response.send_message(
            f"**{len(waiting)} still need a code.** `/cs verify sendcode` tries again for one member.\n"
            + "\n".join(lines), ephemeral=True)

    # Command: sends a member their code again.
    @verify_group.command(name="sendcode", description="DM a member their invite code")
    @staff_check()
    async def sendcode(self, interaction: discord.Interaction, member: Optional[discord.Member] = None,
                       steam_id: Optional[str] = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if member is not None and (steam_id or "").strip():
            await interaction.followup.send("Give a member or a Steam id, not both.", ephemeral=True)
            return
        if member is None and steam_id:
            # 23 Dec 2026: someone approved on the website has no Discord. Their
            # code is asked for again and shows on their verify page.
            from cogs import verify_web
            steam = steam_id.strip()
            if not verify_web.STEAM_ID.fullmatch(steam) or steam not in verify_web.store():
                await interaction.followup.send("There's no website application for that Steam id.", ephemeral=True)
                return
            rec = verify_web.store()[steam]
            if rec.get("status") != "approved":
                # Round 3: exactly like a Discord member, only an approved player gets a code.
                await interaction.followup.send("They aren't approved, so there's no code to send. "
                                                "Approve them first if they should get one.", ephemeral=True)
                return
            text = await verify_web.approve(self, interaction.guild, steam, interaction.user)
            await interaction.followup.send(text, ephemeral=True)
            return
        if member is None:
            await interaction.followup.send("Give a member, or the Steam id of a website applicant.", ephemeral=True)
            return
        await interaction.followup.send(await self.send_code(member), ephemeral=True)

    # Command: lists members who were never checked.
    @verify_group.command(name="unchecked", description="Verified members never checked")
    @staff_check()
    @app_commands.describe(remove="Take Verified off them")
    async def unchecked(self, interaction: discord.Interaction, remove: bool = False):
        guild = interaction.guild
        found = self._unchecked_members(guild)
        if found is None:
            await interaction.response.send_message(
                "I can't tell who joined after verification started (the verify channel or Verified role "
                "isn't set up, or the server hasn't switched over yet).", ephemeral=True)
            return
        if not found:
            await interaction.response.send_message(
                "Nobody. Everyone with Verified was either here before verification started or was approved.",
                ephemeral=True)
            return
        lines = [f"- {m.mention} ({m}), joined <t:{int(m.joined_at.timestamp())}:R>" for m in found[:30]]
        if len(found) > 30:
            lines.append(f"- and {len(found) - 30} more")
        if not remove:
            await interaction.response.send_message(
                f"**{len(found)} member(s) have Verified but were never checked** (they joined after verification "
                "started and have no approved application). This includes anyone a staff member gave the role to "
                "by hand in Discord.\n" + "\n".join(lines) + "\n\n"
                "`/cs verify unchecked remove: True` takes Verified off all of them and tells each one to press "
                "Start verification. To keep one, run `/cs verify approve` for them first.",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        role_id = vconf().get("verified_role_id")
        panel = guild.get_channel(vconf().get("panel_channel_id") or 0)
        where = panel.mention if panel else "the verify channel"
        for m in found:
            await self._set_role(m, role_id, add=False)
            await self.notify(
                m,
                "You were given access to **CS:GO Project** by mistake before your account was checked. "
                f"Sorry about that. Press **Start verification** in {where} and you'll get your invite code "
                "as soon as you pass.",
                COLOUR["fix"],
            )
            await asyncio.sleep(0.5)
        await self._log_line(
            guild,
            f"\U0001F9F9 {interaction.user.mention} took Verified off {len(found)} member(s) who were never checked: "
            + ", ".join(m.mention for m in found[:40]),
        )
        await interaction.followup.send(
            f"Done. {len(found)} member(s) no longer have Verified and were told to press Start verification.",
            ephemeral=True)

    @verify_group.command(name="pending", description="Everyone waiting on a review")
    @staff_check()
    async def pending(self, interaction: discord.Interaction):
        from cogs import verify_web
        waiting = [(uid, r) for uid, r in records().items() if r.get("status") == "review"]
        waiting += [(verify_web.PREFIX + steam, r) for steam, r in verify_web.store().items()
                    if r.get("status") == "review"]
        if not waiting:
            await interaction.response.send_message("Nobody is waiting for a review.", ephemeral=True)
            return
        waiting.sort(key=lambda x: x[1].get("submitted_at", 0))
        lines = [(f"- website, no Discord: {verify_web._WebApplicant(uid[len(verify_web.PREFIX):], r.get('steam_name')).name}, Steam id "
                  f"`{uid[len(verify_web.PREFIX):]}`, applied <t:{int(r.get('submitted_at', 0))}:R>")
                 if verify_web.is_web(uid) else f"- <@{uid}> applied <t:{int(r.get('submitted_at', 0))}:R>"
                 for uid, r in waiting[:30]]
        await interaction.response.send_message(f"**{len(waiting)} waiting:**\n" + "\n".join(lines), ephemeral=True)

    # Command: clears a member's check, so they can apply again.
    @verify_group.command(name="reset", description="Let a member apply again now")
    @staff_check()
    async def reset(self, interaction: discord.Interaction, member: discord.Member):
        rec = records().pop(str(member.id), None)
        if rec and rec.get("review_message_id"):
            data["verification"]["review_messages"].pop(str(rec["review_message_id"]), None)
        save_data(data)
        # 7 Oct 2026: clearing an APPROVED application left the Verified role
        # on. The launcher then refused them ("not applied") and the Start
        # verification button told them "You're already verified", so they
        # could not apply again either. The role now goes with the application.
        # Members who hold Verified without an application (here before
        # verification started) are not touched.
        took = False
        if rec and rec.get("status") == "approved":
            took = await self._set_role(member, vconf().get("verified_role_id"), add=False)
        await interaction.response.send_message(
            f"Cleared {member.mention}'s application."
            + (" They were approved, so their Verified role has been taken away; they can press "
               "Start verification again." if took else ""),
            ephemeral=True)
