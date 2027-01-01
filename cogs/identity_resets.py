"""
Launcher account locks: identity token reset requests (added 14 November 2026).

THE PROBLEM
  Each launcher holds an identity token for the player's Steam account (the
  auth_token in the host's "players" table). A new PC, a fresh Windows or a
  reinstall loses it, and from then on the host refuses that account. The
  launcher now shows a lock screen instead of quietly carrying on, with an
  "Open a ticket" button.

WHAT THIS DOES
  * Every minute it asks the host for new requests (GET /v1/bot/identity/feed).
  * For each one it opens a ticket channel for the player, when their Discord
    account is linked to that Steam account (the launcher's Connect Discord
    button), with everything staff need to decide. With no linked Discord
    account it posts the request in the staff notifications channel instead,
    and the launcher has already told the player to join and give the number.
  * The ticket has two buttons, for staff only:
      Reset token  empties the token on the host, so the next launcher that
                   signs in to the account is given a new one.
      Refuse       closes the request without changing anything.
  * A banned account: staff see it before their yes, the player gets other
    words (cogs/ban_on_request.py).
  * /cs mod resettoken does the same reset without a ticket (cogs/moderation.py).

THE OWNER'S RULE
  Nothing resets by itself. A moderator always checks the request first and
  presses the button or runs the command. Every reset is written on the host
  (identity_resets table), in the bot's log and in the moderation log channel.

WHAT IT NEEDS
  The new CsgoProjectHost.exe (14 Nov 2026), and the host's address and
  password in .env (see host_api.py). Off until then, with one log line.
"""
from __future__ import annotations

from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import botlog
import host_api
from cogs import ban_on_request
from storage import data, save_data, send_log, is_moderator, is_proven_link

CHECK_EVERY_SECONDS = 60
# Kept in data.json under this key: {control message id: request record}.
STORE_KEY = "identity_tickets"
# Finished records are forgotten after this many days.
KEEP_DAYS = 30


def store() -> dict:
    return data.setdefault(STORE_KEY, {})


def is_staff(guild, member) -> bool:
    """The same people /cs staff commands allow: administrators and holders of
    the configured staff role."""
    if member is None or guild is None:
        return False
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and perms.administrator:
        return True
    return is_moderator(guild, member)


def proven_discord_id(steam_id: str) -> str:
    """The Discord account the bot itself knows as linked to this Steam
    account through the launcher, or ""."""
    for uid, player in data.get("players", {}).items():
        if isinstance(player, dict) and player.get("steam_id") == steam_id and is_proven_link(player):
            return str(uid)
    return ""


def _yes_no_unknown(number) -> str:
    try:
        number = int(number)
    except (TypeError, ValueError):
        return "unknown"
    if number < 0:
        return "unknown"
    return "yes" if number > 0 else "no"


def _when(seconds) -> str:
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "unknown"
    return f"<t:{seconds}:R>" if seconds > 0 else "unknown"


def request_fields(ticket: dict, member_id: str) -> list:
    """The facts staff decide on, as (name, value) pairs."""
    steam_id = str(ticket.get("steamId", ""))
    account = ticket.get("accountName") or "(no name)"
    fields = [
        ("Launcher account", f"{account}\nSteam id `{steam_id}`\nhttps://steamcommunity.com/profiles/{steam_id}"),
        ("Steam name the locked launcher sees", ticket.get("steamName") or "(none)"),
    ]
    if member_id:
        how = "through the launcher's Connect Discord button" if ticket.get("discordId") else "in the bot's records"
        fields.append(("Discord", f"<@{member_id}> is linked to this Steam account {how}."))
    else:
        fields.append(("Discord", "No Discord account is linked to this Steam account."))
    fields.append(("What they wrote", ticket.get("note") or "(nothing)"))
    if ticket.get("hadLocalToken"):
        token_text = ("Yes, but a different one. It may be an old copy, or a launcher on another PC. "
                      "Be extra careful: someone else may be using this account.")
    else:
        token_text = "No. That fits a new PC, a fresh Windows, a reinstall or a deleted AppData folder."
    fields.append(("Did the locked launcher have a token saved?", token_text))
    seen = _yes_no_unknown(ticket.get("installSeenWithAccount"))
    others = ticket.get("installOtherAccounts")
    try:
        others_text = "unknown" if int(others) < 0 else str(int(others))
    except (TypeError, ValueError):
        others_text = "unknown"
    fields.append(("This launcher install", f"Signed in to this account before: {seen}\n"
                                            f"Other accounts used on it: {others_text}\n"
                                            f"PC name: {ticket.get('pcName') or 'unknown'}\n"
                                            f"Launcher version: {ticket.get('launcherVersion') or 'unknown'}"))
    fields.append(("Account history", f"Made {_when(ticket.get('accountCreatedAt'))}, "
                                      f"last seen {_when(ticket.get('lastSeenAt'))}\n"
                                      f"Earlier resets: {ticket.get('earlierResets', 'unknown')}"))
    fields.append(("Request sent", _when(ticket.get("createdAt"))))
    return fields


