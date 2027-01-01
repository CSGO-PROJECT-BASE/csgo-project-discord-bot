"""
Content creators (added 1 October 2026).

A channel only verified players can see, with two buttons:

    "I'm a content creator"       "I'm not a content creator"

A player who says they are a creator is asked whether they want a creator
code (a custom friend code, such as FOXIE, that new players type into the
launcher). If they do, a short form asks for the link to where they post
(several links are fine, one per line: YouTube, Twitch, TikTok and so on).
The bot then opens a ticket through the normal ticket system
(cogs/tickets.py) called creator-0042, holding everything they gave plus the
Steam account the bot has on file for them, and pings staff. Staff check the
link, make the code in the admin launcher (Creator Codes), and tell the
player in the ticket.

The bot never makes a code by itself: a person always checks first.

The channel is made by the bot the first time it starts with this file in
place (once verification is set up, so there is a Verified role to show it
to). /cs creator setup makes or re-posts it by hand.
"""
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

import botlog
from storage import data, save_data
from shared import cs, staff_check
from cogs.tickets import open_ticket, TicketError

creator_group = app_commands.Group(name="creator", description="Content creators", parent=cs)

CHANNEL_NAME = "content-creators"
# The host's rule for a creator code (launcher, inventory_repository.cpp):
# 3 to 16 letters and numbers.
CODE_RE = re.compile(r"^[A-Za-z0-9]{3,16}$")
# How long after a request someone can send another one (their first ticket
# must also be closed). Stops one person filling the ticket list.
REQUEST_AGAIN_HOURS = 24

PLATFORMS = (
    ("youtube.com", "YouTube"), ("youtu.be", "YouTube"), ("twitch.tv", "Twitch"),
    ("tiktok.com", "TikTok"), ("kick.com", "Kick"), ("x.com", "X (Twitter)"),
    ("twitter.com", "X (Twitter)"), ("instagram.com", "Instagram"),
    ("facebook.com", "Facebook"), ("fb.gg", "Facebook"), ("trovo.live", "Trovo"),
    ("rumble.com", "Rumble"), ("bilibili.com", "Bilibili"), ("vk.com", "VK"),
)


def cconf() -> dict:
    return data["creators"]["config"]


def answers() -> dict:
    return data["creators"]["answers"]


def clean_link(raw: str) -> str | None:
    """A tidy https link, or None when what they typed is not a link."""
    text = (raw or "").strip()
    if not text or " " in text or len(text) > 300:
        return None
    if not re.match(r"^https?://", text, re.IGNORECASE):
        text = "https://" + text
    try:
        parts = urlparse(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if "." not in host or not re.match(r"^[a-z0-9.-]+$", host) or host.startswith(".") or host.endswith("."):
        return None
    # A bare site with no channel on the end (https://youtube.com) is no use.
    if not parts.path.strip("/") and not parts.query:
        return None
    return text


# A creator can list several places (YouTube, Twitch, TikTok...) in the one
# box, one per line or with spaces or commas between them.
MAX_LINKS = 6


def clean_links(raw: str) -> tuple:
    """(tidy links in the order typed, the pieces that were not links).
    Pieces are split on new lines, spaces, commas and semicolons; the same
    link twice counts once."""
    links, bad = [], []
    for piece in re.split(r"[\s,;]+", raw or ""):
        piece = piece.strip().strip("<>")
        if not piece:
            continue
        link = clean_link(piece)
        if link is None:
            bad.append(piece)
        elif link.lower().rstrip("/") not in [seen.lower().rstrip("/") for seen in links]:
            links.append(link)
    return links, bad


def platform_of(link: str) -> str:
    host = (urlparse(link).hostname or "").lower()
    for domain, name in PLATFORMS:
        if host == domain or host.endswith("." + domain):
            return name
    return "Other"


def is_verified(member) -> bool:
    """True when verification is not set up, or the member holds Verified."""
    role_id = data["verification"]["config"].get("verified_role_id")
    if not role_id:
        return True
    return any(role.id == role_id for role in getattr(member, "roles", []))


def record_answer(member, creator: bool) -> dict:
    entry = answers().setdefault(str(member.id), {})
    entry["creator"] = creator
    entry["answered_at"] = time.time()
    if not creator:
        entry["wants_code"] = None
    save_data(data)
    botlog.decision(
        "creators", f"{botlog.who(member)} said they are {'a content creator' if creator else 'not a content creator'}"
    )
    return entry


def why_cannot_request(member) -> str | None:
    """Text for the member when they cannot ask for a code right now."""
    for channel_id, ticket in data["open_tickets"].items():
        if ticket.get("user_id") == member.id and ticket.get("kind") == "creator":
            if member.guild.get_channel(int(channel_id)) is not None:
                return f"You already have a creator code request open: <#{channel_id}>. Staff will answer you there."
    entry = answers().get(str(member.id)) or {}
    wait_until = (entry.get("requested_at") or 0) + REQUEST_AGAIN_HOURS * 3600
    if wait_until > time.time():
        return (
            "You asked for a creator code not long ago. "
            f"You can send another request <t:{int(wait_until)}:R>. If something was wrong with the "
            "first one, open a support ticket instead."
        )
    return None


async def _reply(interaction: discord.Interaction, text: str, view=None) -> None:
    """Answer privately, whether or not the interaction was answered already."""
    kwargs = {"ephemeral": True}
    if view is not None:
        kwargs["view"] = view
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, **kwargs)
        else:
            await interaction.response.send_message(text, **kwargs)
    except discord.HTTPException as error:
        botlog.swallowed("creators: answering the member", error)


