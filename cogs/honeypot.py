"""
TRAP CHANNEL FOR HACKED ACCOUNTS (12 Oct 2026). Works like the Honeybot
("honeypot") Discord bots.

Hacked Discord accounts are used to post the same scam (free Nitro, a fake
Steam gift, a crypto or "test my game" link) into every channel they can
see, one after another. A real person never types in a channel that says
"do not type here". So the bot keeps one channel like that at the top of the
channel list, and anyone who posts in it is treated as a hacked account:

  1. Their message is deleted.
  2. They get a DM saying their account looks hacked, how to make it safe,
     and how to get back in (sent first, because a bot cannot DM someone who
     shares no server with it).
  3. They are banned with their recent messages deleted (the last hour by
     default). That also wipes the spam they already posted in every other
     channel.
  4. In "kick" mode (the default) the ban is lifted straight away, so the
     real owner can rejoin once the account is safe. Anyone the bot approved
     before gets Verified back by themselves when they rejoin (see
     on_member_join in cogs/verification.py). In "ban" mode they stay banned.
  5. A report goes to the moderation log channel.

Administrators, the server owner and the staff role are never removed:
their message is deleted and the log says so. Bots and webhooks are ignored.

Commands, inside /cs automod because /cs itself is nearly full (Discord
allows 25 things directly under /cs):
  /cs automod honeypot        set up, change or turn off the trap channel
  /cs automod honeypotstatus  what it does, anything stopping it, who it caught

The channel is made by itself once, on the first start after this update.
After that the bot never makes it again by itself, so deleting it on purpose
is respected (deleting it turns the trap off).
"""
import asyncio
import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from storage import data, save_data, send_log, is_moderator
from shared import staff_check, note_ban
from cogs.automod import automod_group

CHANNEL_NAME = "do-not-type-here"
CHANNEL_TOPIC = "Don't type here. This channel catches hacked accounts and spam bots."
DEFAULT_ACTION = "kick"
DEFAULT_DELETE_HOURS = 1
# Discord deletes at most 7 days of messages with a ban.
MAX_DELETE_HOURS = 168
# A hacked account often fires several messages into the trap at once. The
# first one is acted on; the rest only get deleted.
SAME_MEMBER_SECONDS = 120
# How many caught members the status command remembers.
RECENT_KEPT = 25
# How many times lifting a kick-mode ban is tried before staff are asked to
# do it by hand. One try a minute.
UNBAN_TRIES = 10
DM_SECONDS = 5


def hconf() -> dict:
    return data.setdefault("honeypot", {})


def trap_channel_id():
    """The trap channel's id while the trap is on, otherwise None."""
    c = hconf()
    return c.get("channel_id") if c.get("enabled") else None


def is_trap_channel(channel) -> bool:
    """True for the trap channel and for any thread inside it."""
    trap = trap_channel_id()
    if not trap or channel is None:
        return False
    return getattr(channel, "id", None) == trap or getattr(channel, "parent_id", None) == trap


def action() -> str:
    return "ban" if hconf().get("action") == "ban" else "kick"


def delete_hours() -> int:
    try:
        return max(1, min(MAX_DELETE_HOURS, int(hconf().get("delete_hours") or DEFAULT_DELETE_HOURS)))
    except (TypeError, ValueError):
        return DEFAULT_DELETE_HOURS


def hours_text(hours: int) -> str:
    if hours == 1:
        return "hour"
    if hours % 24 == 0:
        days = hours // 24
        return "day" if days == 1 else f"{days} days"
    return f"{hours} hours"


def rejoin_link() -> str:
    """The permanent invite verification made, if there is one."""
    return (data.get("verification", {}).get("config", {}) or {}).get("public_invite") or ""


def log_channel_id():
    """The moderation log, or the verification log when that isn't set."""
    return (data["config"].get("moderation_log_channel_id")
            or (data.get("verification", {}).get("config", {}) or {}).get("log_channel_id"))


def channel_overwrites(guild) -> dict:
    """Everyone can see the channel and type in it (that is the point), but
    nobody can make threads or add reactions there."""
    return {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            add_reactions=False, create_public_threads=False, create_private_threads=False,
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            manage_messages=True, embed_links=True,
        ),
    }