CHECK_TEXT = (
    "Before pressing **Reset token**, make sure this really is the owner of the Steam account above. "
    "After a reset, the next launcher that signs in claims the account, so only press "
    "it when you are sure."
)


async def reset_token(steam_id: str, moderator, ticket_id: str = "") -> tuple[bool, str, dict]:
    """Ask the host to reset the token. Returns (ok, words for staff, answer).
    Shared by the button and /cs mod resettoken."""
    by = f"{moderator} ({moderator.id})"
    ok, answer, problem = await host_api.call(
        "POST", "identity/reset", {"steamId": str(steam_id), "by": by, "id": str(ticket_id or "")})
    if not ok:
        return False, problem, answer
    botlog.decision("identity", f"{by} reset the identity token of {steam_id} ({answer.get('name', '')})"
                                f"{' from request #' + str(ticket_id) if ticket_id else ''}")
    # Every waiting request for this account is answered by this reset.
    for record in store().values():
        if record.get("steam_id") == str(steam_id) and not record.get("done"):
            record["done"] = f"reset by {moderator}"
            record["done_at"] = datetime.now(timezone.utc).isoformat()
    ban_on_request.drop_reasons(store())
    save_data(data)
    return True, "", answer


async def log_reset(guild, moderator, steam_id: str, name: str, reason: str, had_token: bool) -> None:
    embed = discord.Embed(title="Launcher Account Unlocked (Token Reset)", color=discord.Color.orange(),
                          timestamp=datetime.now(timezone.utc))
    embed.add_field(name="Account", value=f"{name or '(no name)'}\n`{steam_id}`", inline=True)
    embed.add_field(name="Moderator", value=moderator.mention, inline=True)
    embed.add_field(name="Reason", value=(reason or "-")[:1000], inline=False)
    if not had_token:
        embed.add_field(name="Note", value="There was no token to reset.", inline=False)
    await send_log(data["config"].get("moderation_log_channel_id"), guild, embed)