# ---------------------------------------------------------------------------
# The form
# ---------------------------------------------------------------------------

# The form a content creator fills in.
class CreatorLinkModal(discord.ui.Modal, title="Creator code request"):
    link = discord.ui.TextInput(
        label="Links to where you post (one per line)",
        placeholder="https://youtube.com/@yourchannel\nhttps://twitch.tv/yourname",
        style=discord.TextStyle.paragraph,
        required=True,
        min_length=6,
        max_length=900,
        custom_id="link",
    )
    wanted_code = discord.ui.TextInput(
        label="Code you'd like (optional)",
        placeholder="3 to 16 letters and numbers, for example FOXIE",
        style=discord.TextStyle.short,
        required=False,
        max_length=16,
        custom_id="wanted_code",
    )

    def __init__(self):
        super().__init__(custom_id="cscreator:form")

    async def on_submit(self, interaction: discord.Interaction):
        await submit_request(interaction, self.link.value, self.wanted_code.value)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        reference = botlog.new_reference()
        botlog.problem(f"Creator code form failed for {botlog.who(interaction.user)}, reference {reference}", error)
        await _reply(
            interaction,
            f"Something went wrong sending your request. Please tell staff and quote reference `{reference}`.",
        )


async def submit_request(interaction: discord.Interaction, raw_link: str, raw_code: str) -> None:
    """Check what they typed and open the creator code ticket."""
    member = interaction.user
    guild = interaction.guild
    if guild is None or getattr(member, "guild", None) is None:
        await _reply(interaction, "Please use this inside the CS:GO Project server.")
        return

    links, bad = clean_links(raw_link)
    if bad or not links:
        botlog.decision(
            "creators", f"refused the links from {botlog.who(member)}: {raw_link!r} (not links: {bad!r})"
        )
        which = ""
        if bad and links:
            shown = ", ".join(f"`{piece[:60]}`" for piece in bad[:3])
            which = f" The part I couldn't read was: {shown}."
        await _reply(
            interaction,
            "That doesn't look like a link to a channel or page." + which + " Press **Yes, I'd like a code** "
            "again and paste the full link, for example `https://youtube.com/@yourchannel` or "
            "`https://twitch.tv/yourname`. If you post in more than one place, put each link on its own line.",
        )
        return
    if len(links) > MAX_LINKS:
        botlog.decision("creators", f"refused {len(links)} links from {botlog.who(member)}: more than {MAX_LINKS}")
        await _reply(
            interaction,
            f"That's {len(links)} links, and the most I can take is {MAX_LINKS}. Press **Yes, I'd like a code** "
            "again and give your main ones. You can tell staff about the rest in the ticket.",
        )
        return
    link = links[0]

    wanted = (raw_code or "").strip().upper()
    if wanted and not CODE_RE.match(wanted):
        botlog.decision("creators", f"refused the wanted code from {botlog.who(member)}: {raw_code!r}")
        await _reply(
            interaction,
            "A creator code is 3 to 16 letters and numbers, with no spaces or symbols. Press "
            "**Yes, I'd like a code** again and try another one, or leave that box empty.",
        )
        return

    blocked = why_cannot_request(member)
    if blocked:
        await _reply(interaction, blocked)
        return

    # Making a channel can take longer than the three seconds Discord allows
    # for an answer, so say "working on it" first.
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
    except discord.HTTPException as error:
        botlog.swallowed("creators: acknowledging the form", error)

    platform = platform_of(link)
    places = [{"link": each, "platform": platform_of(each)} for each in links]
    # One line per place. Kept under Discord's 1024 characters for a field.
    where_lines, used = [], 0
    for place in places:
        line = f"{place['platform']}: {place['link']}"
        if used + len(line) + 1 > 980:
            where_lines.append(f"...and {len(places) - len(where_lines)} more, listed in the bot's records")
            break
        where_lines.append(line)
        used += len(line) + 1
    player = data["players"].get(str(member.id)) or {}
    steam_id = player.get("steam_id")
    if steam_id:
        proven = "proven through the launcher" if player.get("steam_link_verified") else "typed in by them, not proven"
        name = player.get("cs_name") or player.get("steam_name") or "name not known"
        steam_text = f"`{steam_id}` ({name}; {proven})\nhttps://steamcommunity.com/profiles/{steam_id}"
    else:
        steam_text = "None on file. Ask them for it: the code has to belong to a Steam account."

    fields = [
        ("Player", f"{member.mention} ({member}, `{member.id}`)"),
        ("Where they post" + (f" ({len(places)} places)" if len(places) > 1 else ""), "\n".join(where_lines)),
        ("Code they'd like", f"`{wanted}`" if wanted else "No preference"),
        ("Steam account on file", steam_text),
        (
            "For staff",
            "1. Open each link and check it really is theirs (ask them to put a word you choose in their "
            "channel description if you're not sure).\n"
            "2. If it's fine, make the code in the admin launcher under Creator Codes, for the Steam account above.\n"
            "3. Tell them the code here, then close the ticket.",
        ),
    ]
    try:
        channel, number = await open_ticket(
            guild,
            member,
            kind="creator",
            name_prefix="creator",
            title="Creator code request",
            description=(
                f"{member.mention} would like a creator code. A staff member will check the details below "
                "and answer here. Nothing else is needed from you for now."
            ),
            fields=fields,
            log_title="Creator Code Request Opened",
            extra={"link": link, "platform": platform, "links": places, "wanted_code": wanted},
        )
    except TicketError as error:
        await _reply(interaction, error.text + (f" {error.channel.mention}" if error.channel else ""))
        return

    entry = answers().setdefault(str(member.id), {})
    entry.update({
        "creator": True,
        "wants_code": True,
        "link": link,
        "platform": platform,
        "links": places,
        "wanted_code": wanted,
        "ticket_number": number,
        "requested_at": time.time(),
    })
    save_data(data)
    botlog.decision(
        "creators",
        f"opened creator code request #{number:04d} for {botlog.who(member)}: links {', '.join(links)}, "
        f"wanted code {wanted or 'none'}, Steam {steam_id or 'none on file'}",
    )
    await _reply(
        interaction,
        f"Thanks! Your request is in {channel.mention}. Staff will check your link and answer you there.",
    )