# The warning on the trap channel.
def warning_embed() -> discord.Embed:
    hours = delete_hours()
    if action() == "ban":
        what = "**gets the account banned from the server straight away**"
    else:
        what = "**gets the account kicked from the server straight away**"
    embed = discord.Embed(
        title="⛔ Don't type in this channel",
        color=discord.Color.red(),
        description=(
            "This channel is a trap for hacked accounts and spam bots.\n\n"
            "Hacked accounts post the same scam in every channel they can see, so they post here too. "
            f"Anything sent here {what}, and its messages from the last {hours_text(hours)} are deleted "
            "in every channel.\n\n"
            "If that happens to you, your Discord account has probably been hacked. You'll get a DM "
            "telling you how to make it safe and how to get back in."
        ),
    )
    embed.set_footer(text="CS:GO Project")
    return embed


# What the caught member is told in a direct message.
def dm_text(guild, member) -> str:
    hours = delete_hours()
    name = getattr(member, "display_name", None) or getattr(member, "name", "there")
    if action() == "ban":
        opening = (f"Hi {name}. You've been banned from the **{guild.name}** Discord because your account sent "
                   "a message in a channel that says not to type in it.")
    else:
        opening = (f"Hi {name}. You've been removed from the **{guild.name}** Discord because your account sent "
                   "a message in a channel that says not to type in it.")
    lines = [
        opening,
        "Only hacked accounts and spam bots do that, so **your Discord account has probably been hacked.**",
        f"Your messages in our server from the last {hours_text(hours)} have been deleted.",
        "",
        "**To make your account safe:**",
        "1. Change your Discord password (User Settings, My Account). This also logs out whoever got in.",
        "2. Turn on two-factor authentication on the same page.",
        "3. Go to User Settings, Authorised Apps and remove anything you don't recognise.",
        "4. Never scan a QR code or log in through a link someone sends you. That is how most accounts get taken.",
        "",
    ]
    if action() == "ban":
        lines.append("If you think this was a mistake, message a member of staff once your account is safe.")
    else:
        link = rejoin_link()
        if link:
            lines.append(f"Once your account is safe you're welcome back: {link}")
        else:
            lines.append("Once your account is safe you're welcome back. Ask a friend in the server for the invite link.")
        lines.append("If you were verified before, you get your role back by yourself when you rejoin.")
    return "\n".join(lines)


def setup_problems(guild, channel=None) -> list:
    """Things stopping the trap from working, in plain words."""
    problems = []
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None)
    if perms is not None and not perms.administrator:
        if not perms.ban_members:
            problems.append("My role is missing the **Ban Members** permission, so I can't remove anyone.")
        if not perms.manage_messages:
            problems.append("My role is missing the **Manage Messages** permission, so I can't delete what they post.")
    verified = guild.get_role((data.get("verification", {}).get("config", {}) or {}).get("verified_role_id") or 0)
    mine = getattr(me, "top_role", None)
    if verified is not None and mine is not None:
        try:
            below = not (mine > verified)
        except TypeError:
            below = False
        if below:
            problems.append("My role is not above the **Verified** role. Drag it higher in Server Settings, Roles, "
                            "or Discord won't let me remove verified members.")
    if not log_channel_id():
        problems.append("No moderation log channel is set, so nobody will see who got caught. Run `/cs setlogs`.")
    if channel is not None:
        try:
            everyone = channel.permissions_for(guild.default_role)
            if not (everyone.view_channel and everyone.send_messages):
                problems.append(f"{channel.mention} has to be visible to everyone, with Send Messages on, "
                                "or the hacked accounts can't post in it.")
        except Exception:  # noqa: BLE001 - a check, never worth failing over
            pass
        if getattr(channel, "category", None) is not None:
            problems.append(f"{channel.mention} is inside the **{channel.category.name}** category. Spam bots "
                            "usually start at the top, so it works best dragged to the very top of the list, "
                            "above every category.")
    return problems


async def post_warning(channel) -> None:
    """Post the warning, taking the old one away first."""
    c = hconf()
    old_id = c.get("warning_message_id")
    old_channel = channel.guild.get_channel(c.get("channel_id") or 0)
    if old_id and old_channel is not None:
        try:
            await old_channel.get_partial_message(old_id).delete()
        except discord.HTTPException as error:
            botlog.swallowed("honeypot: removing the old warning", error)
    message = await channel.send(embed=warning_embed())
    c["channel_id"] = channel.id
    c["warning_message_id"] = message.id
    save_data(data)


