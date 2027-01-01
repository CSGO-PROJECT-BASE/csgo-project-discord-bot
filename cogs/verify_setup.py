"""
Putting the server behind verification: /cs verify autosetup, unlock, public,
apitoken and grandfather, which channels stay public, and who was here before
verification started. NOT a cog: ServerSetup is part of the Verification cog in
cogs/verification.py. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import unicodedata

import discord
from discord import app_commands

import botlog
from storage import data, save_data
from cogs.verify_api import api_token
from cogs import verify_web
from cogs.verify_common import bullet, is_reviewer, records, vconf, verify_group

# Channels that always stay visible to everyone, verified or not (29 Sep 2026).
# Matched on the words in a channel's name, so "📢│announcements" and
# "server-updates" count too. /cs verify public adds or removes others.
ALWAYS_PUBLIC_WORDS = {"verify", "welcome", "rules", "announcements", "updates"}


# Fancy lettering people use in channel names ("ᴡᴇʟᴄᴏᴍᴇ", "𝐰𝐞𝐥𝐜𝐨𝐦𝐞") read as
# plain letters, so the always-public rule still spots them.
_SMALL_CAPS = str.maketrans("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ", "abcdefghijklmnopqrstuvwxyz")


def _name_words(name: str) -> set:
    plain = unicodedata.normalize("NFKC", name or "").lower().translate(_SMALL_CAPS)
    return {w for w in re.split(r"[^a-z0-9]+", plain) if w}


class ServerSetup:
    """The part of the Verification cog that sets the server up."""

    # ---- who was here before verification started ---------------------------

    def _switch_time(self, guild) -> float | None:
        """When the server went behind verification, or None if it hasn't
        yet. Servers switched over before this was recorded fall back to when
        the verify channel was made (0 if even that is unknown)."""
        c = vconf()
        if c.get("switched_over_at"):
            return float(c["switched_over_at"])
        if not (c.get("public_invite") or data["verification"].get("lock_backup")):
            return None
        created = getattr(guild.get_channel(c.get("panel_channel_id") or 0), "created_at", None)
        return created.timestamp() if created else 0.0

    def _members_to_grandfather(self, guild, role) -> tuple:
        """(members who should be handed Verified without a check, how many
        were left out). 1 Oct 2026: before the switch-over that is everyone.
        After it, only people who joined BEFORE it. Running autosetup or
        grandfather again used to hand Verified to every new member who
        hadn't been checked yet: role given, nothing in the log, no code."""
        when = self._switch_time(guild)
        todo, left_out = [], 0
        for m in guild.members:
            if m.bot or (role is not None and role in m.roles):
                continue
            if when is not None:
                joined = getattr(m, "joined_at", None)
                if joined is None or joined.timestamp() > when:
                    left_out += 1
                    continue
            todo.append(m)
        return todo, left_out

    def _unchecked_members(self, guild) -> list | None:
        """Members holding Verified who joined after the switch-over and
        were never approved by the bot or by staff through it. None when the
        switch-over time isn't known."""
        when = self._switch_time(guild)
        role = guild.get_role(vconf().get("verified_role_id") or 0)
        if not when or role is None:
            return None
        out = []
        for m in guild.members:
            if m.bot or role not in m.roles or is_reviewer(m):
                continue
            joined = getattr(m, "joined_at", None)
            if joined is None or joined.timestamp() <= when:
                continue
            if (records().get(str(m.id)) or {}).get("status") == "approved":
                continue
            out.append(m)
        out.sort(key=lambda m: m.joined_at)
        return out

    # ---- one-command setup ------------------------------------------------------
    #
    # /cs verify autosetup does, in order: create the roles and channels, post
    # the panel, give every current member the Verified role, and only then
    # hide the rest of the server from anyone without it. Each step is safe to
    # repeat, so if the bot restarts part-way, running it again carries on.
    # /cs verify unlock undoes the hiding exactly.

    def _is_always_public(self, guild: discord.Guild, ch) -> bool:
        """verify, welcome, rules, announcements and updates channels, the
        server's own rules channel, and any added with /cs verify public.
        Categories are never public this way, only channels."""
        c = vconf()
        if ch.id in set(c.get("public_channel_ids") or []):
            return True
        if ch.id in set(c.get("private_channel_ids") or []):
            return False
        if ch.id == c.get("panel_channel_id") or (guild.rules_channel and ch.id == guild.rules_channel.id):
            return True
        if isinstance(ch, discord.CategoryChannel) or getattr(ch, "kind", "") == "category":
            return False
        return bool(_name_words(ch.name) & ALWAYS_PUBLIC_WORDS)

    def _lockable_channels(self, guild: discord.Guild) -> list:
        """Channels (and categories) that everyone can see today and that the
        lock would hide. The always-public channels and the staff channels
        stay as they are."""
        c = vconf()
        skip = {c.get("review_channel_id"), c.get("log_channel_id"), c.get("staff_category_id")}
        # 12 Oct 2026: the trap channel for hacked accounts (cogs/honeypot.py)
        # has to stay visible to everyone, or it can't catch anyone.
        skip.add(data.get("honeypot", {}).get("channel_id"))
        everyone = guild.default_role
        return [
            ch for ch in guild.channels
            if ch.id not in skip and not self._is_always_public(guild, ch)
            and ch.permissions_for(everyone).view_channel
        ]

    async def _make_public(self, guild: discord.Guild, ch, verified) -> str | None:
        """Show an always-public channel to everyone again. Only touches it if
        an earlier autosetup hid it (it is in lock_backup), and puts it back
        exactly as it was then. Returns an error in plain words, or None."""
        backup = data["verification"].setdefault("lock_backup", {})
        if str(ch.id) not in backup:
            return None
        everyone = guild.default_role
        try:
            ow = ch.overwrites_for(everyone)
            ow.view_channel = backup[str(ch.id)]
            await ch.set_permissions(everyone, overwrite=None if ow.is_empty() else ow, reason="Verification: always public")
            if verified is not None:
                vo = ch.overwrites_for(verified)
                vo.view_channel = None
                await ch.set_permissions(verified, overwrite=None if vo.is_empty() else vo, reason="Verification: always public")
        except discord.HTTPException as exc:
            return (getattr(exc, "text", "") or "").strip() or exc.__class__.__name__
        backup.pop(str(ch.id), None)
        save_data(data)
        return None

    def _setup_problems(self, guild: discord.Guild) -> list:
        me = guild.me
        p = me.guild_permissions
        problems = []
        for label, ok in (
            ("Manage Roles", p.manage_roles),
            ("Manage Channels", p.manage_channels),
            ("Create Invite", p.create_instant_invite),
        ):
            if not ok and not p.administrator:
                problems.append(f"My role is missing the **{label}** permission.")
        if not os.getenv("STEAM_API_KEY"):
            problems.append("`STEAM_API_KEY` is missing from the bot's .env, so hours and bans can't be checked.")
        return problems

    @verify_group.command(
        name="autosetup",
        description="Do the whole verification setup for you",
    )
    # Command: makes the roles and channels, and hides the rest from people who
    # are not checked.
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(confirm="True to do it, off to preview")
    async def autosetup(self, interaction: discord.Interaction, confirm: bool = False):
        guild = interaction.guild
        problems = self._setup_problems(guild)
        role = guild.get_role(vconf().get("verified_role_id") or 0)
        members_todo, left_out = self._members_to_grandfather(guild, role)
        lockable = self._lockable_channels(guild)
        minutes = max(1, round(len(members_todo) * 0.6 / 60))

        if not confirm or problems:
            names = ", ".join(f"#{ch.name}" for ch in lockable[:25])
            if len(lockable) > 25:
                names += f" and {len(lockable) - 25} more"
            lines = [
                "**Here's what autosetup will do:**",
                "1. Create a **Verified** role and an **Awaiting Review** role (or reuse them if they exist).",
                "2. Create a **#verify** channel at the top of the server, and a staff-only "
                "**Verification Staff** category with **#verification-review** and **#verification-log**.",
                "3. Post the Start verification button in #verify.",
                (f"4. Give **Verified** to all **{len(members_todo)}** current members, so nobody loses "
                 f"access. About {minutes} minute(s)." if self._switch_time(guild) is None else
                 f"4. Give **Verified** to **{len(members_todo)}** members who were here before verification "
                 f"started. **{left_out}** newer members who haven't verified are left alone."),
                f"5. Hide **{len(lockable)}** channels and categories from anyone without Verified: {names or 'none'}.",
                "   Your rules channel stays visible. Staff-only channels are not touched.",
                "6. Make a permanent invite link to #verify and post it in #verification-review.",
                "",
                "Progress is posted in #verification-review. If anything ever looks wrong, "
                "`/cs verify unlock` puts every channel back exactly how it was.",
            ]
            if problems:
                lines += ["", "**Can't start yet. Fix these first:**", bullet(problems)]
            elif not confirm:
                lines += ["", "**Ready.** Run `/cs verify autosetup confirm: True` to go ahead."]
            await interaction.response.send_message("\n".join(lines), ephemeral=True)
            return

        if getattr(self, "_autosetup_running", False):
            await interaction.response.send_message("Autosetup is already running. Watch #verification-review.", ephemeral=True)
            return
        self._autosetup_running = True
        await interaction.response.send_message(
            "Started. Progress will appear in **#verification-review**. You don't need to do anything "
            "until it says **Setup finished**.",
            ephemeral=True,
        )
        # Held on the cog: asyncio only keeps a weak reference to a task, so an
        # unreferenced one can be garbage collected part-way through.
        self._autosetup_task = asyncio.create_task(self._run_autosetup(guild, interaction.user))

    async def _run_autosetup(self, guild: discord.Guild, admin: discord.Member):
        c = vconf()
        review = None
        try:
            # 1. Roles
            verified = guild.get_role(c.get("verified_role_id") or 0) or discord.utils.get(guild.roles, name="Verified")
            if verified is None:
                verified = await guild.create_role(name="Verified", reason="Verification autosetup")
            awaiting = guild.get_role(c.get("awaiting_role_id") or 0) or discord.utils.get(guild.roles, name="Awaiting Review")
            if awaiting is None:
                awaiting = await guild.create_role(name="Awaiting Review", colour=discord.Color.gold(), reason="Verification autosetup")
            staff = guild.get_role(data["config"].get("staff_role_id") or 0)
            me = guild.me

            # 2. Channels
            verify = guild.get_channel(c.get("panel_channel_id") or 0) or discord.utils.get(guild.text_channels, name="verify")
            if verify is None:
                verify = await guild.create_text_channel(
                    "verify",
                    position=0,
                    topic="Press Start verification to get access to the server.",
                    overwrites={
                        guild.default_role: discord.PermissionOverwrite(
                            view_channel=True, read_message_history=True, send_messages=False,
                            add_reactions=False, create_public_threads=False, create_private_threads=False,
                        ),
                        verified: discord.PermissionOverwrite(view_channel=False),
                        me: discord.PermissionOverwrite(
                            view_channel=True, send_messages=True, embed_links=True, read_message_history=True,
                            create_private_threads=True, send_messages_in_threads=True, manage_threads=True,
                        ),
                    },
                    reason="Verification autosetup",
                )
            staff_cat = guild.get_channel(c.get("staff_category_id") or 0) or discord.utils.get(guild.categories, name="Verification Staff")
            if staff_cat is None:
                over = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, read_message_history=True),
                }
                if staff:
                    over[staff] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
                staff_cat = await guild.create_category("Verification Staff", overwrites=over, reason="Verification autosetup")
            review = guild.get_channel(c.get("review_channel_id") or 0) or discord.utils.get(staff_cat.text_channels, name="verification-review")
            if review is None:
                review = await guild.create_text_channel("verification-review", category=staff_cat, reason="Verification autosetup")
            log = guild.get_channel(c.get("log_channel_id") or 0) or discord.utils.get(staff_cat.text_channels, name="verification-log")
            if log is None:
                log = await guild.create_text_channel("verification-log", category=staff_cat, reason="Verification autosetup")

            c.update({
                "panel_channel_id": verify.id,
                "review_channel_id": review.id,
                "log_channel_id": log.id,
                "staff_category_id": staff_cat.id,
                "verified_role_id": verified.id,
                "awaiting_role_id": awaiting.id,
                "reviewer_role_id": staff.id if staff else None,
            })
            save_data(data)
            await review.send(f"{admin.mention} **Autosetup started.** Step 1 of 5 done: roles and channels are ready.")

            # 3. Panel
            await self.post_panel(guild)
            await review.send(f"Step 2 of 5 done: the Start verification button is posted in {verify.mention}.")

            # 4. Existing members
            todo, left_out = self._members_to_grandfather(guild, verified)
            await review.send(
                f"Step 3 of 5: giving {verified.mention} to {len(todo)} "
                + ("current members." if self._switch_time(guild) is None else "members who were here before verification started.")
                + " I'll post progress every 100."
                + (f" {left_out} newer members who haven't verified are left alone: they still have to "
                   "press Start verification." if left_out else "")
            )
            done = failed = 0
            for i, m in enumerate(todo, 1):
                try:
                    await m.add_roles(verified, reason="Verification switch-over: existing member")
                    done += 1
                except discord.NotFound:
                    pass  # left the server meanwhile
                except discord.HTTPException:
                    failed += 1
                if i % 100 == 0:
                    await review.send(f"...{i} of {len(todo)}")
                await asyncio.sleep(0.5)
            if failed > max(3, len(todo) // 50):
                await review.send(
                    f"{admin.mention} **Stopped before hiding any channels**, because {failed} members "
                    "couldn't be given the Verified role (so they'd have lost access). Usually my role "
                    "is below Verified in Server Settings, Roles. Drag my role to the top, then run "
                    "`/cs verify autosetup confirm: True` again. It carries on where it left off."
                )
                return
            if self._switch_time(guild) is None:
                # From here on, anyone new has to pass the check. A later run
                # only tops up people who joined before this moment.
                c["switched_over_at"] = time.time()
                save_data(data)
            await review.send(f"Step 3 of 5 done: {done} members given {verified.mention}.")

            # 5. Lock
            backup = data["verification"].setdefault("lock_backup", {})
            everyone = guild.default_role
            # 29 Sep 2026: first show again any always-public channel that an
            # earlier run hid (welcome, rules, announcements, updates, verify).
            for ch in guild.channels:
                if self._is_always_public(guild, ch) and str(ch.id) in backup:
                    problem = await self._make_public(guild, ch, verified)
                    if problem:
                        await review.send(f"Couldn't make #{ch.name} public again (Discord said: {problem}).")
                    else:
                        await review.send(f"#{ch.name} is public again: it's one of the channels everyone can always see.")
                    await asyncio.sleep(0.3)
            chans = self._lockable_channels(guild)
            await review.send(f"Step 4 of 5: hiding {len(chans)} channels from anyone who isn't verified.")
            for ch in chans:
                ow = ch.overwrites_for(everyone)
                backup.setdefault(str(ch.id), ow.view_channel)
                save_data(data)
                ow.view_channel = False
                vo = ch.overwrites_for(verified)
                vo.view_channel = True
                try:
                    await ch.set_permissions(verified, overwrite=vo, reason="Verification autosetup")
                    await ch.set_permissions(everyone, overwrite=ow, reason="Verification autosetup")
                except discord.HTTPException as exc:
                    # Say what Discord actually said (28 Sep 2026): a bare
                    # HTTPException hid the reason, which is nearly always a
                    # channel Onboarding needs everyone to see.
                    why = (getattr(exc, "text", "") or "").strip() or exc.__class__.__name__
                    await review.send(f"Couldn't change #{ch.name} (Discord said: {why}). Skipped it.")
                await asyncio.sleep(0.3)
            await review.send("Step 4 of 5 done.")

            # 6. Invite
            invite = await verify.create_invite(max_age=0, max_uses=0, unique=False, reason="Verification autosetup")
            c["public_invite"] = invite.url
            save_data(data)
            text = (
                f"{admin.mention} **Setup finished.**\n\n"
                f"Your permanent public invite link: {invite.url}\n\n"
                "Two things left for you (they're in the guide):\n"
                "1. Server Settings, Access: pick **Invite Only**, then Save.\n"
                "2. Use the link above everywhere you advertise the server.\n\n"
                "If anything looks wrong, `/cs verify unlock` puts every channel back."
            )
            await review.send(text)
            try:
                await admin.send(text)
            except discord.HTTPException as error:
                botlog.swallowed("verification._run_autosetup", error)
        except Exception as exc:  # report anything unexpected where the admin is looking
            print(f"Autosetup failed: {exc!r}")
            if review is not None:
                try:
                    await review.send(
                        f"{admin.mention} Autosetup hit a problem: `{exc!r}`. Nothing is lost. Fix it if the "
                        "message says what's wrong, then run `/cs verify autosetup confirm: True` again."
                    )
                except discord.HTTPException as error:
                    botlog.swallowed("verification._run_autosetup", error)
            else:
                try:
                    await admin.send(f"Autosetup hit a problem before it could make its channels: `{exc!r}`")
                except discord.HTTPException as error:
                    botlog.swallowed("verification._run_autosetup", error)
        finally:
            self._autosetup_running = False

    # Command: takes that back.
    @verify_group.command(name="unlock", description="Undo the channel hiding")
    @app_commands.checks.has_permissions(administrator=True)
    async def unlock(self, interaction: discord.Interaction):
        guild = interaction.guild
        backup = data["verification"].setdefault("lock_backup", {})
        if not backup:
            await interaction.response.send_message("Nothing to undo: no channels were hidden by autosetup.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        verified = guild.get_role(vconf().get("verified_role_id") or 0)
        everyone = guild.default_role
        restored = 0
        for cid, previous in list(backup.items()):
            ch = guild.get_channel(int(cid))
            if ch is not None:
                try:
                    ow = ch.overwrites_for(everyone)
                    ow.view_channel = previous
                    await ch.set_permissions(everyone, overwrite=None if ow.is_empty() else ow, reason="Verification unlock")
                    if verified is not None:
                        vo = ch.overwrites_for(verified)
                        vo.view_channel = None
                        await ch.set_permissions(verified, overwrite=None if vo.is_empty() else vo, reason="Verification unlock")
                    restored += 1
                except discord.HTTPException:
                    continue
                await asyncio.sleep(0.3)
            backup.pop(cid, None)
            save_data(data)
        await interaction.followup.send(
            f"Done. {restored} channels are back to how they were before autosetup. "
            "To hide them again, run `/cs verify autosetup confirm: True`.",
            ephemeral=True,
        )

    @verify_group.command(name="public", description="Set if a channel is public")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(channel="The channel", public="True = everyone sees it")
    async def public(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel, public: bool):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        c = vconf()
        pub = [i for i in (c.get("public_channel_ids") or []) if i != channel.id]
        priv = [i for i in (c.get("private_channel_ids") or []) if i != channel.id]
        (pub if public else priv).append(channel.id)
        c["public_channel_ids"], c["private_channel_ids"] = pub, priv
        save_data(data)
        verified = guild.get_role(c.get("verified_role_id") or 0)
        if public:
            problem = await self._make_public(guild, channel, verified)
            text = (f"Couldn't change {channel.mention} (Discord said: {problem})." if problem
                    else f"{channel.mention} is now visible to everyone, verified or not.")
        else:
            text = (f"{channel.mention} will be hidden from people who aren't verified. "
                    "Run `/cs verify autosetup confirm: True` to apply it now.")
        await interaction.followup.send(text, ephemeral=True)

    @verify_group.command(name="apitoken", description="Show the launcher backend's password")
    @app_commands.checks.has_permissions(administrator=True)
    async def apitoken(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "Give these to whoever works on the launcher backend. Keep the token secret.\n"
            f"Address: `GET http://<bot address>:<port>/v1/verify/status?steamId=<SteamID64>`\n"
            f"Header: `Authorization: Bearer {api_token()}`\n\n"
            "The website's verify page (22 Dec 2026), on the website's own settings:\n"
            "`VERIFY_BOT_URL=https://<the bot's https address>` (https only) and "
            f"`VERIFY_BOT_TOKEN={verify_web.web_token()}`",
            ephemeral=True,
        )

    @verify_group.command(
        name="grandfather",
        description="Give Verified to every current member",
    )
    # Command: lets everybody who is already here in without a check.
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(confirm="Set to True to actually do it")
    async def grandfather(self, interaction: discord.Interaction, confirm: bool = False):
        role = interaction.guild.get_role(vconf().get("verified_role_id") or 0)
        if role is None:
            await interaction.response.send_message("Run `/cs verify autosetup` first.", ephemeral=True)
            return
        todo, left_out = self._members_to_grandfather(interaction.guild, role)
        extra = (f"\n**{left_out}** members joined after verification started and haven't verified. They are "
                 "left alone: they press Start verification, or you use `/cs verify approve` for one of them."
                 if left_out else "")
        if not confirm:
            await interaction.response.send_message(
                f"This will give {role.mention} to **{len(todo)}** current members. "
                "Run it again with `confirm: True` to go ahead." + extra,
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"Giving {role.mention} to {len(todo)} members. This takes about "
            f"{max(1, round(len(todo) * 0.6 / 60))} minute(s).",
            ephemeral=True,
        )
        done = 0
        for m in todo:
            try:
                await m.add_roles(role, reason="Verification switch-over: existing member")
                done += 1
            except discord.HTTPException as error:
                botlog.swallowed("verification.grandfather", error)
            await asyncio.sleep(0.5)  # gentle on Discord's rate limits
        channel = interaction.guild.get_channel(vconf().get("review_channel_id") or 0)
        text = f"Done: {done} of {len(todo)} members now have {role.mention}."
        if channel:
            await channel.send(text)
