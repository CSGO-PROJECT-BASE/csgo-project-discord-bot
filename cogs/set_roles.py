"""
The #set-roles channel (added 4 October 2026).

A channel verified players can see, with one button for each kind of ping.
Pressing a button gives the role; pressing it again takes it away. Only the
player sees the bot's answer.

    Updates              pinged by the bot the moment a new game update is
                         published (cogs/live_info.py watches for it)
    PUG Notifications    pinged by the bot when a match is close to filling
    League     pinged by the bot when a league team starts searching
    Giveaways            pinged when a giveaway starts (/cs giveaway start)
    Events               tournaments, majors and community nights (staff ping it)
    Looking to Play      a role PLAYERS may ping when they want people to
                         queue with (the only one of these anyone can mention)

One more button, "Hide my region", is for the continent roles the bot gives
from the launcher (cogs/live_info.py): press it and the region role is taken
away and not given back; press it again to have it back.

The roles are made by the bot the first time they are needed, with those
exact names. A role that already exists with the same name is used as it is.
The bot's own role must sit ABOVE them in Server Settings, Roles.

Other cogs ask this file for a ping:  set_roles.ping_for(guild, "updates")
returns the role mention to put at the start of a message, or "" when the
role does not exist yet, so a ping can never fail a post.

Commands (administrators):
  /cs setroles setup    make the channel (or use one you pick) and post the buttons
  /cs setroles status   the roles, how many members hold each, anything wrong
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data
from shared import cs

setroles_group = app_commands.Group(name="setroles", description="The set-roles channel", parent=cs)

CHANNEL_NAME = "set-roles"

# key, role name, button label, emoji, what it is for, can members ping it
ROLE_DEFS = (
    ("updates", "Updates", "Updates", "\U0001F4E2",
     "Pinged the moment a new game update is out.", False),
    ("pugs", "PUG Notifications", "Match pings", "\U0001F3AE",
     "Pinged when players are searching and a match is close to filling.", False),
    ("league", "League", "League", "\U0001F3C6",
     "Pinged when a league team starts searching, so your team can hop on and play them.", False),
    ("giveaways", "Giveaways", "Giveaways", "\U0001F381",
     "Pinged when a giveaway starts.", False),
    ("events", "Events", "Events", "\U0001F4C5",
     "Pinged for tournaments, majors and community nights.", False),
    ("lfp", "Looking to Play", "Looking to Play", "\U0001F91D",
     "Anyone can ping this role when they want people to queue with.", True),
)
ROLE_KEYS = tuple(d[0] for d in ROLE_DEFS)


def conf() -> dict:
    section = data.setdefault("set_roles", {})
    section.setdefault("channel_id", None)
    section.setdefault("panel_message_id", None)
    section.setdefault("auto_made", False)
    section.setdefault("role_ids", {})
    # Discord ids (str) of members who pressed "Hide my region".
    section.setdefault("region_hidden", [])
    return section


def _definition(key: str):
    return next((d for d in ROLE_DEFS if d[0] == key), None)


def role_for(guild, key: str):
    """The role for this key if it exists (remembered id first, then by its
    exact name). Never makes one."""
    if guild is None:
        return None
    definition = _definition(key)
    if definition is None:
        return None
    role = guild.get_role(conf()["role_ids"].get(key) or 0)
    if role is None:
        role = discord.utils.get(guild.roles, name=definition[1])
        if role is not None:
            conf()["role_ids"][key] = role.id
            save_data(data)
    return role


async def ensure_role(guild, key: str):
    """The role for this key, made if it does not exist."""
    role = role_for(guild, key)
    if role is not None:
        return role
    definition = _definition(key)
    role = await guild.create_role(name=definition[1], mentionable=definition[5], reason="Set-roles channel")
    conf()["role_ids"][key] = role.id
    save_data(data)
    botlog.decision("set-roles", f"made the role {definition[1]} in {guild.name}")
    return role


def ping_for(guild, key: str) -> str:
    """The mention to start a message with, or "" when there is no role."""
    role = role_for(guild, key)
    return role.mention if role is not None else ""


def allowed(guild, key: str) -> discord.AllowedMentions:
    """Lets exactly this one role be pinged by a message, and nothing else."""
    role = role_for(guild, key)
    return discord.AllowedMentions(everyone=False, users=False, roles=[role] if role is not None else False)


def region_hidden(user_id) -> bool:
    return str(user_id) in conf()["region_hidden"]


def is_verified(member) -> bool:
    """Same rule as the creators channel: with verification set up, only
    verified players may use the buttons."""
    role_id = data["verification"]["config"].get("verified_role_id")
    if not role_id:
        return True
    return any(r.id == role_id for r in getattr(member, "roles", []))


async def _reply(interaction: discord.Interaction, text: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as error:
        botlog.swallowed("set-roles: answering the member", error)


# A member presses a role button: gives or takes that role.
async def toggle(interaction: discord.Interaction, key: str) -> None:
    member = interaction.user
    guild = interaction.guild
    if guild is None:
        return
    if not is_verified(member):
        await _reply(interaction, "You need to be verified first. Head to the verify channel.")
        return
    definition = _definition(key)
    try:
        role = await ensure_role(guild, key)
        if role in member.roles:
            await member.remove_roles(role, reason="Set-roles button")
            botlog.decision("set-roles", f"{botlog.who(member)} turned off {definition[1]}")
            await _reply(interaction, f"Done. You no longer have **{definition[1]}**.")
        else:
            await member.add_roles(role, reason="Set-roles button")
            botlog.decision("set-roles", f"{botlog.who(member)} turned on {definition[1]}")
            await _reply(interaction, f"Done. You now have **{definition[1]}**. {definition[4]}")
    except discord.Forbidden as error:
        botlog.problem(f"Set-roles: Discord refused the {definition[1]} role for {botlog.who(member)}", error)
        await _reply(
            interaction,
            "I couldn't change that role. Please tell staff: the bot's role needs to sit above "
            f"**{definition[1]}** in the server's role list.",
        )


class _RoleButton(discord.ui.Button):
    def __init__(self, key: str, label: str, emoji: str, row: int):
        super().__init__(label=label, emoji=emoji, style=discord.ButtonStyle.secondary,
                         custom_id=f"cssetroles:{key}", row=row)
        self.key = key

    async def callback(self, interaction: discord.Interaction):
        await toggle(interaction, self.key)


# The button for one region.
class _RegionButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Hide my region", emoji="\U0001F30D", style=discord.ButtonStyle.secondary,
                         custom_id="cssetroles:region", row=2)

    # A member presses their region: gives it and takes the old one away.
    async def callback(self, interaction: discord.Interaction):
        uid = str(interaction.user.id)
        hidden = conf()["region_hidden"]
        if uid in hidden:
            hidden.remove(uid)
            save_data(data)
            botlog.decision("set-roles", f"{botlog.who(interaction.user)} wants their region role again")
            await _reply(interaction, "Done. Your region role comes back within half an hour "
                                      "(your Discord has to be connected in the launcher).")
            return
        hidden.append(uid)
        save_data(data)
        botlog.decision("set-roles", f"{botlog.who(interaction.user)} hid their region role")
        # Taken away straight away, not at the next sync.
        try:
            from cogs import live_info
            await live_info.remove_region_role(interaction.user)
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("set-roles: taking the region role away", error)
        await _reply(interaction, "Done. Your region role is gone and won't be given back. "
                                  "Press the button again if you change your mind.")


class SetRolesView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for index, (key, _name, label, emoji, _what, _pingable) in enumerate(ROLE_DEFS):
            self.add_item(_RoleButton(key, label, emoji, row=index // 3))
        self.add_item(_RegionButton())

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"A set-roles button failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")


def panel_embed() -> discord.Embed:
    lines = [f"{emoji} **{label}**: {what}" for _key, _name, label, emoji, what, _p in ROLE_DEFS]
    lines.append("\U0001F30D **Hide my region**: the bot gives you a role for your continent once your "
                 "Discord is connected in the launcher. Press this if you'd rather not have it.")
    return discord.Embed(
        title="Pick what you want to be pinged for",
        colour=discord.Color.blurple(),
        description=(
            "Press a button to get that role. Press it again to take it off. Only you see the answer.\n\n"
            + "\n".join(lines)
        ),
    )


def channel_overwrites(guild) -> dict:
    """Verified players can read it and press the buttons; nobody can type."""
    over = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, read_message_history=True
        ),
    }
    verified = guild.get_role(data["verification"]["config"].get("verified_role_id") or 0)
    if verified is not None:
        over[verified] = discord.PermissionOverwrite(
            view_channel=True, read_message_history=True, send_messages=False, add_reactions=False,
            create_public_threads=False, create_private_threads=False,
        )
    staff = guild.get_role(data["config"].get("staff_role_id") or 0)
    if staff is not None:
        over[staff] = discord.PermissionOverwrite(view_channel=True, read_message_history=True)
    return over


# Posts the role buttons, and removes the old ones.
async def post_panel(channel) -> None:
    c = conf()
    old = c.get("panel_message_id")
    old_channel = channel.guild.get_channel(c.get("channel_id") or 0)
    if old and old_channel is not None:
        try:
            await old_channel.get_partial_message(old).delete()
        except discord.HTTPException as error:
            botlog.swallowed("set-roles: removing the old buttons", error)
    for key in ROLE_KEYS:
        try:
            await ensure_role(channel.guild, key)
        except discord.HTTPException as error:
            botlog.problem(f"Set-roles: could not make the role for {key} (the bot needs Manage Roles)", error)
    message = await channel.send(embed=panel_embed(), view=SetRolesView())
    c["channel_id"] = channel.id
    c["panel_message_id"] = message.id
    save_data(data)
    botlog.decision("set-roles", f"posted the buttons in #{channel.name}")


async def make_channel(guild):
    channel = await guild.create_text_channel(
        CHANNEL_NAME,
        topic="Pick what you want to be pinged for.",
        overwrites=channel_overwrites(guild),
        reason="Set-roles channel",
    )
    botlog.decision("set-roles", f"made the channel #{channel.name} in {guild.name}")
    await post_panel(channel)
    return channel


# The part for roles members can pick themselves.
class SetRoles(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(SetRolesView())

    @commands.Cog.listener()
    async def on_ready(self):
        """Make the channel by itself, once, in the server that has the
        Verified role."""
        c = conf()
        if c.get("auto_made"):
            return
        for guild in self.bot.guilds:
            if guild.get_channel(c.get("channel_id") or 0) is not None:
                c["auto_made"] = True
                save_data(data)
                return
        role_id = data["verification"]["config"].get("verified_role_id")
        guild = next((g for g in self.bot.guilds if role_id and g.get_role(role_id) is not None), None)
        if guild is None:
            botlog.event("Set-roles: the channel was not made yet because verification is not set up "
                         "(no Verified role). Run /cs setroles setup once it is.")
            return
        c["auto_made"] = True  # marked first, so a failure is not repeated on every restart
        save_data(data)
        try:
            await make_channel(guild)
        except discord.HTTPException as error:
            botlog.problem("Set-roles: could not make the channel (the bot needs Manage Channels and "
                           "Manage Roles). Run /cs setroles setup after fixing it", error)

    @setroles_group.command(name="setup", description="Make the set-roles channel")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(channel="Use this channel instead")
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        c = conf()
        try:
            target = channel or interaction.guild.get_channel(c.get("channel_id") or 0)
            if target is None:
                target = await make_channel(interaction.guild)
                text = f"Made {target.mention} and posted the buttons. Drag it to where you want it."
            else:
                await post_panel(target)
                text = f"Posted the buttons in {target.mention}."
            c["auto_made"] = True
            save_data(data)
        except discord.HTTPException as error:
            botlog.problem("Set-roles: setup failed", error)
            text = "Discord refused. The bot needs Manage Channels and Manage Roles."
        await interaction.followup.send(text, ephemeral=True)

    # Command: shows whether each role can be given.
    @setroles_group.command(name="status", description="Ping roles and member counts")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        guild = interaction.guild
        lines = []
        for key, name, _label, emoji, _what, _pingable in ROLE_DEFS:
            role = role_for(guild, key)
            if role is None:
                lines.append(f"{emoji} **{name}**: not made yet (it is made the first time someone presses its button)")
            else:
                problem = "" if role < guild.me.top_role else "  ⚠️ the bot's role is below it, so the button fails"
                lines.append(f"{emoji} {role.mention}: {len(role.members)} members{problem}")
        if not guild.me.guild_permissions.mention_everyone:
            lines.append("⚠️ The bot does not have the permission \"Mention everyone, here and all roles\", "
                         "so its pings will not notify anyone. Turn it on for the bot's role.")
        channel = guild.get_channel(conf().get("channel_id") or 0)
        lines.append(f"Channel: {channel.mention}" if channel else "Channel: not made. Run `/cs setroles setup`.")
        lines.append(f"Members hiding their region role: {len(conf()['region_hidden'])}")
        await interaction.response.send_message(
            "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup_cog(bot: commands.Bot):
    cog = SetRoles(bot)
    await bot.add_cog(cog)
    for command in setroles_group.walk_commands():
        command.binding = cog