async def make_channel(guild):
    """Make the trap channel at the very top of the list and post the warning."""
    channel = await guild.create_text_channel(
        CHANNEL_NAME,
        topic=CHANNEL_TOPIC,
        overwrites=channel_overwrites(guild),
        position=0,
        reason="Trap channel for hacked accounts",
    )
    botlog.decision("honeypot", f"made the trap channel #{channel.name} in {guild.name}")
    await post_warning(channel)
    return channel


class Honeypot(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # (guild id, member id) -> when the trap last acted on them.
        self._recently = {}

    async def cog_load(self):
        self.retry_unbans.start()

    async def cog_unload(self):
        self.retry_unbans.cancel()

    # ---- the trap -----------------------------------------------------------

    # Somebody wrote in the trap channel: bans or kicks them and cleans up. It
    # catches hacked accounts that post everywhere.
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or getattr(message, "webhook_id", None):
            return
        if getattr(message.author, "bot", False):
            return
        if not is_trap_channel(message.channel):
            return
        # 16 Dec 2026: verification result threads used to be made in here
        # when a player's DMs were closed (they now always go in #verify).
        # Someone replying in one of those is a real player, not a hacked
        # account, so leave them alone.
        if str(getattr(message.channel, "id", "")) in (data.get("verification", {}) or {}).get("result_threads", {}):
            return
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            botlog.swallowed("honeypot: deleting the message in the trap channel", error)

        key = (message.guild.id, message.author.id)
        now = time.monotonic()
        last = self._recently.get(key)
        if last is not None and now - last < SAME_MEMBER_SECONDS:
            return  # already being dealt with
        self._recently[key] = now
        for old in [k for k, t in self._recently.items() if now - t > SAME_MEMBER_SECONDS]:
            del self._recently[old]
        try:
            await self.catch(message.guild, message.author, message)
        except Exception as error:  # noqa: BLE001 - the trap must never die on one member
            botlog.problem(f"Honeypot: dealing with {botlog.who(message.author)} failed", error)

    def _protected(self, guild, member) -> str:
        """Why this member is never removed, or "" when they can be."""
        if getattr(member, "id", None) == getattr(guild, "owner_id", None):
            return "the server owner"
        perms = getattr(member, "guild_permissions", None)
        if perms is not None and perms.administrator:
            return "an administrator"
        if is_moderator(guild, member):
            return "staff"
        return ""

    def _above_me(self, guild, member) -> bool:
        """True when the member's highest role is level with or above the
        bot's, so Discord would refuse to ban them."""
        mine = getattr(getattr(guild, "me", None), "top_role", None)
        theirs = getattr(member, "top_role", None)
        if mine is None or theirs is None:
            return False
        try:
            return theirs >= mine
        except TypeError:
            return False

    async def _dm(self, guild, member) -> bool:
        try:
            await asyncio.wait_for(member.send(dm_text(guild, member)), timeout=DM_SECONDS)
            return True
        except (discord.HTTPException, asyncio.TimeoutError, AttributeError) as error:
            botlog.swallowed(f"honeypot: DM to {botlog.who(member)}", error)
            return False

    async def _unban(self, guild, user_id: int) -> bool:
        try:
            await guild.unban(
                discord.Object(id=user_id),
                reason="Trap channel is set to kick: ban lifted so they can rejoin once their account is safe",
            )
            return True
        except discord.NotFound:
            return True  # nothing to lift
        except discord.HTTPException as error:
            botlog.problem(f"Honeypot: could not lift the ban on user {user_id}; will try again", error)
            return False

    async def catch(self, guild, member, message=None) -> dict:
        """Deal with one member who posted in the trap. Returns the record."""
        hours = delete_hours()
        mode = action()
        content = (getattr(message, "content", "") or "").strip()
        attachments = len(getattr(message, "attachments", None) or [])
        record = {
            "user_id": member.id,
            "name": str(member),
            "at": time.time(),
            "action": mode,
            "result": "",
        }

        protected = self._protected(guild, member)
        if protected:
            record["result"] = f"not removed ({protected}), message deleted"
            botlog.decision("honeypot", f"{botlog.who(member)} posted in the trap but is {protected}; message deleted only")
            embed = discord.Embed(
                title="Trap Channel: Message Deleted",
                color=discord.Color.orange(),
                timestamp=datetime.now(timezone.utc),
            )
            embed.add_field(name="Member", value=f"{member.mention} ({member}, `{member.id}`)", inline=False)
            embed.add_field(
                name="Detail",
                value=(f"They are {protected}, so I only deleted the message. If their account has been "
                       "hacked, deal with it by hand."),
                inline=False,
            )
            await send_log(log_channel_id(), guild, embed)
            self._remember(record)
            return record

        dm_sent = False
        removed = False
        problem = ""
        if self._above_me(guild, member):
            problem = "their highest role is level with or above mine, so Discord won't let me remove them"
        else:
            dm_sent = await self._dm(guild, member)
            # 17 Oct 2026: a hacked account is a victim, so this ban is never
            # added to CrossBan, the ban list shared with other servers.
            note_ban(member.id, share=False)
            try:
                await guild.ban(
                    member,
                    reason=f"Posted in the trap channel (looks like a hacked account). Mode: {mode}"[:512],
                    delete_message_seconds=hours * 3600,
                )
                removed = True
            except discord.Forbidden as error:
                problem = "Discord refused (I need Ban Members, and my role must be above theirs)"
                botlog.problem(f"Honeypot: could not ban {botlog.who(member)}", error)
            except discord.HTTPException as error:
                problem = f"Discord gave an error: {error}"
                botlog.problem(f"Honeypot: could not ban {botlog.who(member)}", error)

        unban_note = ""
        if removed and mode == "kick":
            if await self._unban(guild, member.id):
                unban_note = "They can rejoin once their account is safe."
            else:
                hconf().setdefault("pending_unbans", []).append(
                    {"guild_id": guild.id, "user_id": member.id, "tries": 1})
                unban_note = ("Lifting the ban failed, so for now they are still banned. "
                              "I'll keep trying every minute.")

        if removed:
            record["result"] = "kicked" if mode == "kick" else "banned"
            if mode == "kick" and unban_note.startswith("Lifting"):
                record["result"] = "kicked (ban not lifted yet)"
            hconf()["caught_total"] = int(hconf().get("caught_total") or 0) + 1
        else:
            record["result"] = "NOT removed: " + problem
        botlog.decision(
            "honeypot",
            f"{botlog.who(member)} posted in the trap: {record['result']}. DM sent: {dm_sent}. "
            f"Message: {content[:300]!r}",
        )

        embed = discord.Embed(
            title="Hacked Account Caught" if removed else "Trap Channel: Could Not Remove",
            color=discord.Color.red() if not removed else discord.Color.dark_red(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="Member", value=f"{member.mention} ({member}, `{member.id}`)", inline=False)
        created = getattr(member, "created_at", None)
        if created is not None:
            embed.add_field(name="Account made", value=f"<t:{int(created.timestamp())}:R>", inline=True)
        if removed:
            embed.add_field(
                name="What I did",
                value=("Kicked" if mode == "kick" else "Banned")
                + f", and deleted their messages from the last {hours_text(hours)}. " + unban_note,
                inline=False,
            )
            embed.add_field(name="DM", value="Sent" if dm_sent else "Could not be sent (their DMs are closed)",
                            inline=True)
        else:
            embed.add_field(name="Problem", value=f"I couldn't remove them: {problem}. A staff member should "
                                                   "deal with them by hand.", inline=False)
        shown = content[:500] or "(no text)"
        if attachments:
            shown += f"\n+ {attachments} attachment(s)"
        embed.add_field(name="What they posted", value=shown[:1024], inline=False)
        await send_log(log_channel_id(), guild, embed)
        self._remember(record)
        return record

    def _remember(self, record: dict) -> None:
        recent = hconf().setdefault("recent", [])
        recent.append(record)
        del recent[:-RECENT_KEPT]
        save_data(data)

    # ---- kick-mode bans that could not be lifted at once ----------------------

    # Tries again to lift the bans that should be over.
    async def retry_due_unbans(self) -> int:
        pending = hconf().setdefault("pending_unbans", [])
        if not pending:
            return 0
        finished = 0
        for item in list(pending):
            guild = self.bot.get_guild(item.get("guild_id"))
            done = False
            if guild is None:
                done = True
            elif await self._unban(guild, item["user_id"]):
                done = True
                botlog.decision("honeypot", f"lifted the trap ban on user {item['user_id']} at the next try")
            else:
                item["tries"] = int(item.get("tries") or 0) + 1
                if item["tries"] >= UNBAN_TRIES:
                    done = True
                    embed = discord.Embed(
                        title="Trap Channel: Ban Could Not Be Lifted",
                        color=discord.Color.red(),
                        timestamp=datetime.now(timezone.utc),
                    )
                    embed.add_field(name="Member", value=f"<@{item['user_id']}> (`{item['user_id']}`)", inline=False)
                    embed.add_field(
                        name="Detail",
                        value=("The trap is set to kick, but I couldn't lift their ban after "
                               f"{UNBAN_TRIES} tries. Unban them by hand with `/cs mod unban`."),
                        inline=False,
                    )
                    await send_log(log_channel_id(), guild, embed)
            if done:
                pending.remove(item)
                finished += 1
        save_data(data)
        return finished

    @tasks.loop(seconds=60)
    async def retry_unbans(self):
        # 10 Nov 2026 sweep: an error that escapes a tasks.loop stops it for
        # good without a word. Logged, and the next pass runs as normal.
        try:
            await self.retry_due_unbans()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Honeypot: lifting the waiting trap bans failed this time", error)

    @retry_unbans.before_loop
    async def _before_retry(self):
        await self.bot.wait_until_ready()

    # ---- making the channel by itself, once ------------------------------------

    @commands.Cog.listener()
    async def on_ready(self):
        await self.make_once()

    # Makes the trap channel once.
    async def make_once(self):
        c = hconf()
        if c.get("auto_made"):
            return
        for guild in self.bot.guilds:
            if guild.get_channel(c.get("channel_id") or 0) is not None:
                c["auto_made"] = True
                save_data(data)
                return
        role_id = data["verification"]["config"].get("verified_role_id")
        guild = next((g for g in self.bot.guilds if role_id and g.get_role(role_id) is not None), None)
        if guild is None and len(self.bot.guilds) == 1:
            guild = self.bot.guilds[0]
        if guild is None:
            botlog.event("Honeypot: the trap channel was not made by itself. Run /cs automod honeypot.")
            return
        # Marked first, so a failure here is not repeated on every restart.
        c["auto_made"] = True
        save_data(data)
        try:
            channel = await make_channel(guild)
        except discord.HTTPException as error:
            botlog.problem(
                "Honeypot: could not make the trap channel (the bot needs Manage Channels). "
                "Run /cs automod honeypot after fixing it",
                error,
            )
            return
        c["enabled"] = True
        c.setdefault("action", DEFAULT_ACTION)
        c.setdefault("delete_hours", DEFAULT_DELETE_HOURS)
        save_data(data)
        embed = discord.Embed(
            title="Trap Channel Made",
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc),
            description=(f"I made {channel.mention} at the top of the channel list. Anyone who types in it is "
                         "kicked and their messages from the last hour are deleted, which catches hacked "
                         "accounts spamming the server. Change it with `/cs automod honeypot`."),
        )
        problems = setup_problems(guild, channel)
        if problems:
            embed.add_field(name="Needs fixing", value="\n".join(f"- {p}" for p in problems)[:1024], inline=False)
        await send_log(log_channel_id(), guild, embed)

    # The trap channel was deleted: turns the trap off and tells staff.
    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        c = hconf()
        if not c.get("channel_id") or getattr(channel, "id", None) != c["channel_id"]:
            return
        was_on = c.get("enabled")
        c["enabled"] = False
        c["channel_id"] = None
        c["warning_message_id"] = None
        save_data(data)
        botlog.decision("honeypot", "the trap channel was deleted, so the trap is off")
        if was_on:
            embed = discord.Embed(
                title="Trap Channel Deleted",
                color=discord.Color.orange(),
                timestamp=datetime.now(timezone.utc),
                description="The trap channel was deleted, so the trap is off. "
                            "Run `/cs automod honeypot` to make a new one.",
            )
            await send_log(log_channel_id(), channel.guild, embed)

    # ---- commands ---------------------------------------------------------------

    @automod_group.command(
        name="honeypot",
        description="Set up the hacked account trap",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        turn_on="False turns the trap off",
        action="Kick (can rejoin) or ban",
        delete_hours="Hours of messages to delete (1-168)",
        channel="Use this channel as the trap",
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Kick (they can rejoin) - recommended", value="kick"),
        app_commands.Choice(name="Ban (they stay banned)", value="ban"),
    ])
    async def honeypot(
        self,
        interaction: discord.Interaction,
        turn_on: bool = True,
        action: app_commands.Choice[str] = None,
        delete_hours: app_commands.Range[int, 1, MAX_DELETE_HOURS] = None,
        channel: discord.TextChannel = None,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        c = hconf()

        if not turn_on:
            c["enabled"] = False
            c["auto_made"] = True
            save_data(data)
            current = guild.get_channel(c.get("channel_id") or 0)
            text = "The trap is **off**."
            if current is not None:
                text += (f" {current.mention} is still there with its warning. Delete it, or run this command "
                         "again to turn the trap back on.")
            botlog.decision("honeypot", f"{botlog.who(interaction.user)} turned the trap off")
            await interaction.followup.send(text, ephemeral=True)
            return

        if action is not None:
            c["action"] = action.value
        if delete_hours is not None:
            c["delete_hours"] = int(delete_hours)
        c.setdefault("action", DEFAULT_ACTION)
        c.setdefault("delete_hours", DEFAULT_DELETE_HOURS)

        target = channel or guild.get_channel(c.get("channel_id") or 0)
        try:
            if target is None:
                target = await make_channel(guild)
                made = f"Made {target.mention} at the top of the channel list."
            else:
                if channel is not None and channel.id != c.get("channel_id"):
                    for who, overwrite in channel_overwrites(guild).items():
                        current = target.overwrites_for(who)
                        current.update(**dict(overwrite))
                        await target.set_permissions(who, overwrite=current, reason="Trap channel for hacked accounts")
                await post_warning(target)
                made = f"The trap is {target.mention}. I posted the warning in it again."
        except discord.HTTPException as error:
            botlog.problem("Honeypot: /cs automod honeypot failed", error)
            await interaction.followup.send(
                "I couldn't do that. I need the Manage Channels permission, and to be able to send messages "
                f"in the channel. Discord said: `{error}`",
                ephemeral=True,
            )
            return

        c["channel_id"] = target.id
        c["enabled"] = True
        c["auto_made"] = True
        save_data(data)
        botlog.decision(
            "honeypot",
            f"{botlog.who(interaction.user)} set the trap: #{target.name}, {c['action']}, {c['delete_hours']}h",
        )
        what = "kicked (they can rejoin)" if c["action"] == "kick" else "banned"
        lines = [
            made,
            f"Anyone who types in it is **{what}**, and their messages from the last "
            f"**{hours_text(int(c['delete_hours']))}** are deleted in every channel.",
            "Admins and staff are never removed. Their message is just deleted.",
        ]
        problems = setup_problems(guild, target)
        if problems:
            lines += ["", "**Needs fixing:**"] + [f"- {p}" for p in problems]
        await interaction.followup.send("\n".join(lines)[:1900], ephemeral=True)

    # Command: is the trap on, and what does it do.
    @automod_group.command(name="honeypotstatus", description="Trap channel status")
    @staff_check()
    async def honeypotstatus(self, interaction: discord.Interaction):
        guild = interaction.guild
        c = hconf()
        channel = guild.get_channel(c.get("channel_id") or 0)
        if channel is None:
            await interaction.response.send_message(
                "There's no trap channel. An admin can make one with `/cs automod honeypot`.", ephemeral=True)
            return
        what = "kicked (they can rejoin)" if action() == "kick" else "banned"
        lines = [
            f"**Trap channel:** {channel.mention}, **{'on' if c.get('enabled') else 'off'}**",
            f"**What happens:** {what}, messages from the last {hours_text(delete_hours())} deleted",
            f"**Caught so far:** {int(c.get('caught_total') or 0)}",
        ]
        pending = [p for p in c.get("pending_unbans", []) if p.get("guild_id") == guild.id]
        if pending:
            lines.append(f"**Kick bans still to lift:** {len(pending)} (tried every minute)")
        problems = setup_problems(guild, channel)
        if problems:
            lines += ["", "**Needs fixing:**"] + [f"- {p}" for p in problems]
        recent = list(reversed(c.get("recent", [])))[:10]
        if recent:
            lines += ["", "**Last caught:**"]
            for r in recent:
                lines.append(f"<@{r['user_id']}> ({r.get('name', '?')}) <t:{int(r['at'])}:R>: {r.get('result', '')}")
        await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Honeypot(bot)
    await bot.add_cog(cog)
    # The two commands sit in automod_group, which is parented to /cs, so
    # discord.py never binds them to this cog by itself. Bind only this cog's
    # own commands (automod.py binds its own the same way).
    for command in automod_group.walk_commands():
        if getattr(command.callback, "__qualname__", "").startswith("Honeypot."):
            command.binding = cog