# ---------------------------------------------------------------------------
# Buttons
# ---------------------------------------------------------------------------

class CodeOfferView(discord.ui.View):
    """"Do you want a creator code?" Shown privately after "I'm a content
    creator". Persistent, so the buttons still work after a bot restart."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Yes, I'd like a code", style=discord.ButtonStyle.success, custom_id="cscreator:code_yes")
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_verified(interaction.user):
            await _reply(interaction, "You need to be verified first. Head to the verify channel.")
            return
        blocked = why_cannot_request(interaction.user)
        if blocked:
            await _reply(interaction, blocked)
            return
        await interaction.response.send_modal(CreatorLinkModal())

    @discord.ui.button(label="No thanks", style=discord.ButtonStyle.secondary, custom_id="cscreator:code_no")
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = answers().setdefault(str(interaction.user.id), {})
        entry["wants_code"] = False
        save_data(data)
        botlog.decision("creators", f"{botlog.who(interaction.user)} does not want a creator code")
        await _reply(
            interaction,
            "No problem. If you change your mind, press **I'm a content creator** again any time.",
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await _view_error(interaction, error, "creator code question")


# The buttons under the creators message.
class CreatorPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="I'm a content creator", style=discord.ButtonStyle.primary, custom_id="cscreator:yes")
    async def creator(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_verified(interaction.user):
            await _reply(interaction, "You need to be verified first. Head to the verify channel.")
            return
        record_answer(interaction.user, True)
        await _reply(
            interaction,
            "Nice, thanks for telling us!\n\n**Would you like a creator code?** It's your own code "
            "(for example `FOXIE`) that new players can type into the launcher, so we can see who you "
            "brought in. You'll be asked for the link to where you post, and staff will check it "
            "before making the code.",
            view=CodeOfferView(),
        )

    @discord.ui.button(label="I'm not a content creator", style=discord.ButtonStyle.secondary, custom_id="cscreator:no")
    async def not_creator(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_verified(interaction.user):
            await _reply(interaction, "You need to be verified first. Head to the verify channel.")
            return
        record_answer(interaction.user, False)
        await _reply(interaction, "Got it, thanks. If that ever changes, come back and press the other button.")

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await _view_error(interaction, error, "content creator panel")


async def _view_error(interaction: discord.Interaction, error: Exception, what: str) -> None:
    reference = botlog.new_reference()
    botlog.problem(f"The {what} failed for {botlog.who(interaction.user)}, reference {reference}", error)
    await _reply(interaction, f"Something went wrong. Please tell staff and quote reference `{reference}`.")


# ---------------------------------------------------------------------------
# The channel and its panel
# ---------------------------------------------------------------------------

def panel_embed() -> discord.Embed:
    return discord.Embed(
        title="Are you a content creator?",
        colour=discord.Color.blurple(),
        description=(
            "Do you make videos, stream or post clips? Let us know with the buttons below.\n\n"
            "Creators can ask for a **creator code**: your own code that new players type into the "
            "launcher when they join. You'll be asked for the link to where you post, and a staff "
            "member checks it before the code is made.\n\n"
            "Only you can see your answer."
        ),
    )


def channel_overwrites(guild) -> dict:
    """Verified players can read the channel and press the buttons; nobody
    can type in it. Without a Verified role (verification not set up) the
    channel stays hidden from everyone but staff."""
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


async def post_panel(channel) -> None:
    """Post the panel, taking the old one away first."""
    c = cconf()
    old = c.get("panel_message_id")
    old_channel = channel.guild.get_channel(c.get("channel_id") or 0)
    if old and old_channel is not None:
        try:
            await old_channel.get_partial_message(old).delete()
        except discord.HTTPException as error:
            botlog.swallowed("creators: removing the old panel", error)
    message = await channel.send(embed=panel_embed(), view=CreatorPanelView())
    c["channel_id"] = channel.id
    c["panel_message_id"] = message.id
    save_data(data)
    botlog.decision("creators", f"posted the content creator panel in #{channel.name}")


async def make_channel(guild):
    """Make the creators channel and post the panel. Returns the channel."""
    channel = await guild.create_text_channel(
        CHANNEL_NAME,
        topic="Tell us if you make content, and ask for a creator code.",
        overwrites=channel_overwrites(guild),
        reason="Content creator channel",
    )
    botlog.decision("creators", f"made the channel #{channel.name} in {guild.name}")
    await post_panel(channel)
    return channel


# The part for content creators: asking for the role, staff saying yes or no,
# and their list.
class Creators(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(CreatorPanelView())
        self.bot.add_view(CodeOfferView())

    @commands.Cog.listener()
    async def on_ready(self):
        """Make the channel by itself, once, in the server that has the
        Verified role."""
        c = cconf()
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
            botlog.event(
                "Creators: the channel was not made yet because verification is not set up "
                "(no Verified role). Run /cs creator setup once it is."
            )
            return
        # Marked first, so a failure here is not repeated on every restart.
        c["auto_made"] = True
        save_data(data)
        try:
            await make_channel(guild)
        except discord.HTTPException as error:
            botlog.problem(
                "Creators: could not make the content creators channel "
                "(the bot needs Manage Channels). Run /cs creator setup after fixing it",
                error,
            )

    # ---- commands -----------------------------------------------------------

    # Command: posts the creators buttons and says where the requests go.
    @creator_group.command(name="setup", description="Make the creators channel")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(channel="Use this channel instead")
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        c = cconf()
        target = channel or guild.get_channel(c.get("channel_id") or 0)
        try:
            if target is None:
                target = await make_channel(guild)
                text = f"Made {target.mention} and posted the buttons. Only verified players can see it."
            else:
                await post_panel(target)
                text = f"Buttons posted in {target.mention}."
        except discord.HTTPException as error:
            botlog.problem("Creators: /cs creator setup failed", error)
            await interaction.followup.send(
                "I couldn't do that. I need the Manage Channels permission, and to be able to send "
                f"messages in the channel. Discord said: `{error}`",
                ephemeral=True,
            )
            return
        c["auto_made"] = True
        save_data(data)
        if not data["verification"]["config"].get("verified_role_id"):
            text += "\nVerification isn't set up, so there's no Verified role to show the channel to yet."
        await interaction.followup.send(text, ephemeral=True)

    # Command: lists every creator.
    @creator_group.command(name="list", description="Who said they are a content creator")
    @staff_check()
    async def list_cmd(self, interaction: discord.Interaction):
        rows = [(uid, a) for uid, a in answers().items() if a.get("creator")]
        if not rows:
            await interaction.response.send_message("Nobody has said they're a content creator yet.", ephemeral=True)
            return
        rows.sort(key=lambda row: row[1].get("answered_at") or 0, reverse=True)
        lines = []
        for uid, entry in rows[:25]:
            line = f"<@{uid}>"
            if entry.get("link"):
                # Older requests hold one link; newer ones a list of places.
                every = [place["link"] for place in entry.get("links") or []] or [entry["link"]]
                line += ": " + " ".join(f"<{each}>" for each in every)
                if entry.get("wanted_code"):
                    line += f" (asked for `{entry['wanted_code']}`)"
            elif entry.get("wants_code") is False:
                line += ": no code wanted"
            else:
                line += ": hasn't asked for a code"
            lines.append(line)
        not_creators = sum(1 for a in answers().values() if a.get("creator") is False)
        more = f"\n...and {len(rows) - 25} more." if len(rows) > 25 else ""
        embed = discord.Embed(
            title=f"Content creators ({len(rows)})",
            description="\n".join(lines) + more,
            colour=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_footer(text=f"{not_creators} said they are not content creators")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup_cog(bot: commands.Bot):
    cog = Creators(bot)
    await bot.add_cog(cog)
    # creator_group is parented to /cs from outside the cog, so its commands
    # are bound by hand (see the note in cogs/automod.py).
    for command in creator_group.walk_commands():
        command.binding = cog