class IdentityResetView(discord.ui.View):
    """The staff buttons on a request. Persistent: the request is looked up
    by the message the buttons are on."""

    def __init__(self):
        super().__init__(timeout=None)

    async def _record(self, interaction: discord.Interaction):
        if not is_staff(interaction.guild, interaction.user):
            await interaction.response.send_message("Only staff can do this.", ephemeral=True)
            return None
        record = store().get(str(interaction.message.id))
        if not record:
            await interaction.response.send_message("I have no record of this request any more.", ephemeral=True)
            return None
        if record.get("done"):
            await interaction.response.send_message(f"This request is already finished ({record['done']}).",
                                                    ephemeral=True)
            return None
        return record

    async def _finish_message(self, interaction: discord.Interaction, text: str) -> None:
        try:
            await interaction.message.edit(content=text, view=None)
        except discord.HTTPException as error:
            botlog.swallowed("identity: taking the buttons off a finished request", error)

    # Staff press Reset: lets a player link this PC again.
    @discord.ui.button(label="Reset token", style=discord.ButtonStyle.danger, custom_id="identity_reset_button")
    async def reset(self, interaction: discord.Interaction, button: discord.ui.Button):
        record = await self._record(interaction)
        if record is None:
            return
        if await ban_on_request.show_first(interaction, record):  # banned: staff see it before their yes
            return
        await interaction.response.defer(ephemeral=True)
        ok, problem, answer = await reset_token(record["steam_id"], interaction.user, record.get("id", ""))
        if not ok:
            await interaction.followup.send(f"The reset didn't go through: {problem}", ephemeral=True)
            return
        name = answer.get("name") or record.get("name") or record["steam_id"]
        await self._finish_message(interaction, f"✅ Token reset by {interaction.user.mention}.")
        await log_reset(interaction.guild, interaction.user, record["steam_id"], name,
                        f"Request #{record.get('id', '?')}", bool(answer.get("hadToken", True)))
        if await ban_on_request.finish(interaction, record, name, answer):
            return
        member_id = record.get("member_id")
        try:
            await interaction.channel.send(
                (f"<@{member_id}> " if member_id else "")
                + "Your launcher account is unlocked. Open the launcher on the PC you want to play on and "
                  "press **Try again**.",
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except discord.HTTPException as error:
            botlog.swallowed("identity: telling the player the reset is done", error)
        await interaction.followup.send(f"Done. **{name}** can sign in again.", ephemeral=True)

    @discord.ui.button(label="Refuse", style=discord.ButtonStyle.secondary, custom_id="identity_refuse_button")
    async def refuse(self, interaction: discord.Interaction, button: discord.ui.Button):
        record = await self._record(interaction)
        if record is None:
            return
        await interaction.response.defer(ephemeral=True)
        ok, answer, problem = await host_api.call(
            "POST", "identity/refuse", {"id": str(record.get("id", "")), "by": f"{interaction.user} ({interaction.user.id})"})
        if not ok and "already closed" not in problem:
            await interaction.followup.send(f"Couldn't close it on the host: {problem}", ephemeral=True)
            return
        record["done"] = f"refused by {interaction.user}"
        record["done_at"] = datetime.now(timezone.utc).isoformat()
        ban_on_request.drop_reasons(store())
        save_data(data)
        botlog.decision("identity", f"{interaction.user} refused request #{record.get('id')} for {record['steam_id']}")
        await self._finish_message(interaction, f"❌ Refused by {interaction.user.mention}. The account stays locked.")
        await interaction.followup.send("Refused. Nothing was changed.", ephemeral=True)


# The part for players whose account is locked to another PC.
class IdentityResets(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.last_problem = ""

    async def cog_load(self):
        self.bot.add_view(IdentityResetView())
        if host_api.configured():
            self.poll.start()
        else:
            botlog.event("Launcher account unlock requests are off: " + host_api.NOT_SET_UP)

    async def cog_unload(self):
        self.poll.cancel()

    def _problem(self, problem: str) -> None:
        if problem != self.last_problem:
            botlog.event(f"Launcher account unlock requests: {problem}")
        self.last_problem = problem

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def poll(self):
        # An error that escapes a tasks.loop stops it for good, silently.
        try:
            await self.check_once()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Launcher account unlock requests: one check failed; trying again next time", error)

    @poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    def _guild(self):
        guild_id = data.get("config", {}).get("guild_id")
        guild = self.bot.get_guild(int(guild_id)) if guild_id else None
        if guild is None and self.bot.guilds:
            guild = self.bot.guilds[0]
        return guild

    async def check_once(self) -> int:
        """Post every new request. Returns how many were posted."""
        self.forget_old()
        ok, answer, problem = await host_api.call("GET", "identity/feed")
        if not ok:
            self._problem(problem)
            return 0
        self._problem("")
        guild = self._guild()
        if guild is None:
            return 0
        posted = 0
        for ticket in answer.get("tickets") or []:
            if not isinstance(ticket, dict) or not ticket.get("id") or not ticket.get("steamId"):
                continue
            if await self.post_request(guild, ticket):
                posted += 1
        return posted

    # Opens a private channel for one of these requests.
    async def post_request(self, guild, ticket: dict) -> bool:
        steam_id = str(ticket["steamId"])
        member_id = proven_discord_id(steam_id) or str(ticket.get("discordId") or "")
        member = guild.get_member(int(member_id)) if member_id.isdigit() else None
        name = ticket.get("accountName") or ticket.get("steamName") or steam_id
        title = f"Locked launcher account: request #{ticket['id']}"
        fields = request_fields(ticket, str(member.id) if member else "")

        channel = None
        if member is not None:
            from cogs import tickets
            try:
                channel, _number = await tickets.open_ticket(
                    guild, member, kind="identity", name_prefix="unlock", title=title,
                    description=(f"{member.mention}, your launcher account **{name}** is locked because it is linked "
                                 "to a different launcher. A moderator will check it's really you and then unlock "
                                 "it. Please stay in this channel."),
                    fields=fields, log_title="Account Unlock Ticket Opened",
                    extra={"identity_request": str(ticket["id"]), "steam_id": steam_id},
                )
            except tickets.TicketError as error:
                # They already have one of these open: use that channel.
                channel = getattr(error, "channel", None)
                if channel is not None:
                    try:
                        await channel.send(embed=self._embed(title, fields))
                    except discord.HTTPException as send_error:
                        botlog.swallowed("identity: posting into the open unlock ticket", send_error)
            except Exception as error:  # noqa: BLE001
                botlog.problem(f"Could not open an unlock ticket for request #{ticket['id']}", error)
                channel = None

        if channel is None:
            channel = self._staff_channel(guild)
            if channel is None:
                self._problem("there is no staff notifications channel to post requests in")
                return False
            try:
                await channel.send(
                    "A locked launcher account asked to be unlocked. No Discord account is linked to it, so no "
                    "ticket channel was opened. The player was told to join the Discord and give this number.",
                    embed=self._embed(title, fields),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException as error:
                botlog.problem(f"Could not post unlock request #{ticket['id']} for staff", error)
                return False

        try:
            control = await channel.send(CHECK_TEXT, view=IdentityResetView(),
                                         allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            botlog.problem(f"Could not post the staff buttons for unlock request #{ticket['id']}", error)
            return False
        store()[str(control.id)] = {
            "id": str(ticket["id"]),
            "steam_id": steam_id,
            "name": name,
            "member_id": str(member.id) if member else "",
            "channel_id": channel.id,
            "posted_at": datetime.now(timezone.utc).isoformat(),
        }
        ban_on_request.keep(store()[str(control.id)], ticket)
        save_data(data)
        ok, _answer, problem = await host_api.call(
            "POST", "identity/posted", {"id": str(ticket["id"]), "channelId": str(channel.id)})
        if not ok:
            botlog.warning(f"Unlock request #{ticket['id']} was posted but the host was not told: {problem}")
        botlog.decision("identity", f"posted unlock request #{ticket['id']} for {steam_id} in #{channel.name}")
        return True

    @staticmethod
    def _embed(title: str, fields: list) -> discord.Embed:
        embed = discord.Embed(title=title, color=discord.Color.orange(), timestamp=datetime.now(timezone.utc))
        for name, value in fields:
            embed.add_field(name=name, value=str(value)[:1024] or "-", inline=False)
        return embed

    @staticmethod
    def _staff_channel(guild):
        try:
            from cogs.feedback import find_staff_channel
            return find_staff_channel(guild)
        except Exception as error:  # noqa: BLE001
            botlog.swallowed("identity: finding the staff notifications channel", error)
            return None

    @staticmethod
    def forget_old() -> None:
        now = datetime.now(timezone.utc)
        changed = ban_on_request.drop_reasons(store())  # closed another way (an admin's reset)
        for key, record in list(store().items()):
            stamp = record.get("done_at") or record.get("posted_at")
            try:
                age = (now - datetime.fromisoformat(stamp)).days if stamp else 0
            except ValueError:
                age = KEEP_DAYS + 1
            if record.get("done") and age > KEEP_DAYS:
                store().pop(key, None)
                changed = True
        if changed:
            save_data(data)


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(IdentityResets(bot))
